import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_validate_anomalies import CENSUS, COUNTS, REPLAY
import validate


class ToolStability(unittest.TestCase):
    def test_requires_the_executables_used_for_capture_to_stay_identified(self):
        for replace_tool in (False, True):
            with self.subTest(replace_tool=replace_tool), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'sample.gz'
                source.write_bytes(gzip.compress(b'x' * 16))
                output = root / 'evidence'
                reports = {'itch_census': CENSUS, 'itch_replay': REPLAY.format(anomalies=COUNTS)}
                for name in reports:
                    (root / name).write_bytes(b'original tool')

                def run(tool, archive, report):
                    if replace_tool and tool.name == 'itch_census':
                        replacement = tool.with_suffix('.next')
                        replacement.write_bytes(b'changed tool')
                        replacement.replace(tool)
                    report.write_text(reports[tool.name], encoding='utf-8')
                    return {'exit_code': 0, 'error': None, 'raw_bytes': 16, 'raw_sha256': 'shared', 'log': report.name}

                args = [str(validate.__file__), str(source), '--bin-dir', str(root), '--output', str(output)]
                with patch.object(sys, 'argv', args), patch.object(validate, 'run_stream', side_effect=run):
                    status = validate.main()
                document = json.loads((output / 'validation.json').read_text(encoding='utf-8'))
                self.assertEqual(status, int(replace_tool))
                self.assertIs(document['checks']['tools_unchanged'], not replace_tool)
