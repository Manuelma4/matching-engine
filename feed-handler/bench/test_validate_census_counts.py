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
        cases = {"complete": CENSUS, "duplicate": CENSUS.splitlines(keepends=True)[0] + CENSUS,
                 "wrong frame bytes": CENSUS.replace("system event    1    14", "system event    1    13")}
        for label, census in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'sample.gz'
                source.write_bytes(gzip.compress(b'x' * 16))
                output = root / 'evidence'
                for name, report in (('itch_census', census), ('itch_replay', REPLAY.format(anomalies=COUNTS))):
                    tool = root / name
                    tool.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding='utf-8')
                    tool.chmod(0o755)
                command = [sys.executable, str(SCRIPT), str(source), '--bin-dir', str(root), '--output', str(output)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                evidence = json.loads((output / 'validation.json').read_text(encoding='utf-8'))
                valid = label == "complete"
                self.assertEqual(result.returncode, int(not valid), result.stdout + result.stderr)
                self.assertIs(evidence['passed'], valid)
                if label == "duplicate":
                    self.assertIn('duplicate census message type', evidence['report_error'])
                elif not valid:
                    self.assertFalse(evidence["checks"]["census_frame_lengths"])
