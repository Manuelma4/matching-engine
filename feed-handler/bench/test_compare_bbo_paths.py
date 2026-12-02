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
