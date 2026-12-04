import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_validate_anomalies import CENSUS, COUNTS, REPLAY
import validate


class ArchiveStability(unittest.TestCase):
    def test_requires_the_same_archive_through_both_reads(self):
        for replace_source in (False, True):
            with self.subTest(replace_source=replace_source), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'sample.gz'
                source.write_bytes(gzip.compress(b'x' * 16))
                evidence_dir = root / 'evidence'
                reports = {'itch_census': CENSUS, 'itch_replay': REPLAY.format(anomalies=COUNTS)}
                for name in reports:
                    (root / name).touch()

                def run(tool, archive, output):
                    if replace_source and tool.name == 'itch_census':
                        updated = archive.with_suffix('.next')
                        updated.write_bytes(gzip.compress(b'y' * 16))
                        updated.replace(archive)
                    output.write_text(reports[tool.name], encoding='utf-8')
                    return {'exit_code': 0, 'error': None, 'raw_bytes': 16, 'raw_sha256': 'shared', 'log': output.name}

                args = [str(validate.__file__), str(source), '--bin-dir', str(root), '--output', str(evidence_dir)]
                with patch.object(sys, 'argv', args), patch.object(validate, 'run_stream', side_effect=run):
                    status = validate.main()
                document = json.loads((evidence_dir / 'validation.json').read_text(encoding='utf-8'))
                self.assertEqual(status, int(replace_source))
                self.assertIs(document['checks']['archive_unchanged'], not replace_source)
