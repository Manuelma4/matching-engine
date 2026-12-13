#!/usr/bin/env python3
"""Record a full-day census and replay, with SHA-256 identity and gzip CRC checks.

Only aggregate evidence is written; the market data stays in the local input file.
This is an integrity run through Python/gzip/pipes, not a throughput benchmark.
"""

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import zlib

from identified_events import LENGTHS


REPLAY_ANOMALIES = re.compile(
    r"([0-9]+) unknown ref, ([0-9]+) duplicate ref, ([0-9]+) share underflow, "
    r"([0-9]+) capacity, ([0-9]+) unknown type, ([0-9]+) wrong length, "
    r"([0-9]+) invalid side, ([0-9]+) locate mismatch"
)


MAX_TOOL_REPORT_BYTES = 1 << 20

def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def unchanged(path, original):
    try:
        return file_identity(path.stat()) == file_identity(original)
    except OSError:
        return False


def git_output(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def run_stream(tool, source, output):
    """Reopen gzip for each tool; validate CRC and hash the exact decompressed bytes."""
    command = [str(tool), "-"]
    digest = hashlib.sha256()
    size = 0
    error = code = None
    with output.open("w") as log:
        try:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=log)
        except OSError as exc:
            error = f"{type(exc).__name__}: {exc}"
            print(error, file=log)
        else:
            try:
                with gzip.open(source, "rb") as stream:
                    for block in iter(lambda: stream.read(1 << 20), b""):
                        digest.update(block)
                        size += len(block)
                        process.stdin.write(block)
            except (OSError, EOFError, zlib.error) as exc:
                error = f"{type(exc).__name__}: {exc}"
            finally:
                try:
                    process.stdin.close()
                except BrokenPipeError as exc:
                    error = error or str(exc)
                code = process.wait()
    return {"command": [tool.name, "-"], "exit_code": code, "error": error,
            "raw_bytes": size, "raw_sha256": digest.hexdigest(), "log": output.name}


def read_tool_report(path):
    with path.open("rb") as stream:
        body = stream.read(MAX_TOOL_REPORT_BYTES + 1)
    if len(body) > MAX_TOOL_REPORT_BYTES:
        raise ValueError(f"{path.name} exceeds the {MAX_TOOL_REPORT_BYTES}-byte report limit")
    return body.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def field(pattern, text, convert=int):
    matches = re.finditer(pattern, text, flags=re.MULTILINE)
    match = next(matches, None)
    if match is None:
        raise ValueError(f"missing report field: {pattern}")
    if next(matches, None) is not None:
        raise ValueError(f"duplicate report field: {pattern}")
    return convert(match.group(1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="official full-day BinaryFILE .gz")
    parser.add_argument("--bin-dir", type=Path, default=Path("build"))
    parser.add_argument("--output", type=Path, required=True, help="new evidence directory")
    parser.add_argument("--source-url", default=None, help="provenance URL, recorded without fetching")
    args = parser.parse_args()
    source = args.archive.resolve()
    tools = {name: (args.bin_dir / name).resolve() for name in ("itch_census", "itch_replay")}
    if not source.is_file() or not all(tool.is_file() for tool in tools.values()):
        parser.error("archive and both built tools must exist")
    if tools["itch_census"].samefile(tools["itch_replay"]):
        parser.error("evidence requires two distinct executables")
    if args.output.exists():
        parser.error("output directory already exists; use a new directory to preserve evidence")
    root = Path(__file__).resolve().parent.parent
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
    )
    if listing.returncode != 0:
        parser.error("cannot enumerate source files in the Git checkout")
    source_files = os.fsdecode(listing.stdout).split("\0")
    source_hashes = {name: sha256_file(root / name) for name in sorted(source_files)
                     if (name == "CMakeLists.txt" or
                         (name.split("/")[0] in {"include", "src", "tools", "bench"} and
                          Path(name).suffix in {".hpp", ".cpp", ".py", ".sh"})) and
                     (root / name).is_file()}
    archive_info = source.stat()
    tool_info = {name: tool.stat() for name, tool in tools.items()}
    evidence = {
        "schema_version": 1,
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "archive": {"name": source.name, "bytes": archive_info.st_size,
                    "sha256": sha256_file(source), "source_url": args.source_url},
        "environment": {"platform": platform.platform(), "machine": platform.machine(),
                        "python": platform.python_version()},
        "source": {"git_commit": git_output(root, "rev-parse", "HEAD"),
                   "git_dirty": bool(git_output(root, "status", "--porcelain")),
                   "file_sha256": source_hashes,
                   "diff_sha256": hashlib.sha256((git_output(root, "diff", "HEAD") or "").encode()).hexdigest()},
        "tools": {name: {"sha256": sha256_file(tool)} for name, tool in tools.items()},
        "runs": {}, "checks": {}, "passed": False,
        "timing_scope": "Python gzip streaming with hashing and pipe I/O; not a benchmark",
    }
    args.output.mkdir(parents=True)
    for name, tool in tools.items():
        print(f"Running {name} on {source.name}", flush=True)
        evidence["runs"][name] = run_stream(tool, source, args.output / f"{name}.txt")
    census, replay = (evidence["runs"][name] for name in tools)
    checks = evidence["checks"]
    checks["tools_succeeded"] = all(run["exit_code"] == 0 and run["error"] is None
                                    for run in (census, replay))
    checks["archive_unchanged"] = unchanged(source, archive_info)
    checks["tools_unchanged"] = all(unchanged(tool, tool_info[name]) for name, tool in tools.items())
    checks["same_raw_input"] = (census["raw_bytes"] == replay["raw_bytes"] > 0 and
                                census["raw_sha256"] == replay["raw_sha256"])
    try:
        ctext = read_tool_report(args.output / census["log"])
        rtext = read_tool_report(args.output / replay["log"])
        rows = re.findall(r"^([A-Za-z])[ \t]+.+?[ \t]+(\d+)[ \t]+(\d+)[ \t]*$", ctext, re.MULTILINE)
        counts = {code: int(count) for code, count, _ in rows}
        if len(counts) != len(rows):
            raise ValueError("duplicate census message type")
        c_messages = field(r"^messages[ \t]+([0-9]+)[ \t]*$", ctext)
        r_messages = field(r"^messages[ \t]+([0-9]+)(?:[ \t]+in[ \t]+[^\r\n]+)?[ \t]*$", rtext)
        evidence["summary"] = {
            "messages": c_messages, "message_counts": counts,
            "raw_bytes": census["raw_bytes"], "raw_sha256": census["raw_sha256"],
            "peak_orders": field(r"^peak orders[ \t]+([0-9]+)[ \t]*$", rtext),
            "live_orders_at_end": field(r"^live at end[ \t]+([0-9]+) orders[ \t]*$", rtext),
            "final_book_hash": field(r"^book hash[ \t]+([0-9a-f]{16})[ \t]*$", rtext, str),
        }
        checks["same_message_count"] = c_messages == r_messages == sum(counts.values()) > 0
        checks["census_frame_lengths"] = bool(rows) and all(
            code in LENGTHS and int(size) == counts[code] * (LENGTHS[code] + 2)
            for code, _, size in rows)
        framed_bytes = sum(int(size) for _, _, size in rows)
        checks["census_byte_identity"] = ("== file size" in ctext and
                                         field(r"^file bytes[ \t]+([0-9]+)[ \t]*$", ctext) == census["raw_bytes"] and
                                         census["raw_bytes"] - framed_bytes in (0, 2))
        checks["no_trailing_bytes"] = all(field(r"^trailing[ \t]+([0-9]+) bytes outside complete frames[ \t]*$", text) == 0
                                          for text in (ctext, rtext))
        checks["system_C_seen"] = bool(re.search(r"^end of messages\s+seen$", rtext, re.MULTILINE))
        checks["book_empty_at_end"] = evidence["summary"]["live_orders_at_end"] == 0
        checks["no_records_after_end"] = field(
            r"^after end[ \t]+([0-9]+) records after session end[ \t]*$", rtext
        ) == 0
        anomalies = REPLAY_ANOMALIES.fullmatch(field(r"^anomalies\s+(.+)$", rtext, str))
        checks["no_replay_anomalies"] = anomalies is not None and all(int(value) == 0 for value in anomalies.groups())
    except ValueError as exc:
        evidence["report_error"] = str(exc)
        checks["reports_parseable"] = False
    evidence["passed"] = all(checks.values())
    report = args.output / "validation.json"
    try:
        with TemporaryDirectory(dir=args.output, prefix=".validation-report-") as directory:
            staged = Path(directory) / report.name
            staged.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
            os.link(staged, report)
    except OSError as error:
        parser.error(f"Cannot publish validation report: {error}")
    print(f"{'PASS' if evidence['passed'] else 'FAIL'}: {report}")
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
