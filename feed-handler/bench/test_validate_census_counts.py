import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_validate_anomalies import CENSUS, COUNTS, REPLAY, SCRIPT


class CensusCounts(unittest.TestCase):
    def test_requires_one_count_per_reported_message_type(self):
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'sample.gz'
                source.write_bytes(gzip.compress(b'x' * 16))
                output = root / 'evidence'
                census = CENSUS.splitlines(keepends=True)[0] + CENSUS if duplicate else CENSUS
                for name, report in (('itch_census', census), ('itch_replay', REPLAY.format(anomalies=COUNTS))):
                    tool = root / name
                    tool.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding='utf-8')
                    tool.chmod(0o755)
                command = [sys.executable, str(SCRIPT), str(source), '--bin-dir', str(root), '--output', str(output)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                evidence = json.loads((output / 'validation.json').read_text(encoding='utf-8'))
                self.assertEqual(result.returncode, int(duplicate), result.stdout + result.stderr)
                self.assertIs(evidence['passed'], not duplicate)
                if duplicate:
                    self.assertIn('duplicate census message type', evidence['report_error'])
