import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from compare_l3 import MAX_CSV_BYTES, MAX_JSON_BYTES, read_export


class ExportSizePreflight(unittest.TestCase):
    def test_refuses_oversized_input_before_hashing_either_file(self):
        for size, name in ((MAX_CSV_BYTES + 1, "orders"), (MAX_JSON_BYTES + 1, "summary")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                paths = {name: Path(directory) / name for name in ("orders", "summary")}
                for path in paths.values():
                    path.touch()
                with paths[name].open("wb") as stream:
                    stream.truncate(size)
                with patch("compare_l3.file_info", side_effect=AssertionError("unexpected hashing")):
                    with self.assertRaisesRegex(ValueError, "exceeds the bounded"):
                        read_export(paths["orders"], paths["summary"])

    def test_unchanged_inputs_reach_both_parsers_and_keep_file_identities(self):
        import hashlib

        with tempfile.TemporaryDirectory() as directory:
            orders, summary = (Path(directory) / name for name in ("orders", "summary"))
            orders.write_bytes(b"fixture orders")
            summary.write_bytes(b"fixture summary")
            with patch("compare_l3.read_summary", return_value={"schema_version": 1}) as metadata, \
                    patch("compare_l3.read_orders", return_value=([], {})) as rows:
                output = read_export(orders, summary)
            metadata.assert_called_once_with(summary.resolve())
            rows.assert_called_once_with(orders.resolve(), output["summary"])
            self.assertEqual(output["files"]["orders"]["sha256"], hashlib.sha256(orders.read_bytes()).hexdigest())
            self.assertEqual(output["files"]["summary"]["sha256"], hashlib.sha256(summary.read_bytes()).hexdigest())

    def test_comparison_rejects_any_oversized_input_before_hashing(self):
        import json

        from compare_l3 import main

        for stage, limit in (("local-orders", MAX_CSV_BYTES), ("reference-summary", MAX_JSON_BYTES)):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                report = root / "report.json"
                names = ("local-orders", "local-summary", "reference-orders", "reference-summary")
                inputs = {name: root / name for name in names}
                for path in inputs.values():
                    path.write_bytes(b"valid size")
                with inputs[stage].open("wb") as stream:
                    stream.truncate(limit + 1)
                argv = ["--report", str(report)]
                for name, path in inputs.items():
                    argv.extend([f"--{name}", str(path)])

                with patch("compare_l3.file_info", side_effect=AssertionError("unexpected hashing")):
                    self.assertEqual(main(argv), 1)
                evidence = json.loads(report.read_bytes())
                self.assertFalse(evidence["passed"])
                self.assertFalse(evidence["checks"]["artefacts_unchanged"])
                kind = "CSV" if stage.endswith("orders") else "JSON"
                self.assertTrue(any(f"bounded {kind} size" in message for message in evidence["errors"]))


class ComparisonReportPublication(unittest.TestCase):
    def test_partial_report_is_not_visible_and_the_path_can_be_retried(self):
        import json

        from compare_l3 import main

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "report.json"
            argv = ["--report", str(report)]
            for name in ("local-orders", "local-summary", "reference-orders", "reference-summary"):
                argv.extend([f"--{name}", str(root / name)])
            before = list(root.iterdir())

            def short_write(_report, stream, **_kwargs):
                stream.write('{"passed":')
                self.assertFalse(report.exists())
                raise OSError("short write")

            with patch("compare_l3.json.dump", side_effect=short_write):
                with self.assertRaisesRegex(SystemExit, "2"):
                    main(argv)
            self.assertEqual(list(root.iterdir()), before)
            self.assertEqual(main(argv), 1)
            self.assertFalse(json.loads(report.read_bytes())["passed"])

    def test_competing_report_stays_intact(self):
        import json

        from compare_l3 import main

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "report.json"
            argv = ["--report", str(report)]
            for name in ("local-orders", "local-summary", "reference-orders", "reference-summary"):
                argv.extend([f"--{name}", str(root / name)])
            serialize = json.dump

            def concurrent_report(value, stream, **options):
                serialize(value, stream, **options)
                report.write_bytes(b"earlier report")

            with patch("compare_l3.json.dump", side_effect=concurrent_report):
                with self.assertRaisesRegex(SystemExit, "2"):
                    main(argv)
            self.assertEqual(report.read_bytes(), b"earlier report")
            self.assertEqual(list(root.iterdir()), [report])


class OrderCsvLineBounds(unittest.TestCase):
    def test_orders_reject_an_overlong_line_before_reading_its_remainder(self):
        import io

        from compare_l3 import ORDER_HEADER, read_orders

        header = ",".join(ORDER_HEADER) + "\n"
        data = header + "0" * 2048 + "\n"
        requests = []

        class GuardedReader(io.StringIO):
            def readline(self, size=-1):
                if size < 0:
                    raise AssertionError("orders must read physical lines with a byte bound")
                requests.append(size)
                return super().readline(size)

        with tempfile.TemporaryDirectory() as directory:
            orders = Path(directory) / "orders.csv"
            orders.write_text(data, encoding="ascii")
            with patch.object(Path, "open", return_value=GuardedReader(data)):
                with self.assertRaisesRegex(ValueError, "excessive or noncanonical physical line"):
                    read_orders(orders, {"states": []})
            self.assertEqual(len(requests), 2)
            self.assertLessEqual(max(requests), 257)


class SummaryReadBounds(unittest.TestCase):
    def test_summary_checks_the_bytes_read_after_size_preflight(self):
        import io

        from compare_l3 import read_summary

        requests = []

        class GuardedReader(io.BytesIO):
            def read(self, size=-1):
                requests.append(size)
                return super().read(size)

        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.json"
            summary.write_bytes(b"{}")
            with patch("compare_l3.MAX_JSON_BYTES", 8), \
                    patch.object(Path, "open", return_value=GuardedReader(b" " * 9 + b"{}")) as opened:
                with self.assertRaisesRegex(ValueError, "summary exceeds the bounded JSON size"):
                    read_summary(summary)
            opened.assert_called_once_with("rb")
            self.assertEqual(requests, [9])


class SourceFrameSpacing(unittest.TestCase):
    def test_prefix_offsets_account_for_frames_between_requested_states(self):
        import json

        from compare_l3 import VALIDATION_KEYS, read_summary

        def state(state_id, sequence, offset):
            empty = {"orders": 0, "levels": 0, "shares": 0, "best_price4": None}
            return {
                "state_id": state_id, "symbol": "TEST", "locate": 1,
                "source": {"sequence": sequence, "frame_offset": offset,
                           "frame_end_offset": offset + 14, "timestamp_ns": sequence,
                           "type": "S", "body_bytes": 12},
                "bid": empty, "ask": empty, "exported_orders": 0, "complete": True,
            }

        cases = [
            ("valid", [(1, 0), (3, 28)], None),
            ("first frame starts late", [(1, 1), (3, 29)], "frame spacing"),
            ("unrecorded frame has no bytes", [(1, 0), (3, 14)], "frame spacing"),
            ("consecutive frames have a gap", [(1, 0), (2, 15)], "frame spacing"),
        ]
        for name, points, error in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory:
                states = [state(index, *point) for index, point in enumerate(points, 1)]
                summary = {
                    "schema_version": 1, "boundary": "post_message", "input_bytes": 128,
                    "scanned_messages": points[-1][0], "consumed_prefix_bytes": points[-1][1] + 14,
                    "validation_scope": "selected_symbols_only",
                    "validation": dict.fromkeys(VALIDATION_KEYS, 0), "states": states, "passed": True,
                }
                path = Path(directory) / "summary.json"
                path.write_text(json.dumps(summary))
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        read_summary(path)
                else:
                    self.assertEqual(read_summary(path), summary)

    def test_same_frame_orders_share_one_message_budget_across_symbols(self):
        import json

        from compare_l3 import VALIDATION_KEYS, read_summary

        source = {"sequence": 2, "frame_offset": 38, "frame_end_offset": 76,
                  "timestamp_ns": 10, "type": "A", "body_bytes": 36}
        states = [
            {"state_id": i, "symbol": symbol, "locate": i, "source": source, "complete": True,
             "exported_orders": 1,
             "bid": {"orders": 1, "levels": 1, "shares": 10, "best_price4": 10000},
             "ask": {"orders": 0, "levels": 0, "shares": 0, "best_price4": None}}
            for i, symbol in enumerate(("AAA", "BBB"), 1)
        ]
        summary = {
            "schema_version": 1, "boundary": "post_message", "input_bytes": 76,
            "scanned_messages": 2, "consumed_prefix_bytes": 76, "validation_scope": "selected_symbols_only",
            "validation": dict.fromkeys(VALIDATION_KEYS, 0), "states": states, "passed": True,
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary.json"
            path.write_text(json.dumps(summary))
            self.assertEqual(read_summary(path), summary)
            states[1]["bid"]["orders"] = states[1]["exported_orders"] = 2
            path.write_text(json.dumps(summary))
            with self.assertRaisesRegex(ValueError, "orders exceed"):
                read_summary(path)

    @staticmethod
    def deep_export():
        from compare_l3 import VALIDATION_KEYS

        inventory = b"""state_id,side,price4,fifo_rank,reference,shares
1,B,10000,1,1,10
1,B,10000,2,2,10
1,B,9950,1,3,10
1,S,10100,1,4,10
"""
        source = {"sequence": 8, "frame_offset": 250, "frame_end_offset": 288,
                  "timestamp_ns": 10, "type": "A", "body_bytes": 36}
        state = {
            "state_id": 1, "symbol": "TEST", "locate": 1, "source": source, "complete": True,
            "exported_orders": 4,
            "bid": {"orders": 3, "levels": 2, "shares": 30, "best_price4": 10000},
            "ask": {"orders": 1, "levels": 1, "shares": 10, "best_price4": 10100},
        }
        summary = {
            "schema_version": 1, "boundary": "post_message", "input_bytes": 300,
            "scanned_messages": 8, "consumed_prefix_bytes": 288, "validation_scope": "selected_symbols_only",
            "validation": dict.fromkeys(VALIDATION_KEYS, 0), "states": [state], "passed": True,
        }
        return summary, inventory

    def test_adjacent_trade_cannot_reorder_displayed_fifo(self):
        import json

        from compare_l3 import LENGTHS
        from identified_history import _export

        summary, inventory = self.deep_export()
        first, = summary["states"]
        rows = inventory.splitlines(keepends=True)[1:]
        following = b"".join(b"2" + row[1:] for row in rows)
        swapped = following.replace(b",1,1,10", b",1,2,10").replace(b",2,2,10", b",2,1,10")
        replaced = swapped.replace(b",2,1,10", b",2,5,10")
        with tempfile.TemporaryDirectory() as directory:
            orders, manifest = Path(directory) / "orders.csv", Path(directory) / "summary.json"
            for kind, after in (("U", replaced), ("P", following)):
                end = 288 + 2 + LENGTHS[kind]
                source = dict(sequence=9, frame_offset=288, frame_end_offset=end,
                              timestamp_ns=11, type=kind, body_bytes=LENGTHS[kind])
                summary.update(scanned_messages=9, input_bytes=end, consumed_prefix_bytes=end,
                               states=[first, dict(first, state_id=2, source=source)])
                manifest.write_text(json.dumps(summary))
                orders.write_bytes(inventory + after)
                read_export(orders, manifest)
                _export(manifest.read_bytes(), orders.read_bytes())
            orders.write_bytes(inventory + swapped)
            with self.assertRaisesRegex(ValueError, "displayed orders"):
                read_export(orders, manifest)
            with self.subTest(reader="history"), self.assertRaisesRegex(ValueError, "displayed orders"):
                _export(manifest.read_bytes(), orders.read_bytes())

            # A trade sampled for another symbol still accounts for frame 9.
            empty = dict(orders=0, levels=0, shares=0, best_price4=None)
            other = dict(first, state_id=2, symbol="OTHER", locate=2, source=source,
                         bid=empty, ask=empty, exported_orders=0)
            for observed in (False, True):
                start = end if observed else 288 + 2 + LENGTHS["U"]
                last = dict(source, sequence=10, timestamp_ns=12, frame_offset=start,
                            frame_end_offset=start + 2 + LENGTHS["P"])
                states = [first, other] if observed else [first]
                index = len(states) + 1
                states.append(dict(first, state_id=index, source=last))
                summary.update(scanned_messages=10, input_bytes=last["frame_end_offset"],
                               consumed_prefix_bytes=last["frame_end_offset"], states=states)
                manifest.write_text(json.dumps(summary))
                if not observed:
                    orders.write_bytes(inventory + replaced)
                    read_export(orders, manifest)
                    _export(manifest.read_bytes(), orders.read_bytes())
                    continue
                for book in (following, swapped):
                    orders.write_bytes(inventory + b"".join(
                        b"3" + row[1:] for row in book.splitlines(keepends=True)))
                    if book == following:
                        read_export(orders, manifest)
                        _export(manifest.read_bytes(), orders.read_bytes())
                    else:
                        with self.subTest(reader="file"), self.assertRaisesRegex(ValueError, "displayed orders"):
                            read_export(orders, manifest)
                        with self.subTest(reader="blob"), self.assertRaisesRegex(ValueError, "displayed orders"):
                            _export(manifest.read_bytes(), orders.read_bytes())

    def test_single_book_update_surrounded_by_observed_trades(self):
        import json

        from compare_l3 import LENGTHS
        from identified_history import _export

        summary, inventory = self.deep_export()
        first, = summary["states"]
        empty = dict(orders=0, levels=0, shares=0, best_price4=None)
        with tempfile.TemporaryDirectory() as directory:
            orders, manifest = Path(directory) / "orders.csv", Path(directory) / "summary.json"
            for kinds in ("PU", "UP", "PUP", "PAP", "PXP", "UUP"):
                states = [first]
                offset = 288
                for index, kind in enumerate(kinds, 2):
                    end = offset + 2 + LENGTHS[kind]
                    source = dict(sequence=index + 7, frame_offset=offset, frame_end_offset=end,
                                  timestamp_ns=index + 9, type=kind, body_bytes=LENGTHS[kind])
                    state = dict(first, state_id=index, source=source)
                    if index <= len(kinds):
                        state.update(symbol="OTHER", locate=2, bid=empty, ask=empty, exported_orders=0)
                    states.append(state)
                    offset = end
                summary.update(scanned_messages=source["sequence"], input_bytes=end,
                               consumed_prefix_bytes=end, states=states)
                manifest.write_text(json.dumps(summary))
                for refs in ((1, 2), (5, 2)):
                    # Replacing 1 by 5 leaves 2 first. A second U could move 2 back.
                    book = [f"{index},B,10000,{rank},{ref},10" for rank, ref in enumerate(refs, 1)]
                    book.extend([f"{index},B,9950,1,3,10", f"{index},S,10100,1,4,10"])
                    orders.write_bytes(inventory + ("\n".join(book) + "\n").encode())
                    with self.subTest(kinds=kinds, refs=refs):
                        if refs == (1, 2) or kinds == "UUP":
                            read_export(orders, manifest)
                            _export(manifest.read_bytes(), orders.read_bytes())
                        else:
                            with self.assertRaisesRegex(ValueError, "displayed orders"):
                                read_export(orders, manifest)
                            with self.assertRaisesRegex(ValueError, "displayed orders"):
                                _export(manifest.read_bytes(), orders.read_bytes())

    def test_live_reference_needs_departure_before_arrival_on_another_symbol(self):
        import json

        from compare_l3 import LENGTHS
        from identified_history import _export

        summary, inventory = self.deep_export()
        first, = summary["states"]
        empty = dict(orders=0, levels=0, shares=0, best_price4=None)
        with tempfile.TemporaryDirectory() as directory:
            orders, manifest = Path(directory) / "orders.csv", Path(directory) / "summary.json"
            single = ("DA", "XPF", "UU", "DDA", "DAA", "DAAD", "UDU")
            double = ("DDAA", "DADA", "UUUU", "DUDU", "DAP")
            for kinds in ("P", "X", "PUP", "AA", "XX", "AD", "FPX", "AU", "UD", *single, *double):
                states = [first]
                offset = 288
                for index, kind in enumerate(kinds, 2):
                    end = offset + 2 + LENGTHS[kind]
                    source = dict(sequence=index + 7, frame_offset=offset, frame_end_offset=end,
                                  timestamp_ns=index + 9, type=kind, body_bytes=LENGTHS[kind])
                    states.append(dict(first, state_id=index, symbol="THIRD", locate=3, source=source,
                                       bid=empty, ask=empty, exported_orders=0))
                    offset = end
                states[-1].update(symbol="OTHER", locate=2, exported_orders=2,
                                  bid=dict(orders=2, levels=1, shares=20, best_price4=10000))
                if kinds == "DAP":
                    # Omit the delete and add. The gap prevents inferring ownership.
                    index = 2
                    states = [first, dict(states[-1], state_id=index)]
                summary.update(scanned_messages=source["sequence"], input_bytes=end,
                               consumed_prefix_bytes=end, states=states)
                manifest.write_text(json.dumps(summary))
                for needed, refs in enumerate(((5, 6), (2, 5), (1, 2))):
                    book = "".join(f"{index},B,10000,{rank},{ref},10\n" for rank, ref in enumerate(refs, 1))
                    orders.write_bytes(inventory + book.encode())
                    with self.subTest(kinds=kinds, refs=refs):
                        capacity = 2 if kinds in double else int(kinds in single)
                        if needed > capacity:
                            with self.assertRaisesRegex(ValueError, "changed symbols"):
                                read_export(orders, manifest)
                            with self.assertRaisesRegex(ValueError, "changed symbols"):
                                _export(manifest.read_bytes(), orders.read_bytes())
                        else:
                            read_export(orders, manifest)
                            _export(manifest.read_bytes(), orders.read_bytes())

    def test_shared_departures_across_sampled_destinations(self):
        import json

        from compare_l3 import LENGTHS
        from identified_history import _export

        summary, inventory = self.deep_export()
        first, = summary["states"]
        empty = dict(orders=0, levels=0, shares=0, best_price4=None)
        bid = dict(orders=1, levels=1, shares=10, best_price4=10000)
        with tempfile.TemporaryDirectory() as directory:
            orders, manifest = Path(directory) / "orders.csv", Path(directory) / "summary.json"
            for kinds in ("DA", "DAP", "UU", "DAA", "DDAA", "DADA", "UUUU"):
                states = [first]
                offset = 288
                for index, kind in enumerate(kinds, 2):
                    end = offset + 2 + LENGTHS[kind]
                    source = dict(sequence=index + 7, frame_offset=offset, frame_end_offset=end,
                                  timestamp_ns=index + 9, type=kind, body_bytes=LENGTHS[kind])
                    states.append(dict(first, state_id=index, symbol="THIRD", locate=3, source=source,
                                       bid=empty, ask=empty, exported_orders=0))
                    offset = end
                # The two destinations may be sampled on the same frame
                # or with a non-book trade between their observations.
                other = index - 1 if kinds == "DAP" else index
                states[other - 1].update(symbol="OTHER", locate=2, bid=bid, exported_orders=1)
                states.append(dict(first, state_id=index + 1, symbol="FOURTH", locate=4, source=source,
                                   bid=bid, ask=empty, exported_orders=1))
                summary.update(scanned_messages=source["sequence"], input_bytes=end,
                               consumed_prefix_bytes=end, states=states)
                manifest.write_text(json.dumps(summary))
                orders.write_bytes(inventory + f"{other},B,10000,1,1,10\n{index + 1},B,10000,1,2,10\n".encode())
                with self.subTest(kinds=kinds):
                    if len(kinds) < 4:
                        with self.assertRaisesRegex(ValueError, "changed symbols"):
                            read_export(orders, manifest)
                        with self.assertRaisesRegex(ValueError, "changed symbols"):
                            _export(manifest.read_bytes(), orders.read_bytes())
                    else:
                        read_export(orders, manifest)
                        _export(manifest.read_bytes(), orders.read_bytes())

    def test_arrivals_from_different_books_cannot_reuse_an_old_add(self):
        from compare_l3 import validate_displayed_orders

        def sample(symbol, sequence, kind, size=1):
            return dict(symbol=symbol, source=dict(sequence=sequence, type=kind), exported_orders=size)

        # Both references move into C, but the first has left by the
        # second sample. The two intervening deletes cannot add ref 2.
        states = [sample("A", 8, "A"), sample("B", 8, "A"), sample("D", 9, "D", 0),
                  sample("C", 10, "A"), sample("D", 11, "D", 0), sample("D", 12, "D", 0)]
        rows = [dict(reference=ref) for ref in (1, 2, 1, 2)]
        with self.assertRaisesRegex(ValueError, "changed symbols"):
            validate_displayed_orders(states + [sample("C", 12, "D")], rows)
        validate_displayed_orders(states + [sample("C", 13, "A")], rows)
        # A missing frame can hide the add.
        validate_displayed_orders(states + [sample("C", 14, "P")], rows)

    def test_fixed_role_updates_need_only_one_sighting_check_per_exit(self):
        from compare_l3 import fits_symbol_transfers

        class Sightings(list):
            reads = 0

            def __getitem__(self, index):
                self.reads += 1
                return super().__getitem__(index)

        seen = Sightings(reversed(range(64)))
        updates = list(enumerate("DF" * 64, 1))
        self.assertTrue(fits_symbol_transfers(seen, updates))
        self.assertLessEqual(seen.reads, 64)
        # An exit on the sighting frame is too early. Replacements can
        # fill either role, but the same frame cannot fill both.
        self.assertFalse(fits_symbol_transfers([1], [(1, "D"), (2, "A")]))
        self.assertTrue(fits_symbol_transfers([0, 0], list(enumerate("DUUA", 1))))
        self.assertFalse(fits_symbol_transfers([0, 0], list(enumerate("ADUU", 1))))

    def test_replacement_shares_a_frame_only_at_a_common_symbol(self):
        from compare_l3 import validate_displayed_orders

        def sample(symbol, seq, kind, size=1):
            return dict(symbol=symbol, source=dict(sequence=seq, type=kind), exported_orders=size)

        rows = [dict(reference=ref) for ref in (1, 2, 1, 2)]
        start = [sample("A", 8, "P"), sample("B", 8, "P")]
        updates = [sample("OTHER", 9, "D", 0), sample("OTHER", 10, "U", 0)]
        # The replacement in B can remove 2 while bringing in 1.
        validate_displayed_orders(start + updates + [sample("B", 11, "A"), sample("C", 11, "A")], rows)
        separate = [sample("C", 11, "A"), sample("D", 11, "A")]
        validate_displayed_orders(start + updates[:1] + separate, rows)
        with self.assertRaisesRegex(ValueError, "changed symbols"):
            validate_displayed_orders(start + updates + separate, rows)

    def test_independent_symbol_transfers_still_share_the_feed(self):
        from compare_l3 import validate_displayed_orders

        def sample(symbol, sequence, kind, size=1):
            return dict(symbol=symbol, source=dict(sequence=sequence, type=kind), exported_orders=size)

        rows = [dict(reference=ref) for ref in (1, 2, 1, 2)]
        for kinds in ("DA", "DAP", "DDA", "DAA", "UU", "DADA", "DDAA", "UUUU"):
            states = [sample("A", 8, "D"), sample("B", 8, "D")]
            for seq, kind in enumerate(kinds, 9):
                states.append(sample("OTHER", seq, kind, 0))
            states.extend([sample("C", seq, kind), sample("D", seq, kind)])
            with self.subTest(kinds=kinds):
                if len(kinds) < 4:
                    with self.assertRaisesRegex(ValueError, "changed symbols"):
                        validate_displayed_orders(states, rows)
                else:
                    validate_displayed_orders(states, rows)
                # The missing interval breaks the chain of evidence.
                validate_displayed_orders(states[:2] + states[-2:], rows)

    def test_two_symbols_cannot_claim_the_same_replacement(self):
        import json

        from compare_l3 import LENGTHS
        from identified_history import _export

        summary, inventory = self.deep_export()
        first, = summary["states"]
        other = dict(first, state_id=2, symbol="OTHER", locate=2, exported_orders=1,
                     bid=dict(orders=1, levels=1, shares=10, best_price4=10000),
                     ask=dict(orders=0, levels=0, shares=0, best_price4=None))
        initial = inventory + b"2,B,10000,1,5,10\n"
        with tempfile.TemporaryDirectory() as directory:
            orders, manifest = Path(directory) / "orders.csv", Path(directory) / "summary.json"
            for mode in ("same", "trade", "second", "gap"):
                seq = 10 if mode == "gap" else 9
                start = 288 + (2 + LENGTHS["U"] if mode == "gap" else 0)
                end = start + 2 + LENGTHS["U"]
                update = dict(sequence=seq, frame_offset=start, frame_end_offset=end,
                              timestamp_ns=11, type="U", body_bytes=LENGTHS["U"])
                last = update
                if mode in ("trade", "second"):
                    kind = "P" if mode == "trade" else "U"
                    last = dict(sequence=10, frame_offset=end, frame_end_offset=end + 2 + LENGTHS[kind],
                                timestamp_ns=12, type=kind, body_bytes=LENGTHS[kind])
                summary.update(scanned_messages=last["sequence"], input_bytes=last["frame_end_offset"],
                               consumed_prefix_bytes=last["frame_end_offset"],
                               states=[first, other, dict(first, state_id=3, source=update),
                                       dict(other, state_id=4, source=last)])
                manifest.write_text(json.dumps(summary))
                for a, b in ((2, 5), (6, 5), (2, 7), (6, 7)):
                    book = (f"3,B,10000,1,1,10\n3,B,10000,2,{a},10\n3,B,9950,1,3,10\n"
                            f"3,S,10100,1,4,10\n4,B,10000,1,{b},10\n")
                    orders.write_bytes(initial + book.encode())
                    with self.subTest(mode=mode, refs=(a, b)):
                        if mode in ("same", "trade") and (a, b) == (6, 7):
                            with self.assertRaisesRegex(ValueError, "multiple symbols"):
                                read_export(orders, manifest)
                            with self.assertRaisesRegex(ValueError, "multiple symbols"):
                                _export(manifest.read_bytes(), orders.read_bytes())
                        else:
                            read_export(orders, manifest)
                            _export(manifest.read_bytes(), orders.read_bytes())

    def test_replacement_joins_the_tail_and_preserves_survivors(self):
        import json

        from compare_l3 import LENGTHS
        from identified_history import _export

        summary, inventory = self.deep_export()
        first, = summary["states"]
        end = 288 + 2 + LENGTHS["U"]
        source = dict(sequence=9, frame_offset=288, frame_end_offset=end,
                      timestamp_ns=11, type="U", body_bytes=LENGTHS["U"])
        summary.update(scanned_messages=9, input_bytes=end, consumed_prefix_bytes=end,
                       states=[first, dict(first, state_id=2, source=source)])
        with tempfile.TemporaryDirectory() as directory:
            orders, manifest = Path(directory) / "orders.csv", Path(directory) / "summary.json"
            manifest.write_text(json.dumps(summary))
            for refs, valid in (((1, 2), True), ((2, 1), True), ((2, 5), True), ((1, 5), True),
                                ((5, 2), False), ((5, 6), False), ((5, 1), False)):
                rows = [f"2,B,10000,{rank},{ref},10" for rank, ref in enumerate(refs, 1)]
                rows.extend(["2,B,9950,1,3,10", "2,S,10100,1,4,10"])
                orders.write_bytes(inventory + ("\n".join(rows) + "\n").encode())
                with self.subTest(refs=refs):
                    if valid:
                        read_export(orders, manifest)
                        _export(manifest.read_bytes(), orders.read_bytes())
                    else:
                        with self.assertRaisesRegex(ValueError, "replacement"):
                            read_export(orders, manifest)
                        with self.assertRaisesRegex(ValueError, "replacement"):
                            _export(manifest.read_bytes(), orders.read_bytes())

            # Move either way between existing prices. Only ranks shift for survivors.
            for bids in ([(10000, 1, 2), (9950, 1, 3), (9950, 2, 5)],
                         [(10000, 1, 1), (10000, 2, 2), (10000, 3, 5)]):
                levels = len({price for price, _, _ in bids})
                summary["states"][1]["bid"] = dict(first["bid"], levels=levels)
                manifest.write_text(json.dumps(summary))
                rows = [f"2,B,{price},{rank},{ref},10" for price, rank, ref in bids]
                orders.write_bytes(inventory + ("\n".join(rows) + "\n2,S,10100,1,4,10\n").encode())
                read_export(orders, manifest)
                _export(manifest.read_bytes(), orders.read_bytes())

    def test_one_add_joins_the_tail_without_changing_existing_orders(self):
        import json

        from compare_l3 import LENGTHS
        from identified_history import _export

        summary, inventory = self.deep_export()
        first, = summary["states"]
        with tempfile.TemporaryDirectory() as directory:
            orders, manifest = Path(directory) / "orders.csv", Path(directory) / "summary.json"
            for kind in ("A", "F"):
                end = 288 + 2 + LENGTHS[kind]
                source = dict(sequence=9, frame_offset=288, frame_end_offset=end,
                              timestamp_ns=11, type=kind, body_bytes=LENGTHS[kind])
                cases = [
                    ([(1, 10), (2, 10)], True),   # Another symbol changed.
                    ([(1, 10), (2, 10), (5, 8)], True),
                    ([(5, 8), (1, 10), (2, 10)], False),
                    ([(1, 10), (5, 8), (2, 10)], False),
                    ([(2, 10), (1, 10), (5, 8)], False),
                    ([(1, 9), (2, 11), (5, 8)], False),
                    ([(2, 10), (1, 10)], False),
                ]
                for queue, valid in cases:
                    bid = dict(first["bid"], orders=len(queue) + 1, shares=10 + sum(q for _, q in queue))
                    second = dict(first, state_id=2, source=source, bid=bid, exported_orders=len(queue) + 2)
                    summary.update(scanned_messages=9, input_bytes=end, consumed_prefix_bytes=end,
                                   states=[first, second])
                    manifest.write_text(json.dumps(summary))
                    rows = [f"2,B,10000,{rank},{ref},{q}" for rank, (ref, q) in enumerate(queue, 1)]
                    rows.extend(["2,B,9950,1,3,10", "2,S,10100,1,4,10"])
                    orders.write_bytes(inventory + ("\n".join(rows) + "\n").encode())
                    with self.subTest(kind=kind, queue=queue):
                        if valid:
                            read_export(orders, manifest)
                            _export(manifest.read_bytes(), orders.read_bytes())
                        else:
                            with self.assertRaisesRegex(ValueError, "addition"):
                                read_export(orders, manifest)
                            with self.assertRaisesRegex(ValueError, "addition"):
                                _export(manifest.read_bytes(), orders.read_bytes())

    def test_one_reduction_preserves_other_orders_and_priority(self):
        import json

        from compare_l3 import LENGTHS
        from identified_history import _export

        summary, inventory = self.deep_export()
        first, = summary["states"]
        with tempfile.TemporaryDirectory() as directory:
            orders, manifest = Path(directory) / "orders.csv", Path(directory) / "summary.json"
            for kind in ("X", "E", "C", "D"):
                end = 288 + 2 + LENGTHS[kind]
                source = dict(sequence=9, frame_offset=288, frame_end_offset=end,
                              timestamp_ns=11, type=kind, body_bytes=LENGTHS[kind])
                cases = [
                    ([(1, 10), (2, 10)], True),   # Another symbol changed.
                    ([(2, 10)], True),            # The survivor takes rank one.
                    ([(1, 10)], True),
                    ([(2, 10), (1, 10)], False),  # Same totals, reversed queue.
                    ([(5, 10)], False),           # A reduction cannot add a reference.
                ]
                if kind != "D":
                    cases.extend([([(1, 8), (2, 10)], True), ([(1, 9), (2, 9)], False)])
                for queue, valid in cases:
                    bid = dict(first["bid"], orders=len(queue) + 1, shares=10 + sum(q for _, q in queue))
                    second = dict(first, state_id=2, source=source, bid=bid, exported_orders=len(queue) + 2)
                    summary.update(scanned_messages=9, input_bytes=end, consumed_prefix_bytes=end,
                                   states=[first, second])
                    manifest.write_text(json.dumps(summary))
                    rows = [f"2,B,10000,{rank},{ref},{q}" for rank, (ref, q) in enumerate(queue, 1)]
                    rows.extend(["2,B,9950,1,3,10", "2,S,10100,1,4,10"])
                    orders.write_bytes(inventory + ("\n".join(rows) + "\n").encode())
                    with self.subTest(kind=kind, queue=queue):
                        if valid:
                            read_export(orders, manifest)
                            _export(manifest.read_bytes(), orders.read_bytes())
                        else:
                            with self.assertRaisesRegex(ValueError, "reduction"):
                                read_export(orders, manifest)
                            with self.assertRaisesRegex(ValueError, "reduction"):
                                _export(manifest.read_bytes(), orders.read_bytes())

    def test_inventory_changes_fit_between_requested_frames(self):
        import json

        from compare_l3 import read_summary
        from identified_history import _export

        empty = {"orders": 0, "levels": 0, "shares": 0, "best_price4": None}
        for growing in (True, False):
            for gap in (3, 4):
                with self.subTest(growing=growing, gap=gap), tempfile.TemporaryDirectory() as directory:
                    summary, inventory = self.deep_export()
                    full, = summary["states"]
                    if growing:
                        source = dict(sequence=8 - gap, frame_offset=122, frame_end_offset=136,
                                      timestamp_ns=5, type="S", body_bytes=12)
                        full["state_id"] = 2
                        inventory = inventory.replace(b"\n1,", b"\n2,")
                    else:
                        source = dict(sequence=8 + gap, frame_offset=351, frame_end_offset=372,
                                      timestamp_ns=15, type="D", body_bytes=19)
                        summary.update(scanned_messages=8 + gap, input_bytes=372, consumed_prefix_bytes=372)
                    flat = dict(full, state_id=1 if growing else 2, source=source,
                                exported_orders=0, bid=empty, ask=empty)
                    summary["states"] = [flat, full] if growing else [full, flat]
                    data = json.dumps(summary).encode()
                    path = Path(directory) / "summary.json"
                    path.write_bytes(data)
                    if gap == 4:
                        self.assertEqual(read_summary(path), summary)
                        self.assertEqual(_export(data, inventory)["coverage"]["empty_books"], 1)
                    else:
                        with self.assertRaisesRegex(ValueError, "inventory change"):
                            read_summary(path)
                        with self.assertRaisesRegex(ValueError, "inventory change"):
                            _export(data, inventory)

    def test_adjacent_frames_limit_which_sides_can_change_without_order_loss(self):
        import json

        from compare_l3 import LENGTHS, read_summary
        from identified_history import _export

        for kind, sides, delta, valid in (
            ("P", (), 0, True), ("P", ("bid",), -1, False), ("E", ("bid",), -1, True),
            ("E", ("bid", "ask"), -1, False), ("E", ("bid",), 1, False),
            ("C", ("ask",), 1, False), ("X", ("bid",), 1, False),
            ("U", ("ask",), 1, True), ("A", ("bid",), 1, False), ("D", ("ask",), -1, False),
        ):
            with self.subTest(kind=kind, sides=sides, delta=delta), tempfile.TemporaryDirectory() as directory:
                summary, inventory = self.deep_export()
                first, = summary["states"]
                end = 288 + 2 + LENGTHS[kind]
                source = dict(sequence=9, frame_offset=288, frame_end_offset=end,
                              timestamp_ns=11, type=kind, body_bytes=LENGTHS[kind])
                second = dict(first, state_id=2, source=source)
                rows = inventory.splitlines(keepends=True)[1:]
                for side, index in (("bid", 0), ("ask", 3)):
                    if side in sides:
                        second[side] = dict(first[side], shares=first[side]["shares"] + delta)
                        rows[index] = rows[index].replace(b",10\n", f",{10 + delta}\n".encode())
                if kind == "U":
                    rows[3] = rows[3].replace(b",4,11", b",5,11")
                inventory += b"".join(b"2," + row[2:] for row in rows)
                summary.update(scanned_messages=9, input_bytes=end, consumed_prefix_bytes=end,
                               states=[first, second])
                data = json.dumps(summary).encode()
                path = Path(directory) / "summary.json"
                path.write_bytes(data)
                if valid:
                    self.assertEqual(read_summary(path), summary)
                    self.assertEqual(_export(data, inventory)["summary"], summary)
                else:
                    with self.assertRaisesRegex(ValueError, "inventory change"):
                        read_summary(path)
                    with self.assertRaisesRegex(ValueError, "inventory change"):
                        _export(data, inventory)

    def test_adjacent_adds_and_removals_move_one_order_quantity(self):
        from compare_l3 import U32, validate_inventory_changes

        def state(sequence, kind, orders, shares):
            return dict(symbol="TEST", source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=orders, levels=1, shares=shares, best_price4=100),
                        ask=dict(orders=0))

        for kind in "AFECXD":
            direction = 1 if kind in "AF" else -1
            first = state(8, "A", 3, U32 + 10)
            for size in (-1, 0, 1, U32, U32 + 1):
                with self.subTest(kind=kind, size=size):
                    second = state(9, kind, 3 + direction, U32 + 10 + direction * size)
                    if 1 <= size <= U32:
                        validate_inventory_changes([first, second])
                    else:
                        with self.assertRaisesRegex(ValueError, "inventory change"):
                            validate_inventory_changes([first, second])
            if kind in "ECX":
                # A partially filled order must have at least one share left.
                validate_inventory_changes([first, state(9, kind, 3, 11)])
                with self.assertRaisesRegex(ValueError, "inventory change"):
                    validate_inventory_changes([first, state(9, kind, 3, 10)])
            # An intervening replacement can also change the remaining volume.
            validate_inventory_changes([first, state(10, kind, 3 + direction, U32 + 10)])

    def test_adjacent_replacement_exchanges_two_positive_order_sizes(self):
        from compare_l3 import U32, validate_inventory_changes

        def state(sequence, delta):
            return dict(symbol="TEST", source=dict(sequence=sequence, type="U"),
                        bid=dict(orders=3, shares=U32 + 10 + delta, levels=1, best_price4=100),
                        ask=dict(orders=0))

        for sign in (-1, 1):
            validate_inventory_changes([state(8, 0), state(9, sign * (U32 - 1))])
            with self.assertRaisesRegex(ValueError, "inventory change"):
                validate_inventory_changes([state(8, 0), state(9, sign * U32)])
            # Two replacements can exceed the single-frame limit.
            validate_inventory_changes([state(8, 0), state(10, sign * U32)])

    def test_quantity_changes_fit_the_intervening_frames(self):
        from compare_l3 import U32, validate_inventory_changes

        def state(sequence, kind, extra, count=3):
            return dict(symbol="TEST", source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=count, shares=count + extra, levels=1, best_price4=100),
                        ask=dict(orders=0))

        step = U32 - 1
        for kind, count in (("U", 3), ("A", 4), ("F", 4)):
            validate_inventory_changes([state(8, "U", 0), state(10, kind, 2 * step, count)])
            with self.assertRaisesRegex(ValueError, "quantity"):
                validate_inventory_changes([state(8, "U", 0), state(10, kind, 2 * step + 1, count)])
        for kind, count in (("U", 3), ("D", 2), ("X", 3)):
            validate_inventory_changes([state(8, "U", 2 * step), state(10, kind, 0, count)])
            with self.assertRaisesRegex(ValueError, "quantity"):
                validate_inventory_changes([state(8, "U", 2 * step + 1), state(10, kind, 0, count)])
        # Only the omitted frame can affect displayed shares before a trade print.
        validate_inventory_changes([state(8, "U", 0), state(10, "P", step)])
        with self.assertRaisesRegex(ValueError, "quantity"):
            validate_inventory_changes([state(8, "U", 0), state(10, "P", step + 1)])

    def test_quantity_changes_share_capacity_across_sides_and_symbols(self):
        from compare_l3 import U32, validate_inventory_changes

        def state(seq, symbol, bid, ask):
            def side(price, extra):
                return dict(orders=2, levels=1, shares=2 + extra, best_price4=price)
            return dict(symbol=symbol, source=dict(sequence=seq, type="U"),
                        bid=side(100, bid), ask=side(110, ask))

        step = U32 - 1
        for direction in (1, -1):
            lo, hi = (0, 2 * step) if direction == 1 else (2 * step, 0)
            for across_symbols in (False, True):
                def sample(seq, extra):
                    if across_symbols:
                        return [state(seq, name, extra, 0) for name in ("TEST", "OTHER")]
                    return [state(seq, "TEST", extra, extra)]

                with self.assertRaisesRegex(ValueError, "quantity"):
                    validate_inventory_changes(sample(12, lo) + sample(15, hi))
                validate_inventory_changes(sample(12, lo) + sample(16, hi))

    def test_gaps_share_frames_between_orders_quantities_and_price_levels(self):
        from compare_l3 import validate_inventory_changes

        def state(seq, kind, bids=4, levels=1, ask_shares=1):
            return dict(symbol="TEST", source=dict(sequence=seq, type=kind),
                        bid=dict(orders=bids, levels=levels, shares=bids, best_price4=100),
                        ask=dict(orders=1, levels=1, shares=ask_shares, best_price4=110))

        before = state(12, "A")
        # Two bid adds cannot also replace the ask. Three bid replacements
        # can split four orders across four prices, but a print cannot.
        for after in (state(14, "A", bids=6, ask_shares=2), state(14, "U", levels=4),
                      state(15, "P", levels=4), state(15, "U", levels=4, ask_shares=2)):
            with self.subTest(after=after), self.assertRaisesRegex(ValueError, "frame"):
                validate_inventory_changes([before, after])
            later = dict(after["source"], sequence=after["source"]["sequence"] + 1)
            validate_inventory_changes([before, dict(after, source=later)])

    def test_adjacent_frames_can_create_or_drop_only_one_price_level(self):
        from compare_l3 import validate_inventory_changes

        for side, sign in (("bid", 1), ("ask", -1)):
            def state(seq, kind, levels, move=0):
                orders = 3 + (kind == "A") - (kind == "D")
                result = dict(symbol="TEST", source=dict(sequence=seq, type=kind),
                              bid=dict(orders=0), ask=dict(orders=0))
                result[side] = dict(orders=orders, levels=levels, shares=10 * orders, best_price4=100 + sign * move)
                return result

            for kind, before, after, move in (
                ("U", 1, 3, 0), ("U", 3, 1, 0), ("U", 1, 2, -1), ("U", 2, 1, 1),
                ("A", 2, 1, 0), ("A", 2, 2, 1), ("D", 1, 2, 0), ("D", 2, 2, -1),
            ):
                with self.subTest(side=side, kind=kind, before=before, after=after, move=move):
                    with self.assertRaisesRegex(ValueError, "inventory change"):
                        validate_inventory_changes([state(8, "U", before), state(9, kind, after, move)])
            for kind, levels, move in (("A", 3, 1), ("D", 1, -1), ("U", 2, -1), ("U", 3, 0)):
                validate_inventory_changes([state(8, "U", 2), state(9, kind, levels, move)])
            validate_inventory_changes([state(8, "U", 1), state(10, "U", 3)])

    def test_moving_a_single_level_requires_replacing_every_order(self):
        from compare_l3 import validate_inventory_changes

        for side in ("bid", "ask"):
            def state(seq, price, orders=3, shares=30):
                result = dict(symbol="TEST", source=dict(sequence=seq, type="U"),
                              bid=dict(orders=0), ask=dict(orders=0))
                result[side] = dict(orders=orders, levels=1, shares=shares, best_price4=price)
                return result

            for price in (99, 101):
                for seq in (9, 10):
                    with self.subTest(side=side, price=price, seq=seq):
                        with self.assertRaisesRegex(ValueError, "single level"):
                            validate_inventory_changes([state(8, 100), state(seq, price)])
                validate_inventory_changes([state(8, 100), state(11, price)])
                validate_inventory_changes([state(8, 100, 1), state(9, price, 1)])
            validate_inventory_changes([state(8, 100), state(9, 100, shares=29)])

    def test_disjoint_prices_need_frames_that_can_retire_and_add_orders(self):
        from compare_l3 import validate_inventory_changes

        for side, sign in (("bid", 1), ("ask", -1)):
            def state(seq, kind, levels, price):
                result = dict(symbol="TEST", source=dict(sequence=seq, type=kind),
                              bid=dict(orders=0), ask=dict(orders=0))
                result[side] = dict(orders=3, levels=levels, shares=30, best_price4=price)
                return result

            for old, new, move in ((1, 1, 1), (1, 2, -1), (2, 1, 1)):
                start = state(8, "U", old, 100)
                price = 100 + sign * move
                for kind in ("P", "A", "D"):
                    with self.subTest(side=side, old=old, new=new, kind=kind):
                        with self.assertRaisesRegex(ValueError, "single level"):
                            validate_inventory_changes([start, state(11, kind, new, price)])
                        validate_inventory_changes([start, state(12, kind, new, price)])
                validate_inventory_changes([start, state(11, "U", new, price)])
            # A better bid or lower ask can appear without moving the old level.
            validate_inventory_changes([state(8, "U", 1, 100), state(9, "U", 2, 100 + sign)])

    def test_disjoint_moves_share_replacement_frames(self):
        from compare_l3 import validate_inventory_changes

        def state(seq, offset, symbol="TEST", both=True):
            def side(price):
                return dict(orders=2, levels=1, shares=20, best_price4=price)
            return dict(symbol=symbol, source=dict(sequence=seq, type="U"),
                        bid=side(100 - offset), ask=side(110 + offset) if both else dict(orders=0))

        for symbols in (["TEST"], ["TEST", "OTHER"]):
            def sample(seq, offset):
                return [state(seq, offset, symbol, len(symbols) == 1) for symbol in symbols]

            for end in (10, 11):
                with self.assertRaisesRegex(ValueError, "shared"):
                    validate_inventory_changes(sample(8, 0) + sample(end, 1))
            validate_inventory_changes(sample(8, 0) + sample(12, 1))

    def test_partial_fill_cannot_also_remove_an_unobserved_order(self):
        from compare_l3 import validate_inventory_changes

        def state(symbol, sequence, kind, shares):
            return dict(symbol=symbol, source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=int(shares > 0), shares=shares, levels=int(shares > 0),
                                 best_price4=100 if shares else None), ask=dict(orders=0))

        last = [state("A", 9, "E", 9), state("B", 9, "E", 0)]
        for pair in (last, last[::-1]):
            # Only a delete at 8 leaves the execution at 9 free to reduce A.
            before = state("B", 7, "A", 10)
            validate_inventory_changes([before, state("A", 8, "D", 10), *pair])
            with self.assertRaisesRegex(ValueError, "inventory change"):
                validate_inventory_changes([before, state("A", 8, "P", 10), *pair])

    def test_witnessed_execution_cannot_supply_a_missing_add(self):
        import json

        from compare_l3 import read_summary
        from identified_history import _export

        summary, inventory = self.deep_export()
        state, = summary["states"]
        # Four live orders need all four frames to be adds. A and C
        # have the same encoded length but only A can grow inventory.
        summary.update(scanned_messages=4)
        state["source"].update(sequence=4, frame_offset=114, frame_end_offset=152)
        summary.update(input_bytes=152, consumed_prefix_bytes=152)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary.json"
            path.write_text(json.dumps(summary))
            self.assertEqual(read_summary(path), summary)
            self.assertEqual(_export(path.read_bytes(), inventory)["coverage"]["states"], 1)
            state["source"]["type"] = "C"
            path.write_text(json.dumps(summary))
            with self.assertRaisesRegex(ValueError, "inventory change"):
                read_summary(path)
            with self.assertRaisesRegex(ValueError, "inventory change"):
                _export(path.read_bytes(), inventory)

    def test_retained_export_checks_space_for_frames_in_the_prefix(self):
        import json

        from identified_history import _export

        summary, inventory = self.deep_export()
        source = summary["states"][0]["source"]
        self.assertEqual(_export(json.dumps(summary).encode(), inventory)["coverage"]["deep_multiorder_states"], 1)
        source["sequence"] = summary["scanned_messages"] = 3
        with self.assertRaisesRegex(ValueError, "orders exceed"):
            _export(json.dumps(summary).encode(), inventory)
        source["sequence"] = summary["scanned_messages"] = 8
        source.update(frame_offset=0, frame_end_offset=38)
        summary["consumed_prefix_bytes"] = 38
        with self.assertRaisesRegex(ValueError, "source frame spacing"):
            _export(json.dumps(summary).encode(), inventory)

    def test_price_levels_must_fit_between_best_price_and_side_limit(self):
        import json

        from compare_l3 import I32, read_summary

        for side, valid, invalid in (("bid", 2, 1), ("ask", I32 - 1, I32)):
            with self.subTest(side=side), tempfile.TemporaryDirectory() as directory:
                summary, _ = self.deep_export()
                state, = summary["states"]
                state[side].update(best_price4=valid, orders=2, levels=2, shares=2)
                state["exported_orders"] = state["bid"]["orders"] + state["ask"]["orders"]
                path = Path(directory) / "summary.json"
                path.write_text(json.dumps(summary))
                self.assertEqual(read_summary(path), summary)
                state[side]["best_price4"] = invalid
                path.write_text(json.dumps(summary))
                with self.assertRaisesRegex(ValueError, "price levels"):
                    read_summary(path)

    def test_summary_share_capacity_is_checked_before_parsing_order_rows(self):
        import json

        from compare_l3 import read_summary

        for side in ("bid", "ask"):
            with self.subTest(side=side), tempfile.TemporaryDirectory() as directory:
                summary, inventory = self.deep_export()
                counts = summary["states"][0][side]
                counts["shares"] = counts["orders"] * ((1 << 32) - 1)
                path = Path(directory) / "summary.json"
                path.write_text(json.dumps(summary))
                self.assertEqual(read_summary(path), summary)

                counts["shares"] += 1
                path.write_text(json.dumps(summary))
                orders = Path(directory) / "orders.csv"
                orders.write_bytes(inventory)
                with patch("compare_l3.read_orders", side_effect=AssertionError("unexpected CSV parsing")):
                    with self.assertRaisesRegex(ValueError, "shares exceed"):
                        read_export(orders, path)


class SharedInventoryBudget(unittest.TestCase):
    def test_interleaved_symbols_cannot_claim_the_same_frames(self):
        from compare_l3 import validate_inventory_changes

        def state(symbol, sequence, orders):
            return dict(symbol=symbol, source=dict(sequence=sequence, type="D" if sequence > 10 else "A"),
                        exported_orders=orders, ask=dict(orders=0),
                        bid=dict(orders=orders, shares=orders, levels=int(bool(orders)),
                                 best_price4=100 if orders else None))

        # A needs both messages after 10. B cannot also shrink after 11
        # unless a third message is available. Earlier spare frames do not help.
        prefix = [state("A", 10, 2), state("B", 11, 1), state("A", 12, 0)]
        with self.assertRaisesRegex(ValueError, "inventory change"):
            validate_inventory_changes(prefix + [state("B", 12, 0)])
        validate_inventory_changes(prefix + [state("B", 13, 0)])
        validate_inventory_changes(prefix + [state("B", 12, 1)])

    def test_a_replacement_cannot_remove_an_order(self):
        from compare_l3 import validate_inventory_changes

        states = [dict(symbol="A", source=dict(sequence=1, type="A"), exported_orders=1,
                       bid=dict(orders=1, shares=1), ask=dict(orders=0)),
                  dict(symbol="A", source=dict(sequence=2, type="U"), exported_orders=0,
                       bid=dict(orders=0, shares=0), ask=dict(orders=0))]
        with self.assertRaisesRegex(ValueError, "inventory change"):
            validate_inventory_changes(states)
        states[1]["source"]["type"] = "X"
        validate_inventory_changes(states)

    def test_first_sighting_cannot_reuse_frames_that_changed_another_symbol(self):
        from compare_l3 import validate_inventory_changes

        def state(symbol, sequence, orders, shares):
            return dict(symbol=symbol, source=dict(sequence=sequence, type="A"),
                        bid=dict(orders=orders, levels=1, shares=shares, best_price4=100),
                        ask=dict(orders=0, shares=0))

        # A needs one add and a later replacement. B needs two adds even
        # though the first sample of B comes at the end of the gap.
        first = state("A", 1, 1, 1)
        for last in (3, 4):
            a = state("A", last, 1, 2)
            b = state("B", last, 2, 2)
            for pair in ([a, b], [b, a]):
                if last == 3:
                    with self.assertRaisesRegex(ValueError, "frame"):
                        validate_inventory_changes([first, *pair])
                else:
                    validate_inventory_changes([first, *pair])

    def test_initial_exports_share_the_prefix_even_at_distinct_sequences(self):
        from compare_l3 import validate_inventory_changes

        states = [dict(symbol="A", source=dict(sequence=2, type="A"), exported_orders=2,
                       bid=dict(orders=2), ask=dict(orders=0)),
                  dict(symbol="B", source=dict(sequence=3, type="F"), exported_orders=2,
                       bid=dict(orders=2), ask=dict(orders=0))]
        with self.assertRaisesRegex(ValueError, "inventory change"):
            validate_inventory_changes(states)
        states[1]["source"]["sequence"] = 4
        validate_inventory_changes(states)

    def test_flat_total_can_still_require_a_removal_and_an_add(self):
        from compare_l3 import validate_inventory_changes

        for bid, ask in ((1, 0), (0, 1)):
            with self.subTest(bid=bid):
                first = dict(symbol="A", source=dict(sequence=1, type="A"), exported_orders=1,
                             bid=dict(orders=bid, shares=bid), ask=dict(orders=ask, shares=ask))
                switched = dict(symbol="A", source=dict(sequence=2, type="U"), exported_orders=1,
                                bid=dict(orders=ask, shares=ask), ask=dict(orders=bid, shares=bid))
                for kind in ("U", "D", "A"):
                    switched["source"]["type"] = kind
                    with self.assertRaisesRegex(ValueError, "inventory change"):
                        validate_inventory_changes([first, switched])
                # The missing second frame could have removed the old order.
                switched["source"]["sequence"] = 3
                validate_inventory_changes([first, switched])

    def test_best_price_changes_compete_for_frames_even_at_constant_depth(self):
        from compare_l3 import validate_inventory_changes

        def quote(symbol, sequence, price, kind):
            return dict(symbol=symbol, source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=2, levels=2, shares=10, best_price4=price),
                        ask=dict(orders=0, levels=0, shares=0, best_price4=None))

        before = [quote(symbol, 6, 100, "A") for symbol in ("A", "B")]
        after = [quote(symbol, 8, 101, "U") for symbol in ("A", "B")]
        # Two unshared replacements can improve both bids. A trade print
        # observed on C rules out using frame seven for either replacement.
        validate_inventory_changes(before + after)
        trade = quote("C", 7, 100, "P")
        validate_inventory_changes(before + [trade, after[0]])
        with self.assertRaisesRegex(ValueError, "frame"):
            validate_inventory_changes(before + [trade] + after)

    def test_constant_order_count_needs_a_replacement_or_two_frames_for_a_new_quote(self):
        from compare_l3 import validate_inventory_changes

        def quote(symbol, sequence, price, kind):
            return dict(symbol=symbol, source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=2, levels=2, shares=10, best_price4=price),
                        ask=dict(orders=0, levels=0, shares=0, best_price4=None))

        first = quote("A", 6, 100, "A")
        trade = quote("C", 7, 100, "P")
        for price in (99, 101):
            validate_inventory_changes([first, trade, quote("A", 8, price, "U")])
            for kind in ("A", "D"):
                last = quote("A", 8, price, kind)
                # With frame seven unknown, a delete and an add can do it.
                validate_inventory_changes([first, last])
                with self.assertRaisesRegex(ValueError, "price moves"):
                    validate_inventory_changes([first, trade, last])

    def test_quote_changes_need_a_level_on_each_side_of_flat_depth(self):
        from compare_l3 import validate_inventory_changes

        def state(sequence, kind, orders, price, levels=2):
            return dict(symbol="A", source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=orders, levels=levels, shares=orders, best_price4=price),
                        ask=dict(orders=0, levels=0, shares=0, best_price4=None))

        first = state(6, "A", 3, 100)
        trade = state(7, "P", 3, 100)
        trade["symbol"] = "B"
        # An add can improve the bid by creating a level. A delete can
        # worsen it by removing the best level. Neither can do both jobs.
        for kind, orders, price, depth in (("A", 4, 101, 3), ("D", 2, 99, 1)):
            validate_inventory_changes([first, trade, state(8, kind, orders, price, depth)])
            last = state(8, kind, orders, price)
            validate_inventory_changes([first, last])
            with self.assertRaisesRegex(ValueError, "level"):
                validate_inventory_changes([first, trade, last])

    def test_net_orders_cannot_also_consume_opposite_share_changes(self):
        from compare_l3 import validate_inventory_changes

        def state(symbol, sequence, orders, shares):
            return dict(symbol=symbol, source=dict(sequence=sequence, type="P"),
                        bid=dict(orders=orders, levels=2, shares=shares, best_price4=100),
                        ask=dict(orders=0, levels=0, shares=0, best_price4=None))

        first = state("A", 6, 3, 10)
        trade = state("B", 7, 2, 2)
        for orders, shares in ((4, 9), (2, 11)):
            last = state("A", 9, orders, shares)
            # A replacement followed by an add or delete fits two gaps.
            validate_inventory_changes([first, last])
            validate_inventory_changes([first, trade, state("A", 9, orders, 10 + orders - 3)])
            with self.assertRaisesRegex(ValueError, "frame capacity"):
                validate_inventory_changes([first, trade, last])

    def test_net_adds_cannot_remove_levels_and_deletes_cannot_create_them(self):
        from compare_l3 import validate_inventory_changes

        def state(symbol, sequence, orders, levels):
            return dict(symbol=symbol, source=dict(sequence=sequence, type="P"),
                        bid=dict(orders=orders, levels=levels, shares=orders, best_price4=100),
                        ask=dict(orders=0, levels=0, shares=0, best_price4=None))

        trade = state("B", 7, 1, 1)
        for start, end in ((3, 4), (4, 3)):
            before = state("A", 6, start, 2)
            after = state("A", 9, end, 2 + start - end)
            # A replacement can merge or split a level before the net change.
            validate_inventory_changes([before, after])
            validate_inventory_changes([before, trade, state("A", 9, end, 2)])
            with self.assertRaisesRegex(ValueError, "frame capacity"):
                validate_inventory_changes([before, trade, after])

    def test_share_growth_at_flat_order_count_needs_an_outgoing_order(self):
        from compare_l3 import validate_inventory_changes

        def state(side, sequence, kind, shares):
            empty = dict(orders=0, levels=0, shares=0, best_price4=None)
            row = dict(symbol="A", source=dict(sequence=sequence, type=kind), bid=empty, ask=empty)
            row[side] = dict(orders=3, levels=2, shares=shares, best_price4=100)
            return row

        trade = state("bid", 7, "P", 10)
        trade["symbol"] = "B"
        for side in ("bid", "ask"):
            first = state(side, 6, "A", 10)
            # A partial execution needs no incoming order. A replacement
            # can increase shares while retiring the old order in one frame.
            validate_inventory_changes([first, trade, state(side, 8, "E", 9)])
            validate_inventory_changes([first, trade, state(side, 8, "U", 11)])
            for kind in ("A", "F"):
                last = state(side, 8, kind, 11)
                validate_inventory_changes([first, last])  # an unobserved delete at 7
                with self.assertRaisesRegex(ValueError, "frame capacity"):
                    validate_inventory_changes([first, trade, last])

    def test_share_loss_at_flat_order_count_cannot_be_a_lone_delete(self):
        from compare_l3 import validate_inventory_changes

        def state(symbol, sequence, kind, shares):
            return dict(symbol=symbol, source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=3, levels=2, shares=shares, best_price4=100),
                        ask=dict(orders=0, levels=0, shares=0, best_price4=None))

        first = state("A", 6, "A", 10)
        trade = state("B", 7, "P", 10)
        for kind in ("X", "C", "E", "U"):
            validate_inventory_changes([first, trade, state("A", 8, kind, 9)])
        last = state("A", 8, "D", 9)
        validate_inventory_changes([first, last])  # an add could precede the delete
        with self.assertRaisesRegex(ValueError, "frame capacity"):
            validate_inventory_changes([first, trade, last])

    def test_lost_level_needs_an_incoming_order_to_keep_order_count(self):
        from compare_l3 import validate_inventory_changes

        def state(symbol, sequence, kind, levels, shares):
            return dict(symbol=symbol, source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=3, levels=levels, shares=shares, best_price4=100),
                        ask=dict(orders=0, levels=0, shares=0, best_price4=None))

        first = state("A", 6, "A", 2, 10)
        trade = state("B", 7, "P", 2, 10)
        # A replacement can move the sole bid at 99 to 100 and reduce its size.
        validate_inventory_changes([first, trade, state("A", 8, "U", 1, 9)])
        for kind in ("X", "C", "E"):
            last = state("A", 8, kind, 1, 9)
            validate_inventory_changes([first, last])  # an unseen add at 100 could offset the removal
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "frame capacity"):
                validate_inventory_changes([first, trade, last])

    def test_whole_quote_move_and_level_loss_compete_for_incoming_frames(self):
        from compare_l3 import validate_inventory_changes

        def bid(symbol, sequence, kind, price, levels):
            return dict(symbol=symbol, source=dict(sequence=sequence, type=kind),
                        bid=dict(orders=2, levels=levels, shares=2, best_price4=price),
                        ask=dict(orders=0, levels=0, shares=0, best_price4=None))

        before = [bid("A", 6, "A", 100, 1), bid("B", 7, "P", 100, 2)]
        # Moving both A bids to 101 consumes frames 8 and 9. B can
        # consolidate its two levels with a replacement, not a lone delete.
        moved = bid("A", 9, "U", 101, 1)
        validate_inventory_changes(before + [moved, bid("B", 10, "U", 100, 1)])
        validate_inventory_changes(before + [moved, bid("B", 11, "D", 100, 1)])
        with self.assertRaisesRegex(ValueError, "frame capacity"):
            validate_inventory_changes(before + [moved, bid("B", 10, "D", 100, 1)])
