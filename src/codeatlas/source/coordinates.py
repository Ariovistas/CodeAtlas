"""Byte/line coordinate ledger (plan C003).

Spans are half-open byte ranges [start, end) over the original blob bytes.
Lines are 1-based; the last line of a non-empty span is derived from end - 1.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from dataclasses import dataclass

BOM = b"\xef\xbb\xbf"


class EncodingError(ValueError):
    pass


def decode_source(data: bytes) -> str:
    """Decode UTF-8 (with or without BOM). Other encodings are rejected."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise EncodingError(f"not valid UTF-8 at byte {exc.start}") from exc


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class LineIndex:
    line_starts: tuple[int, ...]
    size: int

    @classmethod
    def from_bytes(cls, data: bytes) -> LineIndex:
        starts = [0]
        pos = data.find(b"\n")
        while pos != -1:
            starts.append(pos + 1)
            pos = data.find(b"\n", pos + 1)
        # A trailing newline does not create a citable empty line.
        if len(starts) > 1 and starts[-1] == len(data):
            starts.pop()
        return cls(tuple(starts), len(data))

    @property
    def line_count(self) -> int:
        return len(self.line_starts) if self.size else 0

    def line_of(self, offset: int) -> int:
        if offset < 0 or offset > self.size:
            raise ValueError(f"offset {offset} outside 0..{self.size}")
        return bisect_right(self.line_starts, offset)

    def span_lines(self, start: int, end: int) -> tuple[int, int]:
        if not (0 <= start < end <= self.size):
            raise ValueError(f"invalid span [{start},{end}) for size {self.size}")
        return self.line_of(start), self.line_of(end - 1)

    def line_span(self, first_line: int, last_line: int) -> tuple[int, int]:
        """Byte span covering whole lines first..last (inclusive, 1-based)."""
        if not (1 <= first_line <= last_line <= self.line_count):
            raise ValueError("line range out of bounds")
        start = self.line_starts[first_line - 1]
        end = self.line_starts[last_line] if last_line < len(self.line_starts) else self.size
        return start, end

    def offset(self, line: int, col_byte: int) -> int:
        """Byte offset of a 1-based line and 0-based byte column."""
        return self.line_starts[line - 1] + col_byte
