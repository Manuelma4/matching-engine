import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("validate.py")
CENSUS = """S    system event    1    14
messages    1
file bytes  16
identity    end record = 16 == file size
trailing    0 bytes outside complete frames
"""
REPLAY = """messages        1
peak orders     0
live at end     0 orders
end of messages seen
anomalies       {anomalies}
trailing        0 bytes outside complete frames
after end       0 records after session end
book hash       0123456789abcdef
"""
COUNTS = (
    "0 unknown ref, 0 duplicate ref, 0 share underflow, 0 capacity, "
    "0 unknown type, 0 wrong length, 0 invalid side, 0 locate mismatch"
)


class AnomalyEvidence(unittest.TestCase):
    def test_malformed_replay_counters_cannot_certify_empty_book(self):
        for label, valid, malformed in (
            ("messages", "messages        1", "messages        1.9 in 0.001 s"),
            ("peak orders", "peak orders     0", "peak orders     0.5"),
            ("live at end", "live at end     0 orders", "live at end     0.5 orders"),
            ("trailing", "trailing        0 bytes", "trailing        0.5 bytes"),
            ("timed messages", "messages        1", "messages        1 in 0.001 s (0.0 M msg/s, 1000000.0 ns/msg)"),
        ):
            with self.subTest(field=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = root / "synthetic.gz"
                archive.write_bytes(gzip.compress(b"x" * 16))
                output = root / "evidence"
                replay = REPLAY.format(anomalies=COUNTS).replace(valid, malformed)
                for tool, report in (("itch_census", CENSUS), ("itch_replay", replay)):
                    path = root / tool
                    path.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding="utf-8")
                    path.chmod(0o755)
                command = [sys.executable, str(SCRIPT), str(archive), "--bin-dir", str(root), "--output", str(output)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                evidence = json.loads((output / "validation.json").read_text(encoding="utf-8"))
                if label == "timed messages":
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(evidence["passed"])
                else:
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertFalse(evidence["checks"]["reports_parseable"])
                    self.assertIn(label, evidence["report_error"])

    def test_report_must_confirm_no_records_after_session_end(self):
        for label, line, expected in (
            ("clean", "after end       0 records after session end\n", 0),
            ("nonzero", "after end       1 records after session end\n", 1),
            ("missing", "", 1),
            ("malformed", "after end       0.5 records after session end\n", 1),
        ):
            with self.subTest(field=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = root / "synthetic.gz"
                archive.write_bytes(gzip.compress(b"x" * 16))
                output = root / "evidence"
                replay = REPLAY.format(anomalies=COUNTS).replace("after end       0 records after session end\n", line)
                for tool, report in (("itch_census", CENSUS), ("itch_replay", replay)):
                    path = root / tool
                    path.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding="utf-8")
                    path.chmod(0o755)
                command = [sys.executable, str(SCRIPT), str(archive), "--bin-dir", str(root), "--output", str(output)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                evidence = json.loads((output / "validation.json").read_text(encoding="utf-8"))
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                if label in ("clean", "nonzero"):
                    self.assertEqual(evidence["checks"]["no_records_after_end"], expected == 0)
                else:
                    self.assertFalse(evidence["checks"]["reports_parseable"])
                    self.assertIn("after end", evidence["report_error"])

    def test_requires_named_counts_for_every_replay_anomaly(self):
        for label, counters, expected in (
            ("complete", COUNTS, 0),
            ("six fields", COUNTS.rsplit(", ", 2)[0], 1),
            ("wrong labels", COUNTS.replace("invalid side", "unexpected field"), 1),
            ("invalid side", COUNTS.replace("0 invalid side", "1 invalid side"), 1),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = root / "synthetic.gz"
                archive.write_bytes(gzip.compress(b"x" * 16))
                output = root / "evidence"
                for tool, report in (("itch_census", CENSUS), ("itch_replay", REPLAY.format(anomalies=counters))):
                    path = root / tool
                    path.write_text(f"#!/bin/sh\ncat >/dev/null\ncat <<'REPORT'\n{report}REPORT\n", encoding="utf-8")
                    path.chmod(0o755)
                command = [sys.executable, str(SCRIPT), str(archive), "--bin-dir", str(root), "--output", str(output)]

                result = subprocess.run(command, capture_output=True, text=True, timeout=10)

                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                evidence = json.loads((output / "validation.json").read_text(encoding="utf-8"))
                self.assertEqual(evidence["passed"], expected == 0)
                self.assertEqual(evidence["checks"]["no_replay_anomalies"], expected == 0)
