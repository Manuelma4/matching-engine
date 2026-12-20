import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


VALIDATOR = Path(__file__).with_name("validate_journal.py")
FEED = VALIDATOR.parents[2] / "tests/fixtures/itch-census/valid-frame.bin"


class JournalValidationArguments(unittest.TestCase):
    def test_report_write_failure_does_not_publish_partial_evidence(self):
        import validate_journal

        def interrupted_write(_evidence, stream, **_kwargs):
            stream.write('{"passed":')
            raise OSError("test write error")

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "reports"
            report = Path(directory) / "evidence.json"
            args = [str(VALIDATOR), str(FEED), "--replay-tool", sys.executable,
                    "--output", str(output), "--report", str(report), "--expected-sha256", "0" * 64]
            with (patch.object(sys, "argv", args), patch.object(validate_journal.json, "dump", interrupted_write),
                  self.assertRaises((OSError, SystemExit))):
                validate_journal.main()
            self.assertFalse(report.exists())
            self.assertEqual(list(Path(directory).iterdir()), [output])

    def test_creation_metadata_must_match_each_journal_before_replay(self):
        import journal
        import validate_journal

        for changes in ({}, {"journal_bytes": 1}, {"version": True}, {"schema_version": 1.0},
                        {"operation": "verify"}, {"input_identity_stable": False}, {"format": "raw"},
                        {"blocks": 2}, {"block_payload_limit": 1024}, {"block_payload_limit": 1048576.0}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "reports"
                args = [str(VALIDATOR), str(FEED), "--replay-tool", sys.executable, "--output", str(output)]

                def create(command, _output, name, **kwargs):
                    if name == "raw" and not changes:
                        raise ValueError("reached raw replay")
                    self.assertIn(name, validate_journal.CREATION_RUNS, "unexpected replay")
                    report = journal.create(command[-2], command[-1])
                    # The second creation must stand on its own even if the first is correct.
                    if "blocks" in changes and name == validate_journal.CREATION_RUNS[0]:
                        return report
                    return {**report, **changes}

                with patch.object(sys, "argv", args), patch.object(validate_journal, "run", create):
                    self.assertEqual(validate_journal.main(), 1)
                report = json.loads((output / "evidence.json").read_text())
                self.assertFalse(report["passed"])
                self.assertEqual(report["runs"], {})
                self.assertIn("creation metadata" if changes else "reached raw replay", report["error"])

    def test_canonical_block_count_at_the_payload_boundary(self):
        import journal
        import validate_journal

        for size, blocks in ((journal.BLOCK_LIMIT, 1), (journal.BLOCK_LIMIT + 1, 2)):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "source.bin"
                source.write_bytes(bytes(size))
                output = Path(directory) / "reports"
                args = [str(VALIDATOR), str(source), "--replay-tool", sys.executable, "--output", str(output)]

                def create(command, _output, name, **kwargs):
                    if name == "raw":
                        raise ValueError("reached raw replay")
                    return journal.create(command[-2], command[-1])

                with patch.object(sys, "argv", args), patch.object(validate_journal, "run", create):
                    self.assertEqual(validate_journal.main(), 1)
                report = json.loads((output / "evidence.json").read_text())
                self.assertIn("reached raw replay", report["error"])
                self.assertEqual([entry["blocks"] for entry in report["journals"]], [blocks, blocks])

    def test_explicit_empty_source_digest_fails_before_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "reports"
            result = subprocess.run(
                [sys.executable, str(VALIDATOR), str(FEED), "--replay-tool", sys.executable,
                 "--output", str(output), "--expected-sha256", ""],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("expected SHA-256", result.stderr)
            self.assertFalse(output.exists())

    def test_out_of_range_checkpoint_spacing_leaves_no_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "reports"
            result = subprocess.run(
                [sys.executable, str(VALIDATOR), str(FEED), "--replay-tool", sys.executable,
                 "--output", str(output), "--checkpoint-every", str(1 << 64)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("uint64 checkpoint spacing", result.stderr)
            self.assertFalse(output.exists())

    def test_unavailable_report_parent_leaves_no_artifacts(self):
        for relative in ("missing/report.json", "reports/nested/report.json", "reports"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output = root / "reports"
                result = subprocess.run(
                    [sys.executable, str(VALIDATOR), str(FEED), "--replay-tool", sys.executable,
                     "--output", str(output), "--report", str(root / relative),
                     "--expected-sha256", "0" * 64],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("one created by --output", result.stderr)
                self.assertFalse(output.exists())

    def test_reports_use_an_existing_parent_or_the_new_output_directory(self):
        for output, relative in (
            ("reports", "report.json"),
            ("reports", "reports/report.json"),
            ("nested/reports", "nested/report.json"),
        ):
            with self.subTest(output=output, relative=relative), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                report = root / relative
                result = subprocess.run(
                    [sys.executable, str(VALIDATOR), str(FEED), "--replay-tool", sys.executable,
                     "--output", str(root / output), "--report", str(report),
                     "--expected-sha256", "0" * 64],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertIn("raw input does not match the retained expected identity", report.read_text())

    def test_report_cannot_use_a_private_artifact_filename(self):
        for name in ("day-1.jnl", "day-2.jnl", "create-1.json", "create-2.stderr",
                     "raw.json", "journal-1.stderr", "journal-2.checkpoints.csv",
                     "RAW.JSON"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "reports"
                result = subprocess.run(
                    [sys.executable, str(VALIDATOR), str(FEED), "--replay-tool", sys.executable,
                     "--output", str(output), "--report", str(output / name),
                     "--expected-sha256", "0" * 64],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("reserved journal artifact", result.stderr)
                self.assertFalse(output.exists())


class JournalCheckpointEvidence(unittest.TestCase):
    def test_replay_and_comparison_reject_impossible_message_counters(self):
        from compare_storage import semantic
        from validate_journal import validate_replay

        evidence = VALIDATOR.parents[1] / "docs/validation/2026-10-22-journal/canonical_journal.json"
        report = json.loads(evidence.read_text())["runs"]["raw"]["summary"]
        capacity = report["peak_orders"]
        report.update(max_orders=capacity, max_levels=capacity, reference_index="open_addressed")

        def journal(row):
            validate_replay(row, row["input_bytes"], "", row["checkpoint_every"], True, 0, capacity)

        def storage(row):
            semantic(row, row["input_bytes"], "open_addressed", capacity, capacity)

        # A session containing only system events can have an empty book.
        empty = {**report, "adds": 0, "peak_orders": 0, "executions": 0,
                 "executed_shares": 0, "non_printable_shares": 0}
        journal(empty)
        for counter in ("adds", "executions"):
            with self.subTest(counter=counter), self.assertRaisesRegex(ValueError, "message counters"):
                journal({**empty, counter: 1})

        for check in (journal, storage):
            check(report)
            check({**report, "executions": 2, "executed_shares": 0xffffffff, "non_printable_shares": 0xffffffff})
            check({**report, "executions": 2, "executed_shares": 0x100000000, "non_printable_shares": 0})
            # A full execution may remove an order, but a broken trade cannot.
            half, remainder = divmod(report["messages"] - 1, 2)
            packed = {**report, "adds": half, "broken_trades": remainder,
                      "trade_shares": 0, "cross_shares": 0}
            check(packed)
            # Even without a zero-length end record, the closing system event needs a slot.
            with self.assertRaisesRegex(ValueError, "message counters"):
                check({**packed, "broken_trades": remainder + 1})
            for trades, crosses in [(1, 0), (0, 1)]:
                with self.subTest(check=check.__name__, trades=trades, crosses=crosses):
                    with self.assertRaisesRegex(ValueError, "message counters"):
                        check({**packed, "trade_shares": trades, "cross_shares": crosses})
            # Two spare slots can fit one P and one Q, or two P messages.
            spare = {**packed, "adds": half - 1}
            check({**spare, "trade_shares": 0xffffffff, "cross_shares": 1})
            check({**spare, "trade_shares": 0x100000000})
            with self.assertRaisesRegex(ValueError, "message counters"):
                check({**spare, "trade_shares": 0x100000000, "cross_shares": 1})
            for changes in ({"adds": half + 1}, {"adds": half, "broken_trades": 2},
                            {"adds": capacity - 1}, {"executions": report["messages"]},
                            {"broken_trades": report["messages"]}, {"executions": 0},
                            {"executions": 1, "executed_shares": 1, "non_printable_shares": 1},
                            {"executions": 2, "executed_shares": 0x100000000, "non_printable_shares": 1}):
                with self.subTest(check=check.__name__, changes=changes):
                    with self.assertRaisesRegex(ValueError, "message counters"):
                        check({**report, **changes})

    def test_summary_covers_the_requested_order_capacity(self):
        from validate_journal import validate_replay

        evidence = VALIDATOR.parents[1] / "docs/validation/2026-10-22-journal/canonical_journal.json"
        report = json.loads(evidence.read_text())["runs"]["raw"]["summary"]
        capacity = report["peak_orders"]
        report["max_orders"] = capacity
        inputs = (report["input_bytes"], "", report["checkpoint_every"], True, 0)
        validate_replay(report, *inputs, capacity)
        for changes in ({"max_orders": capacity + 1}, {"peak_orders": capacity + 1}, {"max_orders": True}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, "requested order capacity"):
                    validate_replay({**report, **changes}, *inputs, capacity)

    def test_checkpoint_offsets_leave_space_for_every_declared_frame(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        report = {"messages": 3, "input_bytes": 44, "end_records": 1, "peak_orders": 1, "adds": 1,
                  "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
        header = "sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash"

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"

            def write(intermediate):
                rows = [header, f"2,{intermediate},0,1,{fingerprint},{fingerprint}",
                        f"3,42,10,0,{fingerprint},{fingerprint}"]
                path.write_text("\n".join(rows) + "\n")

            write(28)
            self.assertEqual(checkpoint_summary(path, report, 2)["rows"], 2)
            for impossible in (27, 29):
                with self.subTest(intermediate=impossible):
                    write(impossible)
                    with self.assertRaisesRegex(ValueError, "offset span cannot hold"):
                        checkpoint_summary(path, report, 2)

    def test_checkpoint_span_is_bounded_by_the_frame_length_prefix(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        maximum = 2 + 0xffff
        header = "sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            # Keep the overall byte count plausible. Only the second span is impossible.
            for span in (maximum, maximum + 1):
                end = 28 + span
                report = {"messages": 3, "input_bytes": end, "end_records": 0, "peak_orders": 1, "adds": 1,
                          "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
                path.write_text(f"{header}\n2,28,1,1,{fingerprint},{fingerprint}\n"
                                f"3,{end},2,0,{fingerprint},{fingerprint}\n")
                if span == maximum:
                    self.assertEqual(checkpoint_summary(path, report, 2)["rows"], 2)
                else:
                    with self.assertRaisesRegex(ValueError, "offset span"):
                        checkpoint_summary(path, report, 2)

    def test_checkpoint_rows_require_canonical_unsigned_fields(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        report = {"messages": 2, "input_bytes": 30, "end_records": 1, "peak_orders": 1, "adds": 1,
                  "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
        header = "sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash"
        first = ["1", "14", "0", "1"]
        final = ["2", "28", "10", "0"]

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"

            def write(values):
                lines = [header, ",".join([*values, fingerprint, fingerprint]),
                         ",".join([*final, fingerprint, fingerprint])]
                path.write_text("\n".join(lines) + "\n")

            write(first)
            self.assertEqual(checkpoint_summary(path, report, 1)["nonempty_book_rows"], 1)
            for column, value in [(0, "+1"), (1, "0"), (1, "1_2"), (2, " 0"), (3, "01")]:
                with self.subTest(column=column, value=value):
                    mutated = list(first)
                    mutated[column] = value
                    write(mutated)
                    with self.assertRaisesRegex(ValueError, "checkpoint"):
                        checkpoint_summary(path, report, 1)


class JournalTimeoutArguments(unittest.TestCase):
    def test_invalid_stage_timeout_leaves_no_evidence(self):
        for timeout in ("0", "-1", "inf", "nan"):
            with self.subTest(timeout=timeout), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "reports"
                result = subprocess.run(
                    [sys.executable, str(VALIDATOR), str(FEED), "--replay-tool", sys.executable,
                     "--output", str(output), f"--stage-timeout={timeout}"],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("stage timeout must be a positive finite number of seconds", result.stderr)
                self.assertFalse(output.exists())


class JournalStageEvidence(unittest.TestCase):
    def test_out_of_range_float_retains_private_stage_summary(self):
        from validate_journal import run

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            for name, value in (("overflow", "1e309"), ("negative-overflow", "-1e309")):
                with self.subTest(value=value):
                    summary = '{"passed":true,"timing":{"seconds":' + value + '}}'
                    command = [sys.executable, "-c", f"print({summary!r})"]
                    with self.assertRaisesRegex(ValueError, "invalid JSON summary"):
                        run(command, output, name)
                    self.assertEqual((output / f"{name}.json").read_text().strip(), summary)

            summary = '{"passed":true,"timing":{"seconds":1.25e1}}'
            command = [sys.executable, "-c", f"print({summary!r})"]
            self.assertEqual(run(command, output, "finite")["timing"], {"seconds": 12.5})


class JournalSourceEvidence(unittest.TestCase):
    def test_journal_evidence_hashes_the_literal_paths_reported_by_git(self):
        import hashlib
        import json
        import shutil

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bench = root / "bench"
            bench.mkdir()
            validator = bench / VALIDATOR.name
            shutil.copyfile(VALIDATOR, validator)
            shutil.copyfile(VALIDATOR.with_name("checkpoint_csv.py"), bench / "checkpoint_csv.py")
            subprocess.run(["git", "-C", str(root), "init", "--quiet"], check=True, capture_output=True)
            names = ("bench/echo é.cpp", "bench/multiline\nrecord.py", "bench/normal.py")
            for name in names:
                (root / name).write_bytes(name.encode("utf-8"))
            subprocess.run(["git", "-C", str(root), "add", "--", names[0]], check=True, capture_output=True)
            output = root / "evidence"
            result = subprocess.run([sys.executable, str(validator), str(FEED), "--replay-tool", sys.executable,
                                     "--output", str(output), "--expected-sha256", "0" * 64],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            report = json.loads((output / "evidence.json").read_bytes())
            self.assertIn("raw input does not match the retained expected identity", report["error"])
            for name in names:
                self.assertEqual(report["source"]["file_sha256"][name], hashlib.sha256(name.encode()).hexdigest())
