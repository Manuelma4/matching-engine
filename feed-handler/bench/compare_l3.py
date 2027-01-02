#!/usr/bin/env python3
"""Compare complete source-identified displayed-order exports in price/FIFO order.

This utility reads four bounded export artefacts. It does not launch producers or
reopen raw market data. Explicit empty states are checked alongside populated ones.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory

MAX_STATES = 256
MAX_ORDERS = 1_000_000
MAX_CSV_BYTES = 128 << 20
MAX_JSON_BYTES = 8 << 20
MAX_CSV_LINE_BYTES = 256
U64 = (1 << 64) - 1
U32 = (1 << 32) - 1
I32 = (1 << 31) - 1
TIME_MAX = (1 << 48) - 1
UINT_TEXT = re.compile(r"(?:0|[1-9][0-9]*)\Z")
SYMBOL = re.compile(r"[A-Z0-9.\-^/]{1,8}\Z")
ORDER_HEADER = ("state_id", "side", "price4", "fifo_rank", "reference", "shares")
SOURCE_KEYS = ("sequence", "frame_offset", "frame_end_offset", "timestamp_ns", "body_bytes", "type")
VALIDATION_KEYS = ("unknown_references", "duplicate_references", "share_underflows", "locate_mismatches",
                   "invalid_messages", "capacity_failures", "timestamp_regressions")
SCOPES = {"full_prefix_all_symbols", "selected_symbols_only"}
LENGTHS = dict(S=12, R=39, H=25, Y=20, L=26, V=35, W=12, K=28, J=35,
               h=21, A=36, F=40, E=31, C=36, X=23, D=19, U=35, P=44,
               Q=40, B=19, I=50, N=20, O=48)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def uint(value, minimum=0, maximum=U64):
    return type(value) is int and minimum <= value <= maximum


def strict_json(text):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, "duplicate JSON key")
            value[key] = item
        return value

    def invalid(_):
        raise ValueError("non-finite JSON value")

    def finite(value):
        parsed = float(value)
        require(math.isfinite(parsed), "non-finite JSON number")
        return parsed

    try:
        result = json.loads(text, object_pairs_hook=unique, parse_constant=invalid, parse_float=finite)
    except RecursionError as error:
        raise ValueError("JSON nesting exceeds the parser bound") from error
    require(type(result) is dict, "JSON root must be an object")
    return result


def stat_identity(path):
    value = Path(path).stat()
    require(stat.S_ISREG(value.st_mode), "export artefact must be a regular file")
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def file_info(path):
    before = stat_identity(path)
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 << 20), b""):
            digest.update(chunk)
    require(stat_identity(path) == before, "export artefact changed during hashing")
    return {"bytes": before[2], "sha256": digest.hexdigest()}


def validate_source_spacing(source, previous):
    """Check source identity and physical room for omitted length-prefixed frames."""
    if previous:
        require(source["sequence"] >= previous["sequence"] and source["timestamp_ns"] >= previous["timestamp_ns"],
                "requested source order decreases")
        if source["sequence"] == previous["sequence"]:
            require(source == previous, "source frame identities disagree at the same sequence")
            return
    prior_sequence = previous["sequence"] if previous else 0
    prior_end = previous["frame_end_offset"] if previous else 0
    omitted_frames = source["sequence"] - prior_sequence - 1
    omitted_bytes = source["frame_offset"] - prior_end
    # Every omitted frame has a two-byte length and a nonempty body.
    require(3 * omitted_frames <= omitted_bytes <= (65535 + 2) * omitted_frames,
            "source frame spacing disagrees with the sequence gap")


def validate_inventory_changes(states):
    """Check that complete symbol inventories fit a shared stream of messages."""
    previous = {}
    demand = {}
    # Count each witnessed frame once, even when it has several symbol
    # snapshots. A frame can grow or shrink the net order count, never both.
    witnessed = {0: (0, 0, 0, 0)}
    adds = removals = other = replacements = 0
    no_increase = no_decrease = no_change = deletes = 0
    excluded = {0: (0, 0, 0, 0)}
    frame_demand = {}
    for state in states:
        symbol = state["symbol"]
        sequence = state["source"]["sequence"]
        if sequence not in witnessed:
            kind = state["source"]["type"]
            changed_sides = 0
            no_increase += kind not in ("A", "F", "U")
            no_decrease += kind not in ("E", "C", "X", "D", "U")
            no_change += kind not in ("A", "F", "E", "C", "X", "D", "U")
            deletes += kind == "D"
            excluded[sequence] = no_increase, no_decrease, no_change, deletes
            if kind in ("A", "F"):
                adds += 1
            elif kind in ("E", "C", "X", "D"):
                removals += 1
            else:
                other += 1
                replacements += kind == "U"
            witnessed[sequence] = adds, removals, other, replacements
        # A replacement preserves the side. A shift between sides consumes
        # both a removal and an add, even when the total stays constant.
        for side in ("bid", "ask"):
            key = symbol, side
            count = state[side]["orders"]
            start, prior_side = previous.get(key, (0, None))
            previous[key] = sequence, state[side]
            prior_count = prior_side["orders"] if prior_side is not None else 0
            current = state[side]
            moved = levels = move = improvement = 0
            if prior_count and count:
                levels = current["levels"] - prior_side["levels"]
                move = current["best_price4"] - prior_side["best_price4"]
                improvement = move if side == "bid" else -move
                # A worse quote loses the entire old single level. A better
                # single level consists entirely of orders at a new price.
                if ((prior_side["levels"] == 1 and improvement < 0)
                        or (current["levels"] == 1 and improvement > 0)):
                    moved = min(prior_count, count)
                    old_adds, old_removals, old_other, old_replacements = witnessed[start]
                    # Unknown frames and replacements can each do both jobs.
                    slots = sequence - start - (other - old_other) + (replacements - old_replacements)
                    require(prior_count <= slots - (adds - old_adds)
                            and count <= slots - (removals - old_removals),
                            "L3 inventory change moves a single level in too few frames")
                elif ((improvement > 0 and count <= prior_count)
                      or (improvement < 0 and count >= prior_count)):
                    # An improved quote needs an incoming order and a worse
                    # quote needs a departure. When the net change cannot
                    # supply it, budget a replacement or a delete/add pair.
                    moved = 1
            if prior_side is None:
                # The first snapshot also consumes frames. Every live order
                # needed an add before or at this observation, even if other
                # symbols were already being sampled.
                up, down, total, nondelete = frame_demand.get(0, (0, 0, 0, 0))
                frame_demand[0] = (up + count, down, total + count, nondelete + count)
            elif "shares" in current and "shares" in prior_side:
                # Discount one mandatory share per order. Round each side's
                # change up separately since a frame acts on just one order.
                delta = (current["shares"] - count) - (prior_side["shares"] - prior_count)
                frames = (abs(delta) + U32 - 2) // (U32 - 1)
                # One event can change orders, shares and price levels together
                # on this side, but cannot also update another side or symbol.
                orders = count - prior_count
                # Each net add can only increase surplus shares. Each net
                # removal can only decrease them. Reserve separate frames
                # for surplus moving against the order count.
                opposite = frames if orders * delta < 0 else 0
                # Improving the quote creates a level. Worsening it removes
                # one. At flat depth we need both, possibly in a single U.
                gained = max(int(improvement > 0), levels + int(improvement < 0))
                lost = gained - levels
                # A net add cannot drop a level, nor a net removal create
                # one. Replacements can cover both a lost and a gained level.
                level_frames = max(gained, lost, orders + lost, gained - orders)
                up, down, total, nondelete = frame_demand.get(start, (0, 0, 0, 0))
                # Every incoming order beyond net growth retires an old
                # order, possibly in the same replacement frame. The reverse
                # does not hold for share losses from partial executions.
                # Losing a level retires at least one order, even at a flat best price.
                # Each bid or ask forced to move also needs an incoming slot
                # beyond net growth, even if all orders share one new price.
                incoming = max(max(orders, 0) + moved, orders + lost, gained, frames if delta > 0 else 0)
                frame_demand[start] = (
                    up + incoming,
                    down + max(incoming - orders, lost, frames if delta < 0 else 0),
                    total + max(abs(orders) + max(moved, opposite), level_frames, frames),
                    # A D removes a whole order. Surplus losses beyond net
                    # departures need partial fills, replacements or offsetting
                    # adds, each consuming a frame other than D.
                    nondelete + max(incoming, orders + frames if delta < 0 else 0),
                )
            # A partial fill can change shares without changing the order count.
            if prior_side is not None and sequence == start + 1 and prior_side != state[side]:
                changed_sides += 1
                require(kind in ("A", "F", "E", "C", "X", "D", "U") and changed_sides == 1,
                        "L3 inventory changes exceed one displayed order event")
                if count and prior_count:
                    # Adding a price preserves all old levels. Removing one
                    # preserves all remaining levels. A replacement can do both.
                    require(abs(levels) <= 1 and (count - prior_count) * levels >= 0,
                            "L3 inventory change has impossible price level counts")
                    require(levels * improvement >= 0 and
                            (levels != 0 or move == 0 or kind == "U"),
                            "L3 inventory change has an impossible best price")
                delta = current["shares"] - prior_side["shares"]
                if count != prior_count:
                    quantity = delta if count > prior_count else -delta
                    require(1 <= quantity <= U32,
                            "L3 inventory change must add or remove one order quantity")
                elif kind == "U":
                    # Both the old and new quantities are in [1, U32].
                    require(abs(delta) < U32, "L3 inventory change exceeds one replacement")
                else:
                    require(kind in ("E", "C", "X") and 0 < -delta < U32
                            and current["levels"] == prior_side["levels"]
                            and current["best_price4"] == prior_side["best_price4"],
                            "L3 inventory change is not a partial execution or cancellation")
                    # This frame cannot also remove an order from a symbol
                    # that was not sampled at the preceding sequence.
                    removals -= 1
                    other += 1
                    witnessed[sequence] = adds, removals, other, replacements
            growth, shrink, moves = demand.get(start, (0, 0, 0))
            demand[start] = (growth + max(count - prior_count, 0),
                             shrink + max(prior_count - count, 0), moves + moved)

        # Only changes wholly inside (boundary, sequence] compete here.
        # Replacements preserve order count. At most MAX_STATES boundaries exist.
        growth = shrink = moves = 0
        for boundary in sorted(demand, reverse=True):
            growth += demand[boundary][0]
            shrink += demand[boundary][1]
            moves += demand[boundary][2]
            old_adds, old_removals, old_other, old_replacements = witnessed[boundary]
            available = sequence - boundary - (other - old_other)
            require(growth <= available - (removals - old_removals) and
                    shrink <= available - (adds - old_adds) and growth + shrink <= available,
                    "L3 inventory changes exceed the shared intervening message count")
            # A U can retire and add one order on one side of one symbol.
            # Only replacements and unobserved frames can perform both jobs.
            slots = available + replacements - old_replacements
            require(growth + shrink + moves <= slots and
                    growth + moves <= slots - (removals - old_removals) and
                    shrink + moves <= slots - (adds - old_adds),
                    "L3 price moves exceed the shared intervening frame count")

        up = down = total = nondelete = 0
        for boundary in sorted(frame_demand, reverse=True):
            grow, shrink, needed, other_needed = frame_demand[boundary]
            up += grow
            down += shrink
            total += needed
            nondelete += other_needed
            old_up, old_down, old_both, old_deletes = excluded[boundary]
            gap = sequence - boundary
            require(up <= gap - (no_increase - old_up) and down <= gap - (no_decrease - old_down)
                    and total <= gap - (no_change - old_both)
                    and nondelete <= gap - (no_change - old_both) - (deletes - old_deletes),
                    "L3 inventory quantity or level changes exceed the shared frame capacity")



def read_summary(path):
    require(stat_identity(path)[2] <= MAX_JSON_BYTES, "summary exceeds the bounded JSON size")
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_JSON_BYTES + 1)
    require(len(raw) <= MAX_JSON_BYTES, "summary exceeds the bounded JSON size")
    summary = strict_json(raw.decode("utf-8"))
    require(set(summary) == {"schema_version", "boundary", "input_bytes", "scanned_messages", "consumed_prefix_bytes",
        "validation_scope", "validation", "states", "passed"}, "summary field set does not match version one")
    require(type(summary.get("schema_version")) is int and summary["schema_version"] == 1 and
            summary.get("boundary") == "post_message" and summary.get("passed") is True,
            "export must report passed post-message schema version one")
    require(type(summary.get("validation_scope")) is str and summary["validation_scope"] in SCOPES, "unsupported validation scope")
    for field in ("input_bytes", "scanned_messages", "consumed_prefix_bytes"):
        require(uint(summary.get(field), 1), "missing or invalid unsigned prefix field: " + field)
    require(summary["consumed_prefix_bytes"] <= summary["input_bytes"], "consumed prefix exceeds full input size")
    validation = summary.get("validation")
    require(type(validation) is dict and set(validation) == set(VALIDATION_KEYS) and all(type(validation.get(key)) is int and validation[key] == 0
        for key in VALIDATION_KEYS), "export has missing, untyped or nonzero validation counters")
    states = summary.get("states")
    require(type(states) is list and 1 <= len(states) <= MAX_STATES, "missing or excessive state coverage")
    symbol_locates, locate_symbols, selected, previous = {}, {}, set(), None
    total_orders = frame_orders = 0
    for index, state in enumerate(states, 1):
        require(type(state) is dict and type(state.get("state_id")) is int and state["state_id"] == index,
                "state ids must be consecutive from one")
        require(set(state) == {"state_id", "symbol", "locate", "source", "bid", "ask", "exported_orders", "complete"},
                "state manifest field set does not match version one")
        symbol, locate = state.get("symbol"), state.get("locate")
        require(type(symbol) is str and SYMBOL.fullmatch(symbol) is not None and uint(locate, 1, 65535),
                "invalid symbol/locate identity")
        require(symbol_locates.get(symbol, locate) == locate and locate_symbols.get(locate, symbol) == symbol,
                "symbol/locate mapping changes between requested states")
        symbol_locates[symbol], locate_symbols[locate] = locate, symbol
        source = state.get("source")
        require(type(source) is dict and set(source) == set(SOURCE_KEYS), "source identity fields are incomplete")
        for key in SOURCE_KEYS[:-1]:
            require(uint(source[key]), "invalid source identity integer")
        require(type(source["type"]) is str and source["type"] in LENGTHS and
                source["body_bytes"] == LENGTHS[source["type"]] and
                1 <= source["sequence"] <= summary["scanned_messages"] and
                source["timestamp_ns"] <= TIME_MAX and
                source["frame_end_offset"] == source["frame_offset"] + source["body_bytes"] + 2 and
                source["frame_end_offset"] <= summary["consumed_prefix_bytes"], "source boundary/type/length disagrees")
        require((symbol, source["sequence"]) not in selected, "duplicate requested symbol/source state")
        selected.add((symbol, source["sequence"]))
        validate_source_spacing(source, previous)
        if previous is None or previous["sequence"] != source["sequence"]:
            frame_orders = 0
        previous = source
        require(state.get("complete") is True and state.get("truncated", False) is False,
                "an incomplete or truncated state cannot pass")
        require(uint(state.get("exported_orders"), 0, MAX_ORDERS), "invalid state exported-order count")
        for side in ("bid", "ask"):
            counts = state.get(side)
            require(type(counts) is dict and set(counts) == {"orders", "levels", "shares", "best_price4"},
                    "side manifest is incomplete")
            require(uint(counts["orders"], 0, MAX_ORDERS) and uint(counts["levels"], 0, MAX_ORDERS) and
                    uint(counts["shares"]), "invalid side manifest count")
            if counts["orders"] == 0:
                require(counts["levels"] == counts["shares"] == 0 and counts["best_price4"] is None,
                        "empty side must explicitly have zero totals and null best price")
            else:
                require(1 <= counts["levels"] <= counts["orders"] <= counts["shares"] and
                        uint(counts["best_price4"], 1, I32), "populated side has invalid totals/best price")
                # Bids descend to one tick and asks ascend to I32, inclusive.
                best = counts["best_price4"]
                capacity = best if side == "bid" else I32 - best + 1
                require(counts["levels"] <= capacity, "price levels exceed the available price range")
                # The aggregate is wider than the uint32 quantity of each order.
                require(counts["shares"] <= counts["orders"] * U32,
                        "side shares exceed the capacity of the declared orders")
        require(state["exported_orders"] == state["bid"]["orders"] + state["ask"]["orders"],
                "state order totals disagree")
        # A message can add at most one order across all selected symbols.
        frame_orders += state["exported_orders"]
        require(frame_orders <= source["sequence"], "live orders exceed the source message count")
        total_orders += state["exported_orders"]
        require(total_orders <= MAX_ORDERS, "export exceeds the hard total-order bound")
    require(previous["sequence"] == summary["scanned_messages"] and
            previous["frame_end_offset"] == summary["consumed_prefix_bytes"], "prefix does not end at the last requested state")
    validate_inventory_changes(states)
    return summary


def fits_replacement(rows, before, after, size):
    """One U unlinks a single order and appends its replacement on the same side."""
    def unchanged(i, j):
        # Surviving orders can be renumbered when the old order leaves.
        return all(rows[before + i][key] == rows[after + j][key]
                   for key in ("reference", "side", "price4", "shares"))

    first = 0
    while first < size and unchanged(first, first):
        first += 1
    if first == size:
        return True  # The message may concern a different symbol.
    last = size - 1
    while last > first and unchanged(last, last):
        last -= 1

    def valid_move(old, new):
        replacement = rows[after + new]
        if rows[before + old]["side"] != replacement["side"]:
            return False
        if new + 1 < size and rows[after + new + 1]["fifo_rank"] != 1:
            return False
        return all(unchanged(i + (old == first), i + (new == first))
                   for i in range(first, last))

    # Unique references put the removal and insertion at opposite ends
    # of the differing span, even when the replacement keeps its reference.
    return valid_move(first, last) or valid_move(last, first)


def fits_addition(rows, before, old_size, after, size):
    """One A or F can append one order at the tail of its price level."""
    if size - old_size not in (0, 1):
        return False
    added = False
    for i in range(old_size):
        old = rows[before + i]
        current = rows[after + i + added]
        if size > old_size and not added and old["reference"] != current["reference"]:
            # The next survivor must start a different price level.
            added = True
            current = rows[after + i + 1]
            if current["fifo_rank"] != 1:
                return False
        if any(old[key] != current[key] for key in ORDER_HEADER[1:]):
            return False
    # An insertion at the end needs no skip. Equal books are also valid
    # when the message concerns another symbol.
    return True


def fits_reduction(rows, before, old_size, after, size, kind):
    """One execution, cancellation or deletion affects at most one live order."""
    if old_size - size not in (0, 1):
        return False
    skipped = reduced = False
    for i in range(size):
        current = rows[after + i]
        old = rows[before + i + skipped]
        if old_size > size and not skipped and old["reference"] != current["reference"]:
            # The removed order may also be last, in which case every
            # surviving row matches without a skip. FIFO ranks can shift.
            skipped = True
            old = rows[before + i + 1]
        if any(old[key] != current[key] for key in ("reference", "side", "price4")):
            return False
        if current["shares"] != old["shares"]:
            if kind == "D" or old_size != size or reduced or current["shares"] > old["shares"]:
                return False
            reduced = True
    return True


def fits_symbol_transfers(sightings, updates):
    """Can distinct frames explain transfers sharing an origin or a destination?"""
    # A replacement stays on one symbol. It cannot cover both roles
    # when all exits share a book or when all entries share a book.
    count = len(sightings)
    if 2 * count > len(updates):
        return False
    sightings.sort()
    # Without replacements each frame has one role. Taking the first
    # eligible exit and the first subsequent entry can only leave more
    # choices for later sightings. A U needs the full assignment below.
    exited = arrived = 0
    for sequence, kind in updates:
        if kind == "U":
            break
        if kind in ("A", "F"):
            if arrived < exited:
                arrived += 1
        elif exited < count and sightings[exited] < sequence:
            exited += 1
    else:
        return arrived == count
    # For each possible number of exits, keep the most entries completed.
    # Earlier sightings can always leave first. Iterate backwards so a U
    # cannot consume the exit it just created. MAX_STATES bounds both axes.
    entries = [0] + [-1] * count
    for sequence, kind in updates:
        for exits in range(count, -1, -1):
            arrived = entries[exits]
            if arrived < 0:
                continue
            if kind in ("A", "F", "U") and arrived < exits:
                entries[exits] = arrived + 1
            if kind not in ("A", "F") and exits < count and sightings[exits] < sequence:
                entries[exits + 1] = max(entries[exits + 1], arrived)
    return entries[count] == count


def validate_displayed_orders(states, rows):
    """Check complete books across runs with at most one observed book update."""
    last_book = {}
    owners = {}
    departures = {}
    arrivals = {}
    transfers = exits = capacity = frames = replacements = shared = 0
    updates = []
    offset = last_sequence = epoch = 0
    update = None
    claimed = False
    for state in states:
        source = state["source"]
        sequence = source["sequence"]
        # Count each frame once across all sampled symbols. A gap breaks
        # the proof even if every visible message is a trade print.
        if sequence != last_sequence:
            continuous = last_sequence != 0 and sequence == last_sequence + 1
            if not continuous:
                epoch += 1
                update = None
                owners.clear()
                departures.clear()
                arrivals.clear()
                transfers = exits = capacity = frames = replacements = shared = 0
                updates.clear()
            if source["type"] in ("A", "F", "E", "C", "X", "D", "U"):
                epoch += 1
                update = source["type"]
                claimed = False
                updates.append((sequence, update))
                # All symbols share one feed. Count an entry only after a
                # possible exit. A replacement may then free another ref.
                if continuous:
                    frames += 1
                    replacements += update == "U"
                    if update in ("A", "F", "U") and exits:
                        capacity += 1
                        exits -= 1
                    if update not in ("A", "F"):
                        exits += 1
            last_sequence = sequence
        prior = last_book.get(state["symbol"])
        size = state["exported_orders"]
        if prior and (prior[0] == epoch or (prior[0] + 1 == epoch and update is not None)):
            previous_epoch, start, old_size = prior
            changed = size != old_size or any(
                rows[start + i][key] != rows[offset + i][key]
                for i in range(size) for key in ORDER_HEADER[1:]
            )
            if changed:
                require(previous_epoch != epoch, "non-book message changed displayed orders")
                # One update belongs to one symbol, even when the next
                # observation of a second symbol arrives several prints later.
                require(not claimed, "one book update changed multiple symbols")
                claimed = True
                if update in ("A", "F"):
                    require(fits_addition(rows, start, old_size, offset, size),
                            "displayed orders cannot result from a single addition")
                elif update == "U":
                    require(size == old_size and fits_replacement(rows, start, offset, size),
                            "displayed orders cannot result from a single replacement")
                else:
                    require(fits_reduction(rows, start, old_size, offset, size, update),
                            "displayed orders cannot result from a single reduction")
        # Reuse on another symbol needs an exit after the last sighting
        # and a later entry, even across several updates and trade prints.
        sighting = (state["symbol"], sequence)
        origins = set()
        for i in range(offset, offset + size):
            ref = rows[i]["reference"]
            previous = owners.get(ref)
            if previous is not None and previous[0] != state["symbol"]:
                origin, last_seen = previous
                transfers += 1
                origins.add(origin)
                # A U can supply both an entry and an exit only on the
                # same book. Track the sum of min(in, out) across books.
                outgoing = departures.setdefault(origin, [])
                incoming = arrivals.setdefault(state["symbol"], [])
                shared += len(outgoing) < len(arrivals.get(origin, ()))
                shared += len(incoming) < len(departures.get(state["symbol"], ()))
                outgoing.append(last_seen)
                incoming.append(last_seen)
            owners[ref] = sighting
        if origins:
            # Separate samples must not spend the same exit or entry
            # twice. Check only the books that gained a transfer.
            require(transfers <= capacity
                    and 2 * transfers <= frames + min(replacements, shared)
                    and fits_symbol_transfers(arrivals[state["symbol"]], updates)
                    and all(fits_symbol_transfers(departures[symbol], updates) for symbol in origins),
                    "live references changed symbols without distinct exits and entries")
        last_book[state["symbol"]] = (epoch, offset, size)
        offset += size


def read_orders(path, summary):
    require(stat_identity(path)[2] <= MAX_CSV_BYTES, "order export exceeds the bounded CSV size")
    rows, counts = [], {}
    previous = None
    references = set()
    source_references, global_sequence = set(), None
    with Path(path).open("r", encoding="ascii", newline="") as stream:
        header = stream.readline(MAX_CSV_LINE_BYTES + 1)
        require(header in (','.join(ORDER_HEADER) + '\n', ','.join(ORDER_HEADER) + '\r\n'), "order CSV header mismatch")
        while physical := stream.readline(MAX_CSV_LINE_BYTES + 1):
            require(len(physical) <= MAX_CSV_LINE_BYTES and physical.endswith('\n') and
                    physical.count('\r') <= 1 and ('\r' not in physical or physical.endswith('\r\n')),
                    "order CSV has an excessive or noncanonical physical line")
            line = physical.rstrip('\r\n')
            fields = line.split(',')
            require(len(fields) == len(ORDER_HEADER), "order CSV column count mismatch")
            require(fields[1] in {"B", "S"}, "order CSV has an invalid side")
            require(all(UINT_TEXT.fullmatch(value) for i, value in enumerate(fields) if i != 1), "order CSV has a noncanonical unsigned integer")
            row = {key: value if key == "side" else int(value) for key, value in zip(ORDER_HEADER, fields)}
            require(uint(row["state_id"], 1, len(summary["states"])) and uint(row["price4"], 1, I32) and
                    uint(row["fifo_rank"], 1, MAX_ORDERS) and uint(row["reference"], 1) and
                    uint(row["shares"], 1, U32), "order CSV value exceeds its common field domain")
            require(len(rows) < MAX_ORDERS, "order CSV exceeds the hard total-order bound")
            if previous is None or previous["state_id"] != row["state_id"]:
                require(previous is None or row["state_id"] > previous["state_id"], "CSV state ids decrease or repeat in separate blocks")
                references = set()
            else:
                old_side, side = previous["side"], row["side"]
                require(not (old_side == "S" and side == "B"), "CSV side order must be B then S")
                if side == old_side:
                    require(row["price4"] <= previous["price4"] if side == "B" else
                            row["price4"] >= previous["price4"], "CSV prices are not best first")
            same_level = previous is not None and all(row[key] == previous[key] for key in ("state_id", "side", "price4"))
            require(row["fifo_rank"] == (previous["fifo_rank"] + 1 if same_level else 1), "FIFO ranks are missing, repeated or reordered")
            require(row["reference"] not in references, "resting reference is duplicated within a state")
            references.add(row["reference"])
            sequence = summary["states"][row["state_id"] - 1]["source"]["sequence"]
            if sequence != global_sequence:
                source_references, global_sequence = set(), sequence
            require(row["reference"] not in source_references, "live reference is shared by symbols at the same global source point")
            source_references.add(row["reference"])
            key = (row["state_id"], row["side"])
            side_counts = counts.setdefault(key, {"orders": 0, "levels": 0, "shares": 0, "best_price4": row["price4"], "multiorder_level": False})
            side_counts["orders"] += 1
            side_counts["shares"] += row["shares"]
            side_counts["levels"] += int(not same_level)
            side_counts["multiorder_level"] |= row["fifo_rank"] > 1
            require(side_counts["shares"] <= U64, "aggregate side shares overflow uint64")
            rows.append(row)
            previous = row
    coverage = {"states": len(summary["states"]), "order_rows": len(rows), "empty_sides": 0,
                "empty_books": 0, "both_sided_states": 0, "deep_multiorder_states": 0, "levels": 0, "shares": 0}
    for state in summary["states"]:
        sides = []
        for name, code in (("bid", "B"), ("ask", "S")):
            actual = counts.get((state["state_id"], code), {"orders": 0, "levels": 0, "shares": 0, "best_price4": None, "multiorder_level": False})
            require({key: actual[key] for key in state[name]} == state[name], "order rows do not reconcile with side manifest")
            coverage["empty_sides"] += int(actual["orders"] == 0)
            coverage["levels"] += actual["levels"]
            coverage["shares"] += actual["shares"]
            sides.append(actual)
        both = all(side["orders"] > 0 for side in sides)
        coverage["both_sided_states"] += int(both)
        coverage["empty_books"] += int(all(side["orders"] == 0 for side in sides))
        coverage["deep_multiorder_states"] += int(both and any(side["levels"] > 1 for side in sides) and
                                                    any(side["multiorder_level"] for side in sides))
    require(coverage["deep_multiorder_states"] > 0, "no both-sided populated state demonstrates deeper levels and same-price FIFO coverage")
    validate_displayed_orders(summary["states"], rows)
    return rows, coverage


def export_stats(orders_path, summary_path):
    before = {path: stat_identity(path) for path in (orders_path, summary_path)}
    require(before[orders_path][2] <= MAX_CSV_BYTES, "order export exceeds the bounded CSV size")
    require(before[summary_path][2] <= MAX_JSON_BYTES, "summary exceeds the bounded JSON size")
    return before


def read_export(orders_path, summary_path):
    orders_path, summary_path = Path(orders_path).resolve(strict=True), Path(summary_path).resolve(strict=True)
    before = export_stats(orders_path, summary_path)
    tracked = {path: (snapshot, file_info(path)) for path, snapshot in before.items()}
    summary = read_summary(summary_path)
    orders, coverage = read_orders(orders_path, summary)
    for path, (before, digest) in tracked.items():
        require(stat_identity(path) == before and file_info(path) == digest, "export changed while being validated")
    return {"summary": summary, "orders": orders, "coverage": coverage,
            "files": {"orders": {"path": str(orders_path), **tracked[orders_path][1]},
                      "summary": {"path": str(summary_path), **tracked[summary_path][1]}}}


def compare_exports(local, reference):
    mismatches = {key: 0 for key in ("prefix_identity", "state_manifest", *ORDER_HEADER, "missing_local_rows", "extra_local_rows")}
    for field in ("input_bytes", "scanned_messages", "consumed_prefix_bytes", "boundary"):
        mismatches["prefix_identity"] += int(local["summary"][field] != reference["summary"][field])
    local_states, reference_states = local["summary"]["states"], reference["summary"]["states"]
    mismatches["state_manifest"] = abs(len(local_states) - len(reference_states))
    for left, right in zip(local_states, reference_states):
        # Complete source metadata, sides and counts are part of the common state.
        keys = ("state_id", "symbol", "locate", "source", "bid", "ask", "exported_orders", "complete")
        mismatches["state_manifest"] += int(any(left[key] != right[key] for key in keys))
    left_rows, right_rows = local["orders"], reference["orders"]
    mismatches["missing_local_rows"] = max(0, len(right_rows) - len(left_rows))
    mismatches["extra_local_rows"] = max(0, len(left_rows) - len(right_rows))
    differing_rows, differing_states = 0, set()
    for left, right in zip(left_rows, right_rows):
        different = False
        for key in ORDER_HEADER:
            delta = int(left[key] != right[key])
            mismatches[key] += delta
            different |= bool(delta)
        differing_rows += int(different)
        if different:
            differing_states.update((left["state_id"], right["state_id"]))
    return {"passed": not any(mismatches.values()), "mismatches": mismatches,
        "compared_order_rows": min(len(left_rows), len(right_rows)), "differing_order_rows": differing_rows,
        "differing_order_state_count": len(differing_states), "local_coverage": local["coverage"],
        "reference_coverage": reference["coverage"],
        "validation_scopes": {"local": local["summary"]["validation_scope"], "reference": reference["summary"]["validation_scope"]}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("local-orders", "local-summary", "reference-orders", "reference-summary", "report"):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args(argv)
    requested = args.report.expanduser().absolute()
    require(not os.path.lexists(requested), "report must be fresh, including no dangling symlink")
    report_path = requested.resolve()
    require(not os.path.lexists(report_path) and report_path.parent.is_dir(), "report needs a fresh file in an existing parent")
    report = {"schema_version": 1, "scope": "Exact sampled displayed-order price/FIFO comparison",
        "passed": False, "errors": [], "checks": {}, "limitations": [
            "Only the declared source-identified states are compared; this is not every intermediate book state",
            "Validation counters apply to each producer's declared validation scope",
            "The comparator does not run producers or reread raw input; raw source identity must be bound by producer evidence",
            "Producer evidence must bind the exact requested checkpoint list; matching omissions by both exports cannot be detected here",
            "Displayed resting-order agreement does not establish hypothetical fills, hidden liquidity or counterfactual response"]}
    tracked = {}
    try:
        paths = {name: getattr(args, name).expanduser().resolve(strict=True) for name in
                 ("local_orders", "local_summary", "reference_orders", "reference_summary")}
        require(len(set(paths.values())) == 4, "four distinct producer artefacts are required")
        require(report_path not in paths.values(), "report aliases an input artefact")
        before = (export_stats(paths["local_orders"], paths["local_summary"])
                  | export_stats(paths["reference_orders"], paths["reference_summary"]))
        require(len({snapshot[:2] for snapshot in before.values()}) == 4, "producer artefacts alias the same inode")
        for path, snapshot in before.items():
            tracked[path] = (snapshot, file_info(path))
        comparator = Path(__file__).resolve()
        tracked[comparator] = (stat_identity(comparator), file_info(comparator))
        report["input_files"] = {name: {"path": str(path), **tracked[path][1]} for name, path in paths.items()}
        report["comparator"] = {"path": str(comparator), **tracked[comparator][1]}
        local = read_export(paths["local_orders"], paths["local_summary"])
        reference = read_export(paths["reference_orders"], paths["reference_summary"])
        report["exports"] = {"local": local["files"], "reference": reference["files"]}
        comparison = compare_exports(local, reference)
        report.update(comparison)
        report["checks"].update(complete_declared_state_manifests=True,
            exact_source_boundaries=comparison["mismatches"]["prefix_identity"] == comparison["mismatches"]["state_manifest"] == 0,
            side_totals_reconcile=True, explicit_empty_states_checked=True, populated_depth_and_fifo_coverage=True,
            strict_price_fifo_traversal=True, zero_validation_counters=True)
        if not report["passed"]:
            report["errors"].append("independent displayed-order exports disagree; see aggregate mismatch counts")
    except (OSError, ValueError, TypeError, KeyError, OverflowError, UnicodeError, RuntimeError) as error:
        report["passed"] = False
        report["errors"].append(str(error))
    finally:
        try:
            for path, (before, digest) in tracked.items():
                require(stat_identity(path) == before and file_info(path) == digest, "producer artefact or comparator changed during comparison")
            report["checks"]["artefacts_unchanged"] = bool(tracked)
        except (OSError, ValueError, TypeError, UnicodeError) as error:
            report["passed"] = False
            report["errors"].append(str(error))
    try:
        with TemporaryDirectory(dir=report_path.parent, prefix=".l3-report-") as directory:
            staged = Path(directory) / "report.json"
            with staged.open("x", encoding="utf-8") as stream:
                json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
                stream.write("\n")
            os.link(staged, report_path)
    except (OSError, ValueError) as error:
        parser.error(f"cannot publish comparison report: {error}")
    if not report["passed"]:
        print("L3 comparison failed; see the aggregate report", file=sys.stderr)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
