import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


VALIDATOR = Path(__file__).with_name("validate_journal.py")
FEED = VALIDATOR.parents[2] / "tests/fixtures/itch-census/valid-frame.bin"


class JournalValidationArguments(unittest.TestCase):
    def test_out_of_range_checkpoint_spacing_leaves_no_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "reports"
            result = subprocess.run(
                [sys.executable, str(VALIDATOR), str(FEED), "--replay-tool", sys.executable,
                 "--output", str(output), "--checkpoint-every", str(1 << 64)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("uint64 checkpoint spacing", result.stderr)
            self.assertFalse(output.exists())
