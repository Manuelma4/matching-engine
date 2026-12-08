"""Check that ITCH validation records original source paths from Git."""

import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import validate
from test_validate_anomalies import CENSUS, COUNTS, REPLAY


class ValidationSourcePaths(unittest.TestCase):
    def test_records_quoted_source_paths_with_their_exact_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(['git', 'init', '-q', directory], check=True)
            for name in ('bench', 'src', 'build'):
                (repo / name).mkdir()
            files = {'src/café.cpp': b'// input A\n', 'src/tabs\tand spaces.hpp': b'// input B\n'}
            for name, body in files.items():
                (repo / name).write_bytes(body)
            subprocess.run(['git', '-C', directory, 'add', '--', 'src'], check=True)
            archive = repo / 'synthetic.gz'
            archive.write_bytes(gzip.compress(b'x' * 16))
            reports = {'itch_census': CENSUS, 'itch_replay': REPLAY.format(anomalies=COUNTS)}
            for tool, report in reports.items():
                path = repo / 'build' / tool
                path.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding='utf-8')
                path.chmod(0o755)
            output = repo / 'evidence'
            arguments = ['validate.py', str(archive), '--bin-dir', str(repo / 'build'), '--output', str(output)]
            with patch.object(validate, '__file__', str(repo / 'bench' / 'validate.py')), \
                    patch('sys.argv', arguments):
                status = validate.main()
            evidence = json.loads((output / 'validation.json').read_text(encoding='utf-8'))
            self.assertEqual(status, 0, (evidence['checks'], evidence.get('report_error')))
            self.assertEqual(evidence['source']['file_sha256'], {
                name: hashlib.sha256(body).hexdigest() for name, body in files.items()
            })
