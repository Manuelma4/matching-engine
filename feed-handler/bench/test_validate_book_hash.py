import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_validate_anomalies import CENSUS, COUNTS, REPLAY, SCRIPT


class BookHashEvidence(unittest.TestCase):
    def test_requires_the_complete_sixteen_digit_book_hash(self):
        for value in ('0123456789abcdef', '0123456789abcdefjunk', '01234567'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'sample.gz'
                source.write_bytes(gzip.compress(b'x' * 16))
                output = root / 'evidence'
                replay = REPLAY.format(anomalies=COUNTS).replace('0123456789abcdef', value)
                for name, report in (('itch_census', CENSUS), ('itch_replay', replay)):
                    tool = root / name
                    tool.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding='utf-8')
                    tool.chmod(0o755)
                command = [sys.executable, str(SCRIPT), str(source), '--bin-dir', str(root), '--output', str(output)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                evidence = json.loads((output / 'validation.json').read_text(encoding='utf-8'))
                expected = value == '0123456789abcdef'
                self.assertEqual(result.returncode, int(not expected), result.stdout + result.stderr)
                self.assertIs(evidence['passed'], expected)
                if expected:
                    self.assertEqual(evidence['summary']['final_book_hash'], value)
                else:
                    self.assertFalse(evidence['checks']['reports_parseable'])


    def test_summary_fields_cannot_disagree_or_repeat(self):
        for report_name, extra in (("census", "messages 2"), ("replay", "live at end 7 orders"),
                                   ("replay", "book hash 0123456789abcdef")):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "sample.gz"
                source.write_bytes(gzip.compress(b"x" * 16))
                output = root / "evidence"
                reports = {"census": CENSUS, "replay": REPLAY.format(anomalies=COUNTS)}
                reports[report_name] += extra + "\n"
                for tool_name, report in reports.items():
                    tool = root / f"itch_{tool_name}"
                    tool.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding="utf-8")
                    tool.chmod(0o755)
                command = [sys.executable, str(SCRIPT), str(source), "--bin-dir", str(root), "--output", str(output)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                evidence = json.loads((output / "validation.json").read_text(encoding="utf-8"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse(evidence["checks"]["reports_parseable"])
                self.assertIn("duplicate report field", evidence["report_error"])


class ValidationReportPublication(unittest.TestCase):
    def run_with_report_write(self, hook, expected):
        from unittest.mock import patch

        import validate

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "synthetic.gz"
            archive.write_bytes(gzip.compress(b"x" * 16))
            output = root / "evidence"
            for name, report in (("itch_census", CENSUS), ("itch_replay", REPLAY.format(anomalies=COUNTS))):
                tool = root / name
                tool.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding="utf-8")
                tool.chmod(0o755)
            destination = output / "validation.json"
            write_text = Path.write_text

            def intercept(path, text, *args, **kwargs):
                if path.name == destination.name:
                    return hook(write_text, destination, path, text, *args, **kwargs)
                return write_text(path, text, *args, **kwargs)

            args = [str(SCRIPT), str(archive), "--bin-dir", str(root), "--output", str(output)]
            with patch("sys.argv", args), patch.object(Path, "write_text", intercept):
                try:
                    code = validate.main()
                except SystemExit as error:
                    code = error.code
                except OSError:
                    code = 2
            self.assertEqual(code, 2)
            self.assertEqual(destination.read_text() if destination.exists() else None, expected)
            files = {"itch_census.txt", "itch_replay.txt"}
            if expected is not None:
                files.add(destination.name)
            self.assertEqual({path.name for path in output.iterdir()}, files)

    def test_partial_report_is_never_published(self):
        def short_write(write, destination, path, text, *args, **kwargs):
            write(path, text[:9], *args, **kwargs)
            raise OSError("fixture: report write interrupted")

        self.run_with_report_write(short_write, None)

    def test_completed_report_cannot_replace_a_competing_file(self):
        def competing_writer(write, destination, path, text, *args, **kwargs):
            write(destination, "other validation report")
            return write(path, text, *args, **kwargs)

        self.run_with_report_write(competing_writer, "other validation report")
