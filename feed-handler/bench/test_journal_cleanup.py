"""Exercise the journal tool with controlled output cleanup errors."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import journal


class JournalCleanup(unittest.TestCase):
    def test_verification_rejects_a_journal_path_replaced_during_read(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "input.bin"
            source.write_bytes(b"synthetic journal input")
            directory = root / "journals"
            directory.mkdir()
            path = directory / "output.jnl"
            journal.create(source, path)
            inspect = journal.regular_file
            original = path.read_bytes()

            def replace_directory(stream, label):
                info = inspect(stream, label)
                directory.rename(root / "retained")
                directory.mkdir()
                path.write_bytes(b"another journal")
                return info

            with patch.object(journal, "regular_file", side_effect=replace_directory):
                with self.assertRaisesRegex(journal.JournalError, "journal path changed"):
                    journal.verify(path)
            self.assertEqual(path.read_bytes(), b"another journal")
            self.assertEqual((root / "retained" / path.name).read_bytes(), original)

    def test_creation_rejects_an_input_path_replaced_during_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            input_dir = root / "raw"
            input_dir.mkdir()
            source = input_dir / "input.bin"
            source.write_bytes(b"synthetic journal input")
            output = root / "output.jnl"
            verify = journal.verify

            def replace_input_after_read(path):
                report = verify(path)
                input_dir.rename(root / "retained")
                input_dir.mkdir()
                source.write_bytes(b"different input")
                return report

            with patch.object(journal, "verify", side_effect=replace_input_after_read):
                with self.assertRaisesRegex(journal.JournalError, "raw input path changed"):
                    journal.create(source, output)
            self.assertFalse(output.exists())
            self.assertEqual(source.read_bytes(), b"different input")
            self.assertEqual((root / "retained" / source.name).read_bytes(), b"synthetic journal input")

    def test_creation_reports_the_original_verification_error_when_cleanup_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source, output = directory / "input.bin", directory / "output.jnl"
            source.write_bytes(b"synthetic journal input")
            stream = StringIO()
            with patch.object(journal, "verify", side_effect=journal.JournalError("fixture verify failure")), \
                    patch.object(Path, "unlink", side_effect=OSError("fixture cleanup failure")), \
                    redirect_stdout(stream):
                status = journal.main(["create", str(source), str(output)])
            report = json.loads(stream.getvalue())
            self.assertEqual(status, 1)
            self.assertFalse(report["passed"])
            self.assertEqual(report["errors"][0], "JournalError: fixture verify failure")
            self.assertIn("fixture cleanup failure", report["errors"][1])
            self.assertTrue(output.exists())
            self.assertEqual(source.read_bytes(), b"synthetic journal input")
