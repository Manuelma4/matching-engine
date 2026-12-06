from pathlib import Path
import sys
import tempfile
import unittest

from validate_journal import run


class JournalDiagnostics(unittest.TestCase):
    def test_failed_stage_reports_its_name_and_preserves_private_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            command = [sys.executable, '-c', "import sys; sys.stderr.write('fixture failure'); sys.exit(1)"]
            with self.assertRaisesRegex(ValueError, 'journal-1 failed; inspect its private logs'):
                run(command, output, 'journal-1')
            self.assertEqual((output / 'journal-1.json').read_bytes(), b'')
            self.assertEqual((output / 'journal-1.stderr').read_text(encoding='utf-8'), 'fixture failure')

    def test_successful_stage_still_requires_a_valid_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            okay = [sys.executable, '-c', 'print(\'{"passed": true}\')']
            self.assertEqual(run(okay, output, 'raw'), {'passed': True})
            invalid = [sys.executable, '-c', "print('broken')"]
            with self.assertRaisesRegex(ValueError, 'journal-2 produced an invalid JSON summary'):
                run(invalid, output, 'journal-2')

    def test_timed_out_stage_preserves_partial_private_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            command = [sys.executable, "-c", "import time; print('started', flush=True); time.sleep(20)"]
            with self.assertRaisesRegex(ValueError, "raw exceeded its 1.0-second time limit"):
                run(command, output, "raw", timeout=1.0)
            self.assertEqual((output / "raw.json").read_text(), "started\n")
            self.assertTrue((output / "raw.stderr").is_file())
