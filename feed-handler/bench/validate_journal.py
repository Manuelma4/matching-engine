#!/usr/bin/env python3
"""Prove deterministic journal creation and sampled intermediate replay equivalence.

Raw data, journals and checkpoint rows remain in a fresh private output directory.
The optional public report contains aggregate evidence and identities only. This
includes hashing, CRC checks, file I/O and state walks; it is not a benchmark.
"""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from checkpoint_csv import checkpoint_lines

# The shortest ITCH 5.0 messages (S and W) have 12 payload bytes.
MIN_FRAME_BYTES = 2 + 12
CLOSING_FRAME_BYTES = 2 + 12  # BinaryFILE prefix and ITCH System Event (S).
MAX_FRAME_BYTES = 2 + 0xffff  # BinaryFILE uses a two-byte payload length.
MAX_SUMMARY_BYTES = 1024 * 1024
V1_BLOCK_LIMIT = 1 << 20
JOURNAL_NAMES = ("day-1.jnl", "day-2.jnl")
CREATION_RUNS = ("create-1", "create-2")
REPLAY_RUNS = ("raw", "journal-1", "journal-2")
PRIVATE_ARTIFACTS = {
    *JOURNAL_NAMES,
    *(f"{name}.{suffix}" for name in (*CREATION_RUNS, *REPLAY_RUNS) for suffix in ("json", "stderr")),
    *(f"{name}.checkpoints.csv" for name in REPLAY_RUNS),
}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def identity(path):
    info = path.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def strict_json(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"non-finite JSON value: {value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            invalid(value)
        return number

    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid, parse_float=finite_float)


def run(command, output, name, *, timeout=None):
    summary_path = output / (name + ".json")
    stderr_path = output / (name + ".stderr")
    with summary_path.open("x") as stdout, stderr_path.open("x") as stderr:
        try:
            result = subprocess.run([str(arg) for arg in command], stdout=stdout, stderr=stderr, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise ValueError(f"{name} exceeded its {timeout}-second time limit; inspect its private logs") from error
    if result.returncode != 0 or stderr_path.stat().st_size != 0:
        raise ValueError(f"{name} failed; inspect its private logs")
    with summary_path.open("rb") as summary:
        body = summary.read(MAX_SUMMARY_BYTES + 1)
    if len(body) > MAX_SUMMARY_BYTES:
        raise ValueError(f"{name} produced an oversized JSON summary; inspect its private logs")
    try:
        report = strict_json(body.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{name} produced an invalid JSON summary; inspect its private logs") from error
    if not isinstance(report, dict) or report.get("passed") is not True:
        raise ValueError(f"{name} failed; inspect its private logs")
    return report


def validate_replay(report, source_bytes, source_hash, every, raw, blocks, max_orders):
    integers = ("schema_version", "fingerprint_version", "journal_blocks", "messages", "records",
        "input_bytes", "consumed_bytes", "checkpoint_every", "checkpoints", "final_orders", "peak_orders",
        "adds", "executions", "executed_shares", "non_printable_shares", "trade_shares", "cross_shares",
        "broken_trades", "unknown_ref", "duplicate_ref", "share_underflow", "capacity", "invalid_side",
        "locate_mismatch", "unknown_type", "bad_length", "end_records", "after_end", "trailing_bytes")
    if any(type(report.get(key)) is not int or not 0 <= report[key] <= 0xffffffffffffffff for key in integers):
        raise ValueError("replay summary has missing or invalid unsigned integer fields")
    if (report["schema_version"] != 1 or report["fingerprint_version"] != 1 or
            report.get("format") != ("raw" if raw else "journal_v1") or
            report.get("source_sha256") != (None if raw else source_hash) or
            report.get("source_identity_verified") is not False or report["journal_blocks"] != blocks):
        raise ValueError("unexpected replay format, fingerprint or source identity metadata")
    if (report.get("passed") is not True or report.get("end_of_messages") is not True or
            report.get("allow_partial") is not False or report["messages"] == 0 or
            report["records"] != report["messages"] + report["end_records"] or report["end_records"] > 1 or
            report["input_bytes"] != source_bytes or report["consumed_bytes"] != source_bytes or
            report["checkpoint_every"] != every or report["final_orders"] != 0):
        raise ValueError("replay is not a complete clean day with the requested checkpoint coverage")
    if type(report.get("max_orders")) is not int or report["max_orders"] != max_orders or report["peak_orders"] > max_orders:
        raise ValueError("Replay summary does not match the requested order capacity")
    # Each E or C message contributes a uint32 share count to exactly one bucket.
    max_shares = (1 << 32) - 1
    min_executions = sum((report[key] + max_shares - 1) // max_shares
                         for key in ("executed_shares", "non_printable_shares"))
    # P carries uint32 shares and Q carries uint64. Neither removes a live order.
    trades = (report["trade_shares"] + max_shares - 1) // max_shares
    crosses = int(report["cross_shares"] > 0)
    # A full execution can remove an order. Broken trades cannot.
    # The closing system event is a message, separate from any empty end record.
    required = (report["adds"] + max(report["adds"], report["executions"])
                + report["broken_trades"] + trades + crosses + 1)
    # A clean add occupies a slot, and an execution requires a live reference.
    if (report["peak_orders"] == 0 and (report["adds"] or report["executions"])):
        raise ValueError("inconsistent replay message counters for an empty book")
    if (report["peak_orders"] > report["adds"] or required > report["messages"] or
            report["executions"] < min_executions):
        raise ValueError("inconsistent replay message counters")
    for key in ("unknown_ref", "duplicate_ref", "share_underflow", "capacity", "invalid_side",
                "locate_mismatch", "unknown_type", "bad_length", "after_end", "trailing_bytes"):
        if report[key] != 0:
            raise ValueError(f"nonzero replay anomaly: {key}")
    if not all(isinstance(report.get(key), str) and re.fullmatch(r"[0-9a-f]{16}", report[key])
               for key in ("book_hash", "state_hash")):
        raise ValueError("missing or malformed final replay fingerprints")


def checkpoint_summary(path, report, every):
    messages = report["messages"]
    count = nonempty = max_live = 0
    previous_sequence = previous_offset = previous_live = 0
    minimum_adds = maximum_adds = 0
    peak = report["peak_orders"]
    extra_adds = None
    with path.open("rb") as stream:
        rows = csv.DictReader(checkpoint_lines(stream))
        if rows.fieldnames != ["sequence", "source_offset", "timestamp_ns", "live_orders",
                              "book_hash", "state_hash"]:
            raise ValueError("unexpected checkpoint schema")
        for count, row in enumerate(rows, 1):
            if None in row or None in row.values():
                raise ValueError("malformed checkpoint row")
            values = [row[key] for key in ("sequence", "source_offset", "timestamp_ns", "live_orders")]
            if not all(re.fullmatch(r"0|[1-9][0-9]{0,19}", value) for value in values):
                raise ValueError("malformed checkpoint unsigned integer")
            sequence, offset, timestamp, live = map(int, values)
            if (sequence != min(count * every, messages) or not previous_offset < offset <= report["input_bytes"] or
                    not 0 <= timestamp < (1 << 48) or not 0 <= live <= report["peak_orders"]):
                raise ValueError("unexpected checkpoint sequence, source offset or value")
            frames = sequence - previous_sequence
            span = offset - previous_offset
            if not all(re.fullmatch(r"[0-9a-f]{16}", row[key]) for key in ("book_hash", "state_hash")):
                raise ValueError("malformed checkpoint fingerprint")
            # The closing system event consumes bytes but cannot change the book.
            if report.get("end_of_messages") and sequence == report["messages"]:
                frames -= 1
                span -= CLOSING_FRAME_BYTES
            if not frames * MIN_FRAME_BYTES <= span <= frames * MAX_FRAME_BYTES:
                raise ValueError("checkpoint offset span cannot hold the declared ITCH frames")
            # Each remaining message adds or removes at most one live order.
            if abs(live - previous_live) > frames:
                raise ValueError("checkpoint live order change exceeds the message count")
            # A hidden peak needs spare adds beyond the growth already required by the samples.
            if (peak - previous_live) + (peak - live) <= frames:
                spare = peak - max(previous_live, live)
                if extra_adds is None or spare < extra_adds:
                    extra_adds = spare
            # A drop cannot refund earlier adds. Replacements never grow the book.
            minimum_adds += max(0, live - previous_live)
            # Each add beyond the net change must be paired with a removal in this interval.
            maximum_adds += (frames + live - previous_live) // 2
            if minimum_adds > report["adds"]:
                raise ValueError("checkpoint growth exceeds reported add messages")
            previous_sequence, previous_offset, previous_live = sequence, offset, live
            nonempty += live != 0
            max_live = max(max_live, live)
    if count != (messages + every - 1) // every or messages <= 0:
        raise ValueError("checkpoint coverage does not reach the final message")
    if (previous_offset != report["input_bytes"] - 2 * report["end_records"] or
            row["book_hash"] != report["book_hash"] or row["state_hash"] != report["state_hash"] or
            live != report["final_orders"]):
        raise ValueError("final checkpoint does not match the final source event and summary state")
    if extra_adds is None or minimum_adds + extra_adds > report["adds"]:
        raise ValueError("reported peak cannot be reached between checkpoints")
    if report["adds"] > maximum_adds:
        raise ValueError("reported add messages cannot fit between checkpoints")
    return {"rows": count, "nonempty_book_rows": nonempty, "maximum_sampled_live_orders": max_live,
            "last_source_offset": previous_offset, "bytes": path.stat().st_size, "sha256": sha256(path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="raw full-day BinaryFILE")
    parser.add_argument("--replay-tool", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new private artefact directory")
    parser.add_argument("--report", type=Path, help="new aggregate JSON report, otherwise output/evidence.json")
    parser.add_argument("--expected-sha256", help="optional independently retained raw input identity")
    parser.add_argument("--checkpoint-every", type=int, default=10_000_000)
    parser.add_argument("--max-orders", type=int, default=1 << 22)
    parser.add_argument("--stage-timeout", type=float, help="wall-clock limit in seconds for each child stage")
    args = parser.parse_args()
    if args.stage_timeout is not None and (not math.isfinite(args.stage_timeout) or args.stage_timeout <= 0):
        parser.error("stage timeout must be a positive finite number of seconds")
    if not 0 < args.checkpoint_every < (1 << 64) or not 0 < args.max_orders <= 0xffffffff:
        parser.error("positive uint64 checkpoint spacing and uint32 order capacity required")
    if args.expected_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", args.expected_sha256):
        parser.error("expected SHA-256 must be 64 lower-case hexadecimal characters")
    source, tool = args.input.resolve(), args.replay_tool.resolve()
    occupied = any(path is not None and (path.exists() or path.is_symlink())
                   for path in (args.output, args.report))
    if not source.is_file() or not tool.is_file() or occupied:
        parser.error("input/tool must exist and output/report must be fresh")
    output = args.output.resolve()
    report_path = args.report.resolve() if args.report else output / "evidence.json"
    output_directories = (output, *output.parents)
    if report_path in output_directories or (
        report_path.parent not in output_directories and not report_path.parent.is_dir()
    ):
        parser.error("--report must name a file in an existing directory or one created by --output")
    if report_path.parent == output and report_path.name.casefold() in PRIVATE_ARTIFACTS:
        parser.error("--report cannot use a reserved journal artifact name in --output")
    output.mkdir(parents=True)
    root = Path(__file__).resolve().parent.parent
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
    )
    files = os.fsdecode(listing.stdout).split("\0") if listing.returncode == 0 else []
    source_hashes = {name: sha256(root / name) for name in sorted(files)
        if (name == "CMakeLists.txt" or (name.split("/")[0] in {"include", "src", "tools", "bench"}
            and Path(name).suffix in {".hpp", ".cpp", ".py"})) and (root / name).is_file()}
    evidence = {"schema_version": 1, "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "observed-wire journal v1; complete-day replay with sampled FIFO/state checkpoints",
        "timing_scope": "integrity and equivalence run including hashing and I/O; not a benchmark",
        "environment": {"platform": platform.platform(), "python": platform.python_version()},
        "source": {"git_commit": git(root, "rev-parse", "HEAD"),
                   "git_dirty": bool(git(root, "status", "--porcelain")), "file_sha256": source_hashes},
        "replay_tool_sha256": sha256(tool), "runs": {}, "checks": {}, "passed": False}
    try:
        original = identity(source)
        original_tool = identity(tool)
        source_hash = sha256(source)
        evidence["input"] = {"name": source.name, "bytes": original[2], "sha256": source_hash,
                             "expected_sha256": args.expected_sha256}
        if args.expected_sha256 is not None and source_hash != args.expected_sha256:
            raise ValueError("raw input does not match the retained expected identity")
        journals = [output / name for name in JOURNAL_NAMES]
        created = [run([sys.executable, root / "bench/journal.py", "create", source, journal],
                       output, name, timeout=args.stage_timeout) for name, journal in zip(CREATION_RUNS, journals)]
        evidence["journals"] = [{key: value for key, value in result.items()
            if key not in {"journal", "input", "errors"}} for result in created]
        checks = evidence["checks"]
        journal_identities = [identity(path) for path in journals]
        checks["verified_source_identity"] = all(result.get("source_identity_verified") is True and
            type(result.get("source_bytes")) is int and result["source_bytes"] == original[2] and
            result.get("source_sha256") == source_hash and type(result.get("blocks")) is int and result["blocks"] > 0 and
            result.get("canonical_packing") is True and result.get("input_identity_stable") is True
            for result in created)
        # Canonical v1 packing fills each DATA block except possibly the last.
        expected_blocks = (original[2] + V1_BLOCK_LIMIT - 1) // V1_BLOCK_LIMIT
        checks["valid_creation_metadata"] = all(
            result.get("operation") == "create" and result.get("format") == "itch-observed-wire-journal"
            and type(result.get("schema_version")) is int and result["schema_version"] == 1
            and type(result.get("version")) is int and result["version"] == 1
            and type(result.get("block_payload_limit")) is int and result["block_payload_limit"] == V1_BLOCK_LIMIT
            and result.get("blocks") == expected_blocks
            and type(result.get("journal_bytes")) is int and result["journal_bytes"] == stat[2]
            for result, stat in zip(created, journal_identities))
        if not checks["verified_source_identity"] or not checks["valid_creation_metadata"]:
            raise ValueError("invalid journal creation metadata")
        checks["deterministic_journal_bytes"] = (created[0]["journal_sha256"] == created[1]["journal_sha256"]
            and created[0]["journal_bytes"] == created[1]["journal_bytes"])
        runs = evidence["runs"]
        for name, path in zip(REPLAY_RUNS, (source, *journals)):
            raw = name == "raw"
            csv_path = output / (name + ".checkpoints.csv")
            command = [tool, "--checkpoint-every", args.checkpoint_every, "--max-orders", args.max_orders,
                       "--checkpoints", csv_path, *(["--raw"] if raw else []), path]
            summary = run(command, output, name, timeout=args.stage_timeout)
            validate_replay(summary, original[2], source_hash, args.checkpoint_every, raw,
                            0 if raw else created[0]["blocks"], args.max_orders)
            checkpoint = checkpoint_summary(csv_path, summary, args.checkpoint_every)
            if summary.get("checkpoints") != checkpoint["rows"]:
                raise ValueError(f"{name} checkpoint count differs from its summary")
            runs[name] = {"summary": summary, "checkpoints": checkpoint}
        checks["complete_clean_replays"] = all(run["summary"].get("end_of_messages") is True and
            run["summary"].get("allow_partial") is False and run["summary"].get("final_orders") == 0 and
            run["summary"].get("input_bytes") == original[2] and run["summary"].get("trailing_bytes") == 0
            for run in runs.values())
        checks["journal_replay_identity_metadata"] = all(runs[name]["summary"].get("source_sha256") == source_hash
            and runs[name]["summary"].get("source_identity_verified") is False for name in ("journal-1", "journal-2"))
        excluded = {"format", "source_sha256", "source_identity_verified", "journal_blocks"}
        semantic = [{key: value for key, value in run["summary"].items() if key not in excluded}
                    for run in runs.values()]
        checks["same_semantic_summaries"] = semantic[0] == semantic[1] == semantic[2]
        fingerprints = [run["checkpoints"]["sha256"] for run in runs.values()]
        checks["same_intermediate_checkpoints"] = fingerprints[0] == fingerprints[1] == fingerprints[2]
        checks["nonempty_intermediate_coverage"] = runs["raw"]["checkpoints"]["nonempty_book_rows"] > 0
        checks["input_unchanged"] = identity(source) == original
        checks["tool_unchanged"] = identity(tool) == original_tool and sha256(tool) == evidence["replay_tool_sha256"]
        checks["journals_unchanged"] = all(identity(path) == original_identity and sha256(path) == result["journal_sha256"]
            for path, original_identity, result in zip(journals, journal_identities, created))
        checks["source_code_unchanged"] = all(sha256(root / name) == digest for name, digest in source_hashes.items())
        evidence["passed"] = bool(checks) and all(checks.values())
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        evidence["error"] = f"{type(exc).__name__}: {exc}"
    try:
        with TemporaryDirectory(dir=report_path.parent, prefix=".journal-report-") as directory:
            staged = Path(directory) / report_path.name
            with staged.open("x", encoding="utf-8") as stream:
                json.dump(evidence, stream, indent=2, allow_nan=False)
                stream.write("\n")
            os.link(staged, report_path)
    except OSError as error:
        parser.error(f"Cannot publish journal report: {error}")
    print(f"{'PASS' if evidence['passed'] else 'FAIL'}: {report_path}")
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
