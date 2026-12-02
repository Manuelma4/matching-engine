import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("compare_reference.py")


class CompareReferencePathsTest(unittest.TestCase):
    def compare(self, validation, reference, output):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(validation), str(reference), "--output", str(output)],
            text=True,
            capture_output=True,
        )

    def test_unresolvable_input_still_produces_failure_report(self):
        for label in ("validation", "reference"):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                validation = root / "validation.json"
                reference = root / "reference.json"
                output = root / "comparison.json"
                missing = validation if label == "validation" else reference
                available = reference if label == "validation" else validation
                missing.symlink_to(missing.name)
                available.write_text("{}", encoding="utf-8")

                result = self.compare(validation, reference, output)

                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)
                evidence = json.loads(output.read_text(encoding="utf-8"))
                self.assertFalse(evidence["passed"])
                self.assertEqual(evidence[label], {"path": str(missing), "sha256": None})
                self.assertTrue(any(error.startswith(f"{label}:") for error in evidence["errors"]))

    def test_preserves_existing_dangling_output_link_before_reading_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            validation = root / "validation.json"
            validation.symlink_to(validation.name)
            output = root / "comparison.json"
            output.symlink_to("missing.json")

            result = self.compare(validation, root / "reference.json", output)

            self.assertEqual(result.returncode, 2)
            self.assertIn("output already exists", result.stderr)
            self.assertEqual(output.readlink(), Path("missing.json"))
            self.assertFalse((root / "missing.json").exists())
