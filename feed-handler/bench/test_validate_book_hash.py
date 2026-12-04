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
