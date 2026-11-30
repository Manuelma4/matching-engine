import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


VALIDATOR = Path(__file__).with_name("validate_journal.py")
FEED = VALIDATOR.parents[2] / "tests/fixtures/itch-census/valid-frame.bin"


class JournalValidationArguments(unittest.TestCase):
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
