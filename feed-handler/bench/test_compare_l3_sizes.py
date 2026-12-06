import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from compare_l3 import MAX_CSV_BYTES, MAX_JSON_BYTES, read_export


class ExportSizePreflight(unittest.TestCase):
    def test_refuses_oversized_input_before_hashing_either_file(self):
        for size, name in ((MAX_CSV_BYTES + 1, "orders"), (MAX_JSON_BYTES + 1, "summary")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                paths = {name: Path(directory) / name for name in ("orders", "summary")}
                for path in paths.values():
                    path.touch()
                with paths[name].open("wb") as stream:
                    stream.truncate(size)
                with patch("compare_l3.file_info", side_effect=AssertionError("unexpected hashing")):
                    with self.assertRaisesRegex(ValueError, "exceeds the bounded"):
                        read_export(paths["orders"], paths["summary"])

    def test_unchanged_inputs_reach_both_parsers_and_keep_file_identities(self):
        import hashlib

        with tempfile.TemporaryDirectory() as directory:
            orders, summary = (Path(directory) / name for name in ("orders", "summary"))
            orders.write_bytes(b"fixture orders")
            summary.write_bytes(b"fixture summary")
            with patch("compare_l3.read_summary", return_value={"schema_version": 1}) as metadata, \
                    patch("compare_l3.read_orders", return_value=([], {})) as rows:
                output = read_export(orders, summary)
            metadata.assert_called_once_with(summary.resolve())
            rows.assert_called_once_with(orders.resolve(), output["summary"])
            self.assertEqual(output["files"]["orders"]["sha256"], hashlib.sha256(orders.read_bytes()).hexdigest())
            self.assertEqual(output["files"]["summary"]["sha256"], hashlib.sha256(summary.read_bytes()).hexdigest())
