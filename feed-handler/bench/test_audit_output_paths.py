from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parent
FRAME = TOOLS.parents[1] / "tests/fixtures/itch-census/valid-frame.bin"


class AuditOutputPaths(unittest.TestCase):
    def test_journal_and_storage_leave_dangling_output_names_untouched(self):
        for tool in ("validate_journal", "compare_storage"):
            for name in ("work", "report.json"):
                with self.subTest(tool=tool, name=name), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    reserved = root / name
                    reserved.symlink_to("missing-target")
                    arguments = [sys.executable, str(TOOLS / f"{tool}.py"), "--output",
                                 str(root / "work"), "--report", str(root / "report.json")]
                    if tool == "validate_journal":
                        arguments += [str(FRAME), "--replay-tool", sys.executable, "--expected-sha256", "0" * 64]
                    else:
                        arguments += ["--open-dir", str(root / "missing-open"), "--std-dir", str(root / "missing-std"),
                                      "--case", "synthetic", str(FRAME), "16", "--runs", "5"]
                    result = subprocess.run(arguments, text=True, capture_output=True, check=False)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertRegex(result.stderr, r"must (?:both )?be fresh")
                    self.assertEqual(set(root.iterdir()), {reserved})
                    self.assertEqual(reserved.readlink(), Path("missing-target"))


    def test_storage_report_cannot_be_the_work_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "work"
            result = subprocess.run(
                [sys.executable, str(TOOLS / "compare_storage.py"), "--output", str(output), "--report", str(output),
                 "--open-dir", str(root / "missing-open"), "--std-dir", str(root / "missing-std"),
                 "--case", "synthetic", str(FRAME), "16", "--runs", "5"],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("aggregate report path equals the private output directory", result.stderr)
            self.assertFalse(output.exists())

    def test_bad_report_destinations_fail_before_creating_the_run(self):
        from compare_storage import main

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            blocked = root / "file"
            blocked.write_text("unchanged")
            output = root / "run/private"
            for report in (blocked / "stats.json", root / "run",
                           output / "correctness-demo-fit-open_addressed.CSV",
                           output / "0001-correctness-demo-default-std_unordered.json",
                           output / "0001-correctness-demo-default-std_unordered.stderr" / "report"):
                with self.subTest(report=report):
                    with self.assertRaises(SystemExit) as exc:
                        main(["--open-dir", directory, "--std-dir", directory, "--case", "demo", "raw", "12",
                              "--output", str(output), "--report", str(report)])
                    self.assertEqual(exc.exception.code, 2)
                    self.assertFalse(output.parent.exists())
                    self.assertEqual(blocked.read_text(), "unchanged")

    def test_storage_case_names_cannot_alias_checkpoint_files(self):
        from compare_storage import main

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "work"
            with self.assertRaises(SystemExit) as exc:
                main(["--open-dir", directory, "--std-dir", directory, "--output", str(output),
                      "--case", "DayA", "first.bin", "16", "--case", "daya", "second.bin", "16"])
            self.assertEqual(exc.exception.code, 2)
            self.assertFalse(output.exists())

    def run_without_build(self, root):
        from compare_storage import main

        return main(["--open-dir", str(root / "absent"), "--std-dir", str(root),
                     "--output", str(root / "work"), "--report", str(root / "report.json"),
                     "--case", "day", "raw", "16"])

    def test_storage_keeps_a_complete_diagnostic_for_a_failed_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(self.run_without_build(root), 1)
            evidence = json.loads((root / "report.json").read_text())
            self.assertIs(evidence["passed"], False)
            self.assertTrue(evidence["errors"])

    def test_storage_report_write_failure_leaves_no_partial_file(self):
        def fail_after_prefix(data, stream, **kwargs):
            stream.write("{")
            raise OSError("test write error")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("compare_storage.json.dump", side_effect=fail_after_prefix), self.assertRaises(SystemExit) as exc:
                self.run_without_build(root)
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(set(root.iterdir()), {root / "work"})

    def test_storage_report_does_not_replace_a_concurrent_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "report.json"
            dump = json.dump

            def concurrent_write(data, stream, **kwargs):
                with report.open("x") as other:
                    other.write("other run")
                dump(data, stream, **kwargs)

            with patch("compare_storage.json.dump", side_effect=concurrent_write), self.assertRaises(SystemExit) as exc:
                self.run_without_build(root)
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(report.read_text(), "other run")
            self.assertEqual(set(root.iterdir()), {root / "work", report})
