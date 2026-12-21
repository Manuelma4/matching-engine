import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("compare_bbo.py")


class ComparisonPaths(unittest.TestCase):
    def run_comparison(self, work, report, root):
        command = [sys.executable, str(SCRIPT), "--symbol", "TEST", "--output", str(work), "--report", str(report)]
        for flag in ("local-tool", "reference-tool", "archive", "raw-input", "reference-source"):
            command.extend([f"--{flag}", str(root / "absent")])
        return subprocess.run(command, capture_output=True, text=True, check=False)

    def test_existing_link_names_are_rejected_before_creating_artifacts(self):
        for option in ("private", "report.json"):
            with self.subTest(option=option), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                reserved = root / option
                reserved.symlink_to("missing-target")
                result = self.run_comparison(root / "private", root / "report.json", root)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("output directory and report must both be new", result.stderr)
                self.assertEqual(set(root.iterdir()), {reserved})
                self.assertEqual(reserved.readlink(), Path("missing-target"))

    def test_fresh_destinations_can_record_missing_input_as_a_comparison_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "report.json"
            result = self.run_comparison(root / "private", report, root)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            evidence = json.loads(report.read_text(encoding="utf-8"))
            self.assertFalse(evidence["passed"])
            self.assertTrue(any("comparison aborted" in error for error in evidence["errors"]))

    def test_comparison_rejects_aliases_of_one_executable(self):
        for link_kind in ("same", "hard", "symbolic"):
            with self.subTest(link=link_kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                tool = root / "local"
                tool.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
                tool.chmod(0o755)
                reference = root / "reference"
                if link_kind == "hard":
                    reference.hardlink_to(tool)
                elif link_kind == "symbolic":
                    reference.symlink_to(tool)
                else:
                    reference = tool
                data = root / "fixture"
                data.write_bytes(b"fixture")
                report = root / "report.json"
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "--symbol", "TEST", "--output", str(root / "private"),
                     "--report", str(report), "--local-tool", str(tool), "--reference-tool", str(reference),
                     "--archive", str(data), "--raw-input", str(data), "--reference-source", str(root)],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                evidence = json.loads(report.read_text(encoding="utf-8"))
                self.assertFalse(evidence["passed"])
                self.assertTrue(any("distinct executables" in error for error in evidence["errors"]))
                self.assertEqual(evidence["symbols"], [])

    def test_conflicting_destination_parents_are_rejected_before_creating_artifacts(self):
        for case in ("report ancestor", "report parent file", "work parent file"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                reserved = root / "reserved"
                work = root / "private"
                report = root / "report.json"
                if case == "report ancestor":
                    work = report / "private"
                else:
                    reserved.write_text("original", encoding="utf-8")
                    if case == "report parent file":
                        report = reserved / "nested" / "report.json"
                    else:
                        work = reserved / "nested" / "private"
                result = self.run_comparison(work, report, root)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("separate output and report paths with directory parents", result.stderr)
                if case == "report ancestor":
                    self.assertEqual(list(root.iterdir()), [])
                else:
                    self.assertEqual(list(root.iterdir()), [reserved])
                    self.assertEqual(reserved.read_text(encoding="utf-8"), "original")

    def test_summary_size_is_checked_before_parsing(self):
        from unittest.mock import patch

        from compare_bbo import read_summary

        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.json"
            payload = b'{"messages":1}'
            summary.write_bytes(payload)
            errors = []
            with patch("compare_bbo.MAX_SUMMARY_BYTES", len(payload), create=True):
                self.assertEqual(read_summary(summary, "local", errors), {"messages": 1})
                self.assertEqual(errors, [])
                summary.write_bytes(payload + b" ")
                self.assertIsNone(read_summary(summary, "local", errors))
            self.assertTrue(any("size limit" in error for error in errors))


    def test_partial_report_write_keeps_private_logs_and_leaves_no_public_file(self):
        from unittest.mock import patch

        import compare_bbo

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work, report = root / "private", root / "report.json"
            args = ["--symbol", "TEST", "--output", str(work), "--report", str(report)]
            for flag in ("local-tool", "reference-tool", "archive", "raw-input", "reference-source"):
                args.extend([f"--{flag}", str(root / "absent")])

            def partial_write(_evidence, stream, **_kwargs):
                stream.write("{partial")
                raise OSError("simulated report write failure")

            with patch.object(compare_bbo.json, "dump", side_effect=partial_write):
                with self.assertRaises((OSError, SystemExit)) as caught:
                    compare_bbo.main(args)
            self.assertEqual(set(root.iterdir()), {work})
            self.assertIsInstance(caught.exception, SystemExit)
            self.assertEqual(caught.exception.code, 2)
            retry = self.run_comparison(root / "retry-private", report, root)
            self.assertEqual(retry.returncode, 1, retry.stdout + retry.stderr)
            self.assertIs(json.loads(report.read_text())["passed"], False)

    def test_concurrent_report_is_preserved_when_publication_finishes(self):
        from unittest.mock import patch

        import compare_bbo

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work, report = root / "private", root / "report.json"
            args = ["--symbol", "TEST", "--output", str(work), "--report", str(report)]
            for flag in ("local-tool", "reference-tool", "archive", "raw-input", "reference-source"):
                args.extend([f"--{flag}", str(root / "absent")])
            dump = json.dump

            def competing_write(evidence, stream, **kwargs):
                dump(evidence, stream, **kwargs)
                report.write_text("separate comparison", encoding="utf-8")

            with patch.object(compare_bbo.json, "dump", side_effect=competing_write):
                with self.assertRaises(SystemExit) as caught:
                    compare_bbo.main(args)
            self.assertEqual(caught.exception.code, 2)
            self.assertEqual(report.read_text(), "separate comparison")
            self.assertEqual(set(root.iterdir()), {work, report})


class ComparisonSnapshotEncoding(unittest.TestCase):
    def test_snapshot_shares_use_the_unsigned_producer_range(self):
        from compare_bbo import HEADER, read_snapshots

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshots.csv"
            header = ",".join(HEADER) + "\n"
            for shares in ((1 << 64) - 1, 1 << 64):
                with self.subTest(shares=shares):
                    path.write_text(header + f"1000000000,200,{shares},100,{shares}\n", encoding="ascii")
                    errors = []
                    rows = read_snapshots(path, "local", errors)
                    if shares < 1 << 64:
                        self.assertEqual(rows, [(1000000000, 200, shares, 100, shares)])
                        self.assertEqual(errors, [])
                    else:
                        self.assertEqual(rows, [])
                        self.assertTrue(errors)

    def test_snapshot_parser_reads_physical_lines_with_a_byte_limit(self):
        import io
        from unittest.mock import patch

        from compare_bbo import HEADER, read_snapshots

        requests = []

        class GuardedReader(io.StringIO):
            def readline(self, size=-1):
                requests.append(size)
                if size < 0:
                    raise AssertionError("snapshot rows must be read with a fixed limit")
                return super().readline(size)

        header = ",".join(HEADER) + "\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshots.csv"
            errors = []
            text = header + "0" * 2048 + "\n"
            with patch.object(Path, "open", return_value=GuardedReader(text)):
                self.assertEqual(read_snapshots(path, "reference", errors), [])
        self.assertEqual(len(requests), 2)
        self.assertLessEqual(max(requests), 129)
        self.assertEqual(errors, ["reference: snapshot CSV line exceeds 128 bytes at line 2"])

    def test_non_ascii_snapshot_uses_a_stable_diagnostic(self):
        from compare_bbo import HEADER, read_snapshots

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshots.csv"
            header = (",".join(HEADER) + "\n").encode("ascii")
            path.write_bytes(header + b"1000000000,9999999999,0,-9999999999,0\n")
            errors = []
            self.assertEqual(len(read_snapshots(path, "reference", errors)), 1)
            self.assertEqual(errors, [])

            path.write_bytes(header + bytes([255]) + b"\n")
            self.assertEqual(read_snapshots(path, "reference", errors), [])
            self.assertEqual(errors, ["reference: snapshot CSV is not ASCII"])


class ComparisonSummaryNumbers(unittest.TestCase):
    def test_reference_cannot_apply_more_messages_than_it_reads(self):
        from compare_bbo import validate_summary

        summary = {
            "messages_read": 5, "snapshots_written": 1,
            "unknown_refs": 0, "resting_orders": 0, "resting_shares": 0,
            "system_event": "C", "best_bid": None, "best_ask": None,
        }
        for applied in (4, 5, 6):
            with self.subTest(applied=applied):
                errors = []
                document = dict(summary, messages_applied=applied)
                self.assertEqual(validate_summary(document, "reference", "TEST", 100, errors), applied <= 5)
                expected = [] if applied <= 5 else ["reference: messages_applied cannot exceed messages_read"]
                self.assertEqual(errors, expected)

    def test_numeric_extensions_must_be_finite(self):
        import compare_bbo

        for token in ("1e400", "-1e400", "NaN", "1.25e2"):
            with self.subTest(token=token), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "summary.json"
                path.write_text('{"measurement":' + token + '}', encoding="ascii")
                errors = []
                document = compare_bbo.read_summary(path, "fixture", errors)
                if token == "1.25e2":
                    self.assertEqual(document, {"measurement": 125.0})
                    self.assertEqual(errors, [])
                else:
                    self.assertIsNone(document)
                    self.assertEqual(errors, ["fixture: missing or invalid summary (ValueError)"])


class ComparisonEvidenceIdentity(unittest.TestCase):
    def test_peak_order_count_must_cover_visible_sides_without_exceeding_messages(self):
        for peak, two_sided, valid in ((1, False, True), (1, True, False), (2, True, True), (11, True, False)):
            with self.subTest(peak=peak, two_sided=two_sided):
                result, _, _ = self.compare_fixture(peak=peak, two_sided=two_sided)
                self.assertEqual(result["passed"], valid, result["errors"])
                self.assertEqual(result["checks"]["local_peak_orders_consistent"], valid)

    def test_peak_orders_leave_room_to_drain_the_book_and_close(self):
        # Ten messages can accommodate four adds, four removals and C.
        # A fifth add and removal leave no room for the closing event.
        for peak, valid in ((4, True), (5, False)):
            with self.subTest(peak=peak):
                result, _, _ = self.compare_fixture(peak=peak)
                self.assertEqual(result["checks"]["local_peak_orders_consistent"], valid)
                self.assertEqual(result["passed"], valid)

    def test_peak_orders_covers_all_shares_at_both_best_prices(self):
        maximum = (1 << 32) - 1
        for shares, peak, valid in ((maximum, 2, True), (maximum + 1, 2, False),
                                    (maximum + 1, 3, True), ((1 << 64) - 1, 10, False)):
            with self.subTest(shares=shares, peak=peak):
                result, _, _ = self.compare_fixture(peak=peak, ask_size=shares)
                self.assertEqual(result["passed"], valid, result["errors"])
                self.assertEqual(result["checks"]["local_peak_orders_consistent"], valid)

    def test_hashes_are_bound_to_the_outputs_read_for_the_comparison(self):
        for replaced in (None, "local.csv", "reference.json"):
            with self.subTest(replaced=replaced):
                result, csv_hash, summary_identity = self.compare_fixture(replaced=replaced)
                self.assertEqual(result["passed"], replaced is None, result["errors"])
                if replaced == "local.csv":
                    self.assertNotIn("sha256", result["snapshots"]["local"])
                elif replaced == "reference.json":
                    self.assertNotIn("reference", result["summary_files"])
                else:
                    self.assertEqual(result["snapshots"]["local"]["sha256"], csv_hash)
                    self.assertEqual(result["summary_files"]["reference"], summary_identity)

    def compare_fixture(self, *, replaced=None, peak=2, two_sided=True, ask_size=12):
        from unittest.mock import patch

        import compare_bbo as bbo

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local_csv, reference_csv, local_summary, reference_summary = (
                root / name for name in ("local.csv", "reference.csv", "local.json", "reference.json")
            )
            for path in (local_csv, reference_csv):
                bid = "100,10" if two_sided else "-9999999999,0"
                path.write_text(",".join(bbo.HEADER) + f"\n1000000000,200,{ask_size},{bid}\n")
            local_summary.write_text(json.dumps({
                **dict.fromkeys(bbo.ANOMALIES, 0), "schema_version": 1, "locate": 1, "messages": 10,
                "input_bytes": 100, "snapshots_written": 1, "first_snapshot_ns": 10**9,
                "last_snapshot_ns": 10**9, "first_accepted_timestamp_ns": 1, "last_accepted_timestamp_ns": 10**9,
                "next_snapshot_ns": 2 * 10**9, "interval_ns": 10**9, "peak_orders": peak,
                "final_orders": 0, "anomalies": 0, "passed": True, "strict_passed": True,
                "end_of_messages": True, "symbol": "TEST",
            }))
            reference_summary.write_text(json.dumps({
                "messages_read": 10, "messages_applied": 5, "snapshots_written": 1, "unknown_refs": 0,
                "resting_orders": 0, "resting_shares": 0, "system_event": "C", "best_bid": None, "best_ask": None,
            }))

            def against_replacement(reader):
                def read(path, *args, **kwargs):
                    result = reader(path, *args, **kwargs)
                    if path.name == replaced:
                        substitute = root / "updated"
                        substitute.write_bytes(path.read_bytes() + b"\n")
                        substitute.replace(path)
                    return result
                return read

            with patch.object(bbo, "read_snapshots", against_replacement(bbo.read_snapshots)), \
                    patch.object(bbo, "read_summary", against_replacement(bbo.read_summary)):
                result = bbo.compare_outputs(local_csv, reference_csv, local_summary, reference_summary,
                                             "TEST", 100, root / "discrepancies.csv")
            csv_hash = bbo.sha256_file(local_csv)["sha256"]
            summary_identity = bbo.sha256_file(reference_summary)
            return result, csv_hash, summary_identity
