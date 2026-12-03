import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("validate.py")


class ToolLaunchEvidence(unittest.TestCase):
    def test_validation_retains_evidence_for_tool_launch_failure(self):
        for unavailable in ("itch_census", "itch_replay"):
            with self.subTest(unavailable=unavailable), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = root / "synthetic.gz"
                archive.write_bytes(gzip.compress(b"synthetic fixture\n"))
                output = root / "evidence"
                for tool in ("itch_census", "itch_replay"):
                    path = root / tool
                    path.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="ascii")
                    path.chmod(0o644 if tool == unavailable else 0o755)
                command = [sys.executable, str(SCRIPT), str(archive), "--bin-dir", str(root), "--output", str(output)]

                result = subprocess.run(command, capture_output=True, text=True, timeout=10)

                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)
                evidence = json.loads((output / "validation.json").read_text(encoding="utf-8"))
                self.assertFalse(evidence["passed"])
                self.assertFalse(evidence["checks"]["tools_succeeded"])
                failure = evidence["runs"][unavailable]
                self.assertIsNone(failure["exit_code"])
                self.assertIn("PermissionError", failure["error"])
                self.assertEqual(evidence["runs"].keys(), {"itch_census", "itch_replay"})
