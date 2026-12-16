import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


AUDITOR = Path(__file__).with_name("audit_handoff.py")


class HandoffReadBounds(unittest.TestCase):
    def test_two_positive_quotes_require_capacity_on_both_sides(self):
        from audit_handoff import file_info, read_projection

        evidence = AUDITOR.parents[1] / "docs/validation/2026-10-22-window/canonical.json"
        data = json.loads(evidence.read_text())
        run = data["runs"][0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for key, name in (("normalised_file", "normalised.csv"), ("provenance_file", "provenance.csv"),
                              ("stderr", "stderr.txt")):
                (root / name).touch()
                run[key] = file_info(root / name)
            for orders, levels in ((1, 1), (2, 1), (2, 3)):
                with self.subTest(orders=orders, levels=levels):
                    run["summary"].update(max_orders=orders, max_levels=levels)
                    path = root / "summary.json"
                    path.write_text(json.dumps(run["summary"]))
                    run["summary_file"] = file_info(path)
                    with self.assertRaisesRegex(ValueError, "two-sided projection capacity"):
                        read_projection(root, run, data["input"])

    def test_input_growth_cannot_bypass_json_or_csv_read_limits(self):
        from unittest.mock import patch
        from audit_handoff import read_object, table

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "artefact"
            for label, body, read, expected in (
                ("JSON", b'{"value":1}', read_object, {"value": 1}),
                ("CSV", b"name\nvalue\n", lambda p, limit: table(p, ("name",), {"name"}, maximum_bytes=limit),
                 [{"name": "value"}]),
            ):
                with self.subTest(label=label):
                    path.write_bytes(body)
                    self.assertEqual(read(path, len(body)), expected)
                    path.write_bytes(body + b" " * 100)
                    with patch("audit_handoff.identity", return_value=(0, 0, len(body), 0, 0)):
                        with self.assertRaisesRegex(ValueError, f"{label} artefact exceeds the bounded audit size"):
                            read(path, len(body))


class HandoffReportArguments(unittest.TestCase):
    def run_auditor(self, report, root):
        return subprocess.run(
            [sys.executable, str(AUDITOR), "--window-evidence", str(root / "missing.json"),
             "--projection-dir", str(root / "projections"), "--simulator", str(root / "simulator"),
             "--output", str(root / "private"), "--report", str(report)],
            capture_output=True, text=True, check=False,
        )

    def test_incomplete_aggregate_write_leaves_no_public_report(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        from audit_handoff import main

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "report.json"
            args = ["--window-evidence", str(root / "missing.json"), "--projection-dir", str(root / "projections"),
                    "--simulator", str(root / "simulator"), "--output", str(root / "private"),
                    "--report", str(report)]

            def interrupted(path, _value):
                path.write_bytes(b'{"unfinished":')
                raise OSError("test interrupted the aggregate write")

            with patch("audit_handoff.write_json", side_effect=interrupted), redirect_stderr(StringIO()) as stderr:
                with self.assertRaises(SystemExit) as failure:
                    main(args)
            self.assertEqual(failure.exception.code, 2)
            self.assertIn("cannot publish handoff audit report", stderr.getvalue())
            self.assertEqual(list(root.iterdir()), [])

    def test_existing_reports_and_dangling_links_are_preserved(self):
        for kind in ("file", "symlink"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                report = root / "report.json"
                if kind == "file":
                    report.write_bytes(b"previous aggregate")
                else:
                    report.symlink_to("missing-target")
                result = self.run_auditor(report, root)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("aggregate report must be a fresh path", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse((root / "private").exists())
                if kind == "file":
                    self.assertEqual(report.read_bytes(), b"previous aggregate")
                else:
                    self.assertEqual(report.readlink(), Path("missing-target"))
                    self.assertFalse((root / "missing-target").exists())

    def test_report_parent_has_to_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "missing" / "report.json"
            result = self.run_auditor(report, root)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("aggregate report parent directory must already exist", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(report.parent.exists())
            self.assertFalse((root / "private").exists())

    def test_audit_failure_still_writes_a_report_at_a_fresh_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "report.json"
            result = self.run_auditor(report, root)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("Handoff audit failed", result.stderr)
            content = json.loads(report.read_text())
            self.assertFalse(content["passed"])
            self.assertIn("missing.json", content["errors"][0])
            self.assertFalse((root / "private").exists())
