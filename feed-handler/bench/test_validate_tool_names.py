import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_validate_anomalies import CENSUS, COUNTS, REPLAY, SCRIPT


class ValidationToolNames(unittest.TestCase):
    def test_symlinked_tools_keep_distinct_logical_names_and_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'sample.gz'
            source.write_bytes(gzip.compress(b'x' * 16))
            output = root / 'evidence'
            for name, report in (('itch_census', CENSUS), ('itch_replay', REPLAY.format(anomalies=COUNTS))):
                target = root / name.removeprefix('itch_') / 'checker'
                target.parent.mkdir()
                target.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding='utf-8')
                target.chmod(0o755)
                (root / name).symlink_to(target)

            command = [sys.executable, str(SCRIPT), str(source), '--bin-dir', str(root), '--output', str(output)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            evidence = json.loads((output / 'validation.json').read_text(encoding='utf-8'))
            self.assertTrue(evidence['passed'])
            self.assertEqual(set(evidence['tools']), {'itch_census', 'itch_replay'})
            self.assertEqual(evidence['runs']['itch_census']['log'], 'itch_census.txt')
            self.assertEqual(evidence['runs']['itch_replay']['log'], 'itch_replay.txt')
            self.assertEqual((output / 'itch_census.txt').read_text(encoding='utf-8'), CENSUS)
            self.assertEqual((output / 'itch_replay.txt').read_text(encoding='utf-8'), REPLAY.format(anomalies=COUNTS))

    def test_refuses_aliases_of_one_executable_before_creating_evidence(self):
        for alias in ("symlink", "hardlink"):
            with self.subTest(alias=alias), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "sample.gz"
                source.write_bytes(gzip.compress(b"x" * 16))
                output = root / "evidence"
                census = root / "itch_census"
                replay = root / "itch_replay"
                census.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
                census.chmod(0o755)
                if alias == "symlink":
                    replay.symlink_to(census)
                else:
                    replay.hardlink_to(census)
                command = [sys.executable, str(SCRIPT), str(source), "--bin-dir", str(root), "--output", str(output)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("two distinct executables", result.stderr)
                self.assertFalse(output.exists())
