import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import compare_reference


SCRIPT = Path(__file__).with_name("compare_reference.py")


class CompareReferencePathsTest(unittest.TestCase):
    def compare(self, validation, reference, output):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(validation), str(reference), "--output", str(output)],
            text=True,
            capture_output=True,
        )

    def test_reference_message_lengths_reconcile_with_raw_bytes(self):
        path = SCRIPT.parent.parent / "docs/reference/nasdaq-2019-12-30-itchbook.json"
        reference = json.loads(path.read_text(encoding="utf-8"))
        for extra, valid in ((0, True), (2, True), (1, False), (4, False)):
            with self.subTest(extra=extra):
                census = {**reference, "raw_bytes": reference["raw_bytes"] + extra}
                evidence = {"errors": []}
                self.assertIs(compare_reference.validate_census(census, "reference", evidence, reference=True), valid)
                expected = [] if valid else ["reference: message lengths do not reconcile with raw_bytes"]
                self.assertEqual(evidence["errors"], expected)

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


    def test_out_of_range_float_in_reference_metadata_still_produces_strict_json(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            validation, reference, output = (root / name for name in ("local.json", "reference.json", "result.json"))
            validation.write_text("{}", encoding="utf-8")
            reference.write_text('{"source": {"sample": 1e309}}', encoding="utf-8")
            result = self.compare(validation, reference, output)

            def reject_nonfinite(value):
                raise AssertionError(f"Nonfinite JSON token in comparison: {value}")

            evidence = json.loads(output.read_text(), parse_constant=reject_nonfinite)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertFalse(evidence["passed"])
            self.assertTrue(any(error.startswith("reference:") and "finite" in error for error in evidence["errors"]))


    def test_report_inputs_are_bounded_before_parsing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            validation, reference, output = (root / name for name in ("local.json", "reference.json", "result.json"))
            bound = 1024 * 1024
            validation.write_bytes(b"{}" + b" " * (bound - 2))
            reference.write_bytes(b"{}" + b" " * (bound - 1))

            result = self.compare(validation, reference, output)

            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            evidence = json.loads(output.read_text())
            self.assertIsNotNone(evidence["validation"]["sha256"])
            self.assertIsNone(evidence["reference"]["sha256"])
            self.assertTrue(any(error.startswith("reference:") and "size limit" in error
                                for error in evidence["errors"]))

    def test_write_failure_leaves_the_report_path_available_for_retry(self):
        def fail_dump(_document, stream, **_kwargs):
            stream.write("{partial")
            raise OSError("fixture output failure")

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            validation, reference, output = (root / name for name in ("local.json", "reference.json", "report.json"))
            validation.write_text("{}", encoding="utf-8")
            reference.write_text("{}", encoding="utf-8")
            unrelated = root / ".reference-comparison-preserved"
            unrelated.write_text("keep", encoding="utf-8")
            inputs = ["compare_reference.py", str(validation), str(reference), "--output", str(output)]
            with patch("sys.argv", inputs), patch.object(compare_reference.json, "dump", side_effect=fail_dump):
                with self.assertRaises(SystemExit) as caught:
                    compare_reference.main()
                self.assertEqual(caught.exception.code, 2)
            self.assertEqual(set(root.iterdir()), {validation, reference, unrelated})
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")
            retry = self.compare(validation, reference, output)
            self.assertEqual(retry.returncode, 1, retry.stdout + retry.stderr)
            self.assertFalse(json.loads(output.read_text(encoding="utf-8"))["passed"])


    def test_completed_report_cannot_replace_a_concurrently_created_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            validation, reference, output = (root / name for name in ("local.json", "reference.json", "report.json"))
            validation.write_text("{}", encoding="utf-8")
            reference.write_text("{}", encoding="utf-8")
            original_dump = json.dump

            def concurrent_writer(document, stream, **kwargs):
                original_dump(document, stream, **kwargs)
                output.write_text("external report", encoding="utf-8")

            inputs = ["compare_reference.py", str(validation), str(reference), "--output", str(output)]
            with patch("sys.argv", inputs), patch.object(compare_reference.json, "dump", side_effect=concurrent_writer):
                with self.assertRaises(SystemExit) as caught:
                    compare_reference.main()
                self.assertEqual(caught.exception.code, 2)
            self.assertEqual(output.read_text(encoding="utf-8"), "external report")
            self.assertEqual(set(root.iterdir()), {validation, reference, output})
