from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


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
