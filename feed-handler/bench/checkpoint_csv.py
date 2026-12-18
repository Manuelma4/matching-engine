"""Physical records emitted by journal_replay, before checking their numeric contents."""

# Four unsigned 64-bit decimals, two 16-digit hashes, five commas and CRLF.
MAX_LINE_BYTES = 4 * 20 + 2 * 16 + 5 + 2


def checkpoint_lines(stream):
    """Bound each read and reject CSV quoting or blank rows the producer never writes."""
    while line := stream.readline(MAX_LINE_BYTES + 1):
        if (len(line) > MAX_LINE_BYTES or not line.endswith(b"\n") or b'"' in line
                or b"\r" in line.removesuffix(b"\r\n") or not line.strip()):
            raise ValueError("malformed checkpoint line")
        yield line.decode("ascii")
