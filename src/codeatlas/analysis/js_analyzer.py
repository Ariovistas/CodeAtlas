"""Lightweight TypeScript/JavaScript adapter (beta).

The full plan uses pinned Tree-sitter grammars. This build uses a small,
dependency-free scanner that finds top-level functions, classes, arrow
function constants, class methods, import/require sites with their bindings,
and call sites inside definitions. Strings, template literals and comments are
masked before call sites are collected. The resolver turns call sites into
labelled edges (see resolve.py); anything the scanner cannot see clearly stays
unresolved rather than guessed.
"""

from __future__ import annotations

import re

from ..source.coordinates import LineIndex

ANALYZER_VERSION = "js-scan-2"

_DEF_PATTERNS = [
    ("function", re.compile(rb"^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*[<(]", re.M)),
    ("class", re.compile(rb"^[ \t]*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)", re.M)),
    ("function", re.compile(
        rb"^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*"
        rb"(?:async\s+)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>)", re.M)),
    ("interface", re.compile(rb"^[ \t]*(?:export\s+)?(?:interface|type)\s+([A-Za-z_$][\w$]*)", re.M)),
]
_METHOD = re.compile(
    rb"^[ \t]+(?:(?:public|private|protected|static|async|readonly|override|get|set)\s+)*([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::\s*[^{;]+)?\{",
    re.M,
)
_IMPORT = re.compile(rb"""(?:^|[\s;])(?:import\s[^'";]*?from\s*|import\s*|export\s[^'";]*?from\s*)['"]([^'"]+)['"]""", re.M)
_REQUIRE = re.compile(rb"""\brequire\(\s*['"]([^'"]+)['"]\s*\)""")
_KEYWORDS = {b"if", b"for", b"while", b"switch", b"catch", b"function", b"return", b"constructor"}
_CALL = re.compile(rb"(?:(?<=\.\.\.)|(?<![\w$.]))((?:this|[A-Za-z_$][\w$]*)(?:\s*\??\.\s*[A-Za-z_$][\w$]*)*)\s*(?:<[\w$,\s\[\]|]*>)?\s*\(")
_NOT_CALLS = {
    "if", "for", "while", "switch", "catch", "function", "return", "typeof", "new", "await", "super", "import",
    "constructor", "async", "yield", "delete", "void", "in", "of", "instanceof", "else", "do", "case", "throw",
}
_IMPORT_STMT = re.compile(rb"""^[ \t]*import\s+(?:type\s+)?([^'";]*?)\s+from\s*['"]([^'"]+)['"]""", re.M)
_LOCAL_DECL = re.compile(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)|(?:const|let|var)\s*\{([^}]*)\}")


def _block_end(data: bytes, start: int) -> int:
    """End offset of the brace block that opens at or after `start`.

    Skips strings, template literals and comments. Returns the end of the line
    for declarations without a block (e.g. `type X = ...;`).
    """
    i = data.find(b"{", start)
    nl = data.find(b"\n", start)
    semi = data.find(b";", start)
    if i == -1 or (semi != -1 and semi < i and (nl == -1 or semi < nl)):
        stop = nl if nl != -1 else len(data)
        return stop
    depth, n = 0, len(data)
    while i < n:
        c = data[i : i + 1]
        if c in (b'"', b"'", b"`"):
            q, i = c, i + 1
            while i < n and data[i : i + 1] != q:
                i += 2 if data[i : i + 1] == b"\\" else 1
        elif data.startswith(b"//", i):
            i = data.find(b"\n", i)
            i = n if i == -1 else i
        elif data.startswith(b"/*", i):
            i = data.find(b"*/", i + 2)
            i = n if i == -1 else i + 1
        elif c == b"{":
            depth += 1
        elif c == b"}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def analyze_js(data: bytes) -> dict:
    index = LineIndex.from_bytes(data)
    symbols: list[dict] = [
        {
            "kind": "module", "name": "", "qualname": "", "start": 0, "end": len(data),
            "start_line": 1 if data else 0,
            "end_line": index.line_of(len(data) - 1) if data else 0,
            "parent": None, "class_parent": None,
        }
    ]
    found: list[tuple[int, int, str, str]] = []
    for kind, pat in _DEF_PATTERNS:
        for m in pat.finditer(data):
            start = m.start() + (len(m.group(0)) - len(m.group(0).lstrip()))
            end = _block_end(data, m.end())
            found.append((start, max(end, start + 1), kind, m.group(1).decode()))
    found.sort()
    seen: set[int] = set()
    for start, end, kind, name in found:
        if start in seen:
            continue
        seen.add(start)
        # Top-level only: skip definitions nested inside an earlier definition.
        if any(sym["start"] <= start and end <= sym["end"] for sym in symbols[1:]):
            continue
        first, last = index.span_lines(start, end)
        symbols.append({
            "kind": kind, "name": name, "qualname": name, "start": start, "end": end,
            "start_line": first, "end_line": last, "parent": 0, "class_parent": None,
        })
        if kind == "class":
            cls_idx = len(symbols) - 1
            body_start = data.find(b"{", start)
            for mm in _METHOD.finditer(data, body_start + 1 if body_start != -1 else end, end):
                if mm.group(1) in _KEYWORDS and mm.group(1) != b"constructor":
                    continue
                ms = mm.start() + (len(mm.group(0)) - len(mm.group(0).lstrip()))
                me = _block_end(data, mm.end() - 1)
                if me > end:
                    continue
                f2, l2 = index.span_lines(ms, me)
                mname = mm.group(1).decode()
                symbols.append({
                    "kind": "method", "name": mname, "qualname": f"{name}.{mname}", "start": ms, "end": me,
                    "start_line": f2, "end_line": l2, "parent": cls_idx, "class_parent": cls_idx,
                })

    imports = []
    for pat in (_IMPORT, _REQUIRE):
        for m in pat.finditer(data):
            s, e = m.start(1) - 1, m.end(1) + 1
            imports.append({
                "module": m.group(1).decode(errors="replace"), "name": None, "alias": None,
                "bind_full": False, "level": 0, "start": s, "end": e,
                "line": index.line_of(s), "scope": 0,
            })
    bindings = _import_bindings(data)
    for imp in imports:
        imp["bindings"] = bindings.get(imp["module"], [])
    calls = _calls(data, symbols, index)
    return {"symbols": symbols, "imports": imports, "calls": calls, "diagnostics": []}


def _mask(data: bytes) -> bytes:
    """Replace string, template-literal and comment contents with spaces (offsets unchanged)."""
    out = bytearray(data)
    i, n = 0, len(data)
    while i < n:
        c = data[i : i + 1]
        if c in (b'"', b"'", b"`"):
            j = i + 1
            while j < n and data[j : j + 1] != c:
                j += 2 if data[j : j + 1] == b"\\" else 1
            for k in range(i + 1, min(j, n)):
                if out[k] != 0x0A:
                    out[k] = 0x20
            i = j + 1
        elif data.startswith(b"//", i):
            j = data.find(b"\n", i)
            j = n if j == -1 else j
            out[i:j] = b" " * (j - i)
            i = j
        elif data.startswith(b"/*", i):
            j = data.find(b"*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if out[k] != 0x0A:
                    out[k] = 0x20
            i = j
        else:
            i += 1
    return bytes(out)


def _import_bindings(data: bytes) -> dict[str, list[dict]]:
    """Local names bound by ES imports: default, namespace and named (with aliases)."""
    out: dict[str, list[dict]] = {}
    for m in _IMPORT_STMT.finditer(data):
        clause, module = m.group(1).decode(errors="replace"), m.group(2).decode(errors="replace")
        binds = out.setdefault(module, [])
        clause = clause.strip()
        named = re.search(r"\{([^}]*)\}", clause)
        if named:
            for part in named.group(1).split(","):
                part = part.strip().removeprefix("type ").strip()
                if not part:
                    continue
                if " as " in part:
                    imported, local = (x.strip() for x in part.split(" as ", 1))
                else:
                    imported = local = part
                binds.append({"local": local, "imported": imported})
            clause = clause[: named.start()] + clause[named.end() :]
        ns = re.search(r"\*\s*as\s+([A-Za-z_$][\w$]*)", clause)
        if ns:
            binds.append({"local": ns.group(1), "imported": "*"})
            clause = clause[: ns.start()] + clause[ns.end() :]
        default = clause.strip(" ,")
        if re.fullmatch(r"[A-Za-z_$][\w$]*", default or ""):
            binds.append({"local": default, "imported": "default"})
    return out


def _calls(data: bytes, symbols: list[dict], index: LineIndex) -> list[dict]:
    masked = _mask(data)
    defs = [(i, s) for i, s in enumerate(symbols) if i > 0 and s["kind"] in ("function", "method")]
    calls = []
    for m in _CALL.finditer(masked):
        raw = re.sub(rb"\s+", b"", m.group(1)).replace(b"?.", b".").decode()
        chain = raw.split(".")
        if chain[0] in _NOT_CALLS or chain[-1] in _NOT_CALLS:
            continue
        start, end = m.start(1), m.end(1)
        # Skip the definition's own name: `function foo(` / method headers `foo(...) {`.
        before = masked[max(0, start - 12) : start]
        if re.search(rb"(function\s*\*?\s*|\bnew\s+)$", before):
            continue
        scope = 0
        for i, s in defs:
            if s["start"] <= start < s["end"]:
                if scope == 0 or symbols[scope]["start"] <= s["start"]:
                    scope = i
        if scope == 0:
            continue  # module-level calls are not attributed to a definition
        sym = symbols[scope]
        if start == sym["start"] or masked[sym["start"] : start].strip() in (b"", b"async", b"static", b"public", b"private", b"protected"):
            continue  # this is the method header itself
        body = masked[sym["start"] : sym["end"]].decode(errors="replace")
        header = body.split("{", 1)[0]
        params = set(re.findall(r"[A-Za-z_$][\w$]*", header.split("(", 1)[1] if "(" in header else ""))
        locals_ = set()
        for lm in _LOCAL_DECL.finditer(body):
            if lm.group(1):
                locals_.add(lm.group(1))
            elif lm.group(2):
                locals_.update(x.split(":")[-1].strip() for x in lm.group(2).split(",") if x.strip())
        calls.append({
            "chain": chain, "start": start, "end": end, "line": index.line_of(start), "scope": scope,
            "class_scope": sym["class_parent"], "shadowed": chain[0] != "this" and (chain[0] in params or chain[0] in locals_),
        })
    return calls
