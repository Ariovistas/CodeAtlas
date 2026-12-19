"""Structure-aware chunking (plan C008).

Functions and methods become their own chunks; class headers and leftover
module code become separate chunks so evidence is not duplicated. Long units
split into line windows that keep their parent symbol. Unsupported text uses
deterministic line windows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..source.coordinates import LineIndex

CHUNKER_VERSION = "chunk-1"
MAX_LINES = 80
WINDOW = 60
_HEADING = re.compile(rb"^#{1,6}\s")


@dataclass
class Chunk:
    kind: str
    label: str
    start: int
    end: int
    symbol_index: int | None


def _windows(index: LineIndex, first: int, last: int, size: int):
    line = first
    while line <= last:
        stop = min(line + size - 1, last)
        yield line, stop
        line = stop + 1


def _nonblank(data: bytes, start: int, end: int) -> bool:
    return bool(data[start:end].strip())


def build_chunks(path: str, language: str, data: bytes, symbols: list[dict]) -> list[Chunk]:
    if not data.strip():
        return []
    index = LineIndex.from_bytes(data)
    chunks: list[Chunk] = []
    if language in ("python", "javascript", "typescript"):
        covered = [False] * (index.line_count + 1)
        for i, sym in enumerate(symbols):
            if sym["kind"] == "module":
                continue
            parent = sym.get("parent")
            if parent and symbols[parent]["kind"] in ("function", "method"):
                continue  # nested def: already inside its parent's chunk
            start, end = sym["start"], sym["end"]
            first, last = sym["start_line"], sym["end_line"]
            if sym["kind"] == "class":
                children = [s for s in symbols if s.get("parent") == i]
                if children:
                    head_last = max(first, min(s["start_line"] for s in children) - 1)
                    last = min(head_last, first + 39)
                    start, end = start, index.line_span(first, last)[1]
                    label = f"{sym['qualname']} (class header)"
                else:
                    label = sym["qualname"]
            else:
                label = sym["qualname"]
            for ln in range(first, last + 1):
                covered[ln] = True
            if last - first + 1 <= MAX_LINES:
                chunks.append(Chunk(sym["kind"], label, start, end, i))
            else:
                for part, (a, b) in enumerate(_windows(index, first, last, WINDOW), start=1):
                    s, e = index.line_span(a, b)
                    s, e = max(s, start), min(e, end)
                    if e > s:
                        chunks.append(Chunk(sym["kind"], f"{label} (part {part})", s, e, i))
        # Remaining module-level lines, grouped into windows.
        run: list[int] = []
        for ln in range(1, index.line_count + 2):
            if ln <= index.line_count and not covered[ln] and len(run) < 40:
                run.append(ln)
                continue
            if run:
                s, e = index.line_span(run[0], run[-1])
                if _nonblank(data, s, e):
                    chunks.append(Chunk("module", f"{path} (module code)", s, e, 0))
            run = [ln] if ln <= index.line_count and not covered[ln] else []
    elif language == "markdown":
        starts = [ln for ln in range(1, index.line_count + 1) if _HEADING.match(data[index.line_starts[ln - 1]:])]
        if not starts or starts[0] != 1:
            starts.insert(0, 1)
        bounds = starts + [index.line_count + 1]
        for a, b in zip(bounds, bounds[1:]):
            heading = data[index.line_starts[a - 1]: index.line_span(a, a)[1]].decode("utf-8", "replace").strip("# \r\n")
            for part, (x, y) in enumerate(_windows(index, a, b - 1, WINDOW), start=1):
                s, e = index.line_span(x, y)
                if _nonblank(data, s, e):
                    label = f"{path} § {heading or 'intro'}" + (f" (part {part})" if part > 1 else "")
                    chunks.append(Chunk("doc", label, s, e, None))
    else:
        for a, b in _windows(index, 1, index.line_count, WINDOW):
            s, e = index.line_span(a, b)
            if _nonblank(data, s, e):
                chunks.append(Chunk("text", f"{path} (lines {a}-{b})", s, e, None))
    return chunks
