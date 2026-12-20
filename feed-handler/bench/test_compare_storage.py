"""Synthetic checkpoint coverage for the storage and level-search comparisons."""

from pathlib import Path
import tempfile
import unittest

from compare_storage import checkpoints


class StorageCheckpoints(unittest.TestCase):
    def test_isolated_closing_event_has_a_fixed_wire_size(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        summary = {"messages": 3, "checkpoints": 3, "end_records": 0, "end_of_messages": True,
                   "adds": 1, "peak_orders": 1, "final_orders": 0,
                   "book_hash": fingerprint, "state_hash": fingerprint}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            for offset in (73, 74):
                path.write_text("sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash\n"
                                f"1,38,0,1,{fingerprint},{fingerprint}\n"
                                f"2,59,0,0,{fingerprint},{fingerprint}\n"
                                f"3,{offset},0,0,{fingerprint},{fingerprint}\n")
                for check in (checkpoints, checkpoint_summary):
                    with self.subTest(check=check.__name__, offset=offset):
                        if offset == 73:
                            self.assertEqual(check(path, dict(summary, input_bytes=offset), 1)["rows"], 3)
                        else:
                            with self.assertRaisesRegex(ValueError, "offset span"):
                                check(path, dict(summary, input_bytes=offset), 1)

    def test_closing_system_event_cannot_remove_the_last_live_order(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        summary = {"messages": 3, "checkpoints": 2, "input_bytes": 100, "end_records": 0,
                   "end_of_messages": True, "adds": 1, "peak_orders": 1, "final_orders": 0,
                   "book_hash": fingerprint, "state_hash": fingerprint}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            path.write_text("sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash\n"
                            f"2,86,0,1,{fingerprint},{fingerprint}\n3,100,0,0,{fingerprint},{fingerprint}\n")
            for check in (checkpoints, checkpoint_summary):
                with self.subTest(check=check.__name__), self.assertRaisesRegex(ValueError, "live order"):
                    check(path, summary, 2)

            # A delete before the closing event leaves enough room to empty the book.
            path.write_text(path.read_text().replace("3,100,", "4,121,"))
            for check in (checkpoints, checkpoint_summary):
                self.assertEqual(check(path, dict(summary, messages=4, input_bytes=121), 2)["rows"], 2)

    def test_checkpoint_rows_use_the_unquoted_single_line_wire_format(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        summary = {"messages": 2, "checkpoints": 2, "input_bytes": 80, "end_records": 0, "adds": 1,
                   "peak_orders": 1, "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
        header = "sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash\n"
        first = f"1,40,0,1,{fingerprint},{fingerprint}\n"
        last = f"2,80,0,0,{fingerprint},{fingerprint}\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            for check in (checkpoints, checkpoint_summary):
                path.write_bytes((header + first + last).replace("\n", "\r\n").encode())
                self.assertEqual(check(path, summary, 1)["rows"], 2)
                path.write_bytes((header + first + last.rstrip("\n")).encode())
                with self.subTest(check=check.__name__, truncated=True):
                    with self.assertRaises(ValueError):
                        check(path, summary, 1)
                for bad in [first.replace("40", '"40"'), first + "\n", first + "\r" + last,
                            "1," + "9" * 140000 + "\n"]:
                    path.write_text(header + bad + last)
                    with self.subTest(check=check.__name__, length=len(bad)):
                        with self.assertRaises(ValueError):
                            check(path, summary, 1)

    def test_repeated_growth_needs_enough_add_messages_across_all_intervals(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        summary = {"messages": 4, "checkpoints": 4, "input_bytes": 160, "end_records": 0,
                   "peak_orders": 1, "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            rows = [f"{i},{i * 40},0,{i % 2},{fingerprint},{fingerprint}" for i in range(1, 5)]
            path.write_text("sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash\n"
                            + "\n".join(rows) + "\n")
            for check in (checkpoints, checkpoint_summary):
                with self.subTest(check=check.__name__):
                    self.assertEqual(check(path, dict(summary, adds=2), 1)["rows"], 4)
                    with self.assertRaisesRegex(ValueError, "add messages"):
                        check(path, dict(summary, adds=1), 1)

    def test_hidden_peak_cannot_reuse_adds_needed_for_sampled_growth(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        summary = {"messages": 10, "checkpoints": 4, "input_bytes": 400, "end_records": 0,
                   "peak_orders": 2, "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            samples = ((3, 1), (6, 0), (9, 1), (10, 0))
            rows = [f"{i},{i * 40},0,{live},{fingerprint},{fingerprint}" for i, live in samples]
            path.write_text("sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash\n"
                            + "\n".join(rows) + "\n")
            for check in (checkpoints, checkpoint_summary):
                with self.subTest(check=check.__name__):
                    self.assertEqual(check(path, dict(summary, adds=3), 3)["rows"], 4)
                    with self.assertRaisesRegex(ValueError, "peak"):
                        check(path, dict(summary, adds=2), 3)

    def test_peak_must_be_reachable_between_samples(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        summary = {"messages": 6, "checkpoints": 3, "input_bytes": 240, "end_records": 0,
                   "adds": 3, "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            rows = [f"{i},{i * 40},0,{live},{fingerprint},{fingerprint}" for i, live in ((2, 1), (4, 1), (6, 0))]
            path.write_text("sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash\n"
                            + "\n".join(rows) + "\n")
            for check in (checkpoints, checkpoint_summary):
                with self.subTest(check=check.__name__):
                    # From one order back to one in two messages, the hidden peak can be two.
                    self.assertEqual(check(path, dict(summary, adds=2, peak_orders=2), 2)["rows"], 3)
                    with self.assertRaisesRegex(ValueError, "peak"):
                        check(path, dict(summary, peak_orders=3), 2)

    def test_sampled_counts_bound_the_number_of_adds_even_when_the_day_total_fits(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        summary = {"messages": 6, "checkpoints": 3, "input_bytes": 240, "end_records": 0,
                   "peak_orders": 1, "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            rows = [f"{i},{i * 40},0,{live},{fingerprint},{fingerprint}" for i, live in ((2, 1), (4, 1), (6, 0))]
            path.write_text("sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash\n"
                            + "\n".join(rows) + "\n")
            for check in (checkpoints, checkpoint_summary):
                with self.subTest(check=check.__name__):
                    # Only the middle interval has room for a removal and another add.
                    self.assertEqual(check(path, dict(summary, adds=2), 2)["rows"], 3)
                    with self.assertRaisesRegex(ValueError, "add messages"):
                        check(path, dict(summary, adds=3), 2)

    def test_live_orders_can_change_by_at_most_one_per_message(self):
        from validate_journal import checkpoint_summary

        fingerprint = "1234567890abcdef"
        header = "sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash"
        summary = {"messages": 5, "adds": 2, "checkpoints": 3, "input_bytes": 200, "end_records": 0,
                   "final_orders": 0, "book_hash": fingerprint, "state_hash": fingerprint}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            for live in ((2, 1, 0), (3, 1, 0), (1, 2, 0)):
                summary["peak_orders"] = max(live)
                rows = [f"{seq},{seq * 40},0,{count},{fingerprint},{fingerprint}"
                        for seq, count in zip((2, 4, 5), live)]
                path.write_text("\n".join([header, *rows]) + "\n")
                for check in (checkpoints, checkpoint_summary):
                    with self.subTest(live=live, check=check.__name__):
                        if live == (2, 1, 0):
                            self.assertEqual(check(path, summary, 2)["rows"], 3)
                        else:
                            with self.assertRaisesRegex(ValueError, "live order"):
                                check(path, summary, 2)

    def test_each_span_must_fit_the_frames_before_the_end_marker(self):
        fingerprint = "1234567890abcdef"
        header = "sequence,source_offset,timestamp_ns,live_orders,book_hash,state_hash"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.csv"
            for first, last, marker, valid in (
                (28, 42, 1, True), (27, 42, 1, False), (29, 42, 1, False),
                (28, 65565, 0, True), (28, 65566, 0, False),
            ):
                with self.subTest(first=first, last=last, marker=marker):
                    summary = {"messages": 3, "checkpoints": 2, "input_bytes": last + 2 * marker,
                               "end_records": marker, "peak_orders": 1, "adds": 1, "final_orders": 0,
                               "book_hash": fingerprint, "state_hash": fingerprint}
                    path.write_text(f"{header}\n2,{first},1,1,{fingerprint},{fingerprint}\n"
                                    f"3,{last},2,0,{fingerprint},{fingerprint}\n")
                    if valid:
                        self.assertEqual(checkpoints(path, summary, 2)["last_source_offset"], last)
                    else:
                        with self.assertRaisesRegex(ValueError, "offset span"):
                            checkpoints(path, summary, 2)
