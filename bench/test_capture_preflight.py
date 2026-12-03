from pathlib import Path
import csv
import tempfile
import unittest

from summarize import append_captures
from test_summarize import fixture


class CapturePreflightTest(unittest.TestCase):
    def test_bad_second_capture_preserves_header_and_allows_clean_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "raw.csv"
            first, second = root / "first.csv", root / "second.csv"
            rows = fixture()
            fields = list(rows[0])
            header = ",".join(fields) + "\n"
            raw.write_text(header, encoding="utf-8")
            index = root / "captures.tsv"
            index.write_text("first.csv\tv1\nsecond.csv\tmap\n", encoding="utf-8")

            def capture(path, book):
                with path.open("w", newline="", encoding="utf-8") as stream:
                    writer = csv.DictWriter(stream, fieldnames=fields)
                    writer.writerows(row for row in rows if row["book"] == book)

            capture(first, "v1")
            second.write_text("broken\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid capture second.csv"):
                append_captures(raw, index)
            self.assertEqual(raw.read_bytes(), header.encode())
            self.assertEqual(second.read_bytes(), b"broken\n")

            capture(second, "map")
            append_captures(raw, index)

            self.assertEqual(raw.read_bytes(), header.encode() + first.read_bytes() + second.read_bytes())
