"""Python symbols, import sites and call sites via the stdlib `ast` module.

The source is parsed, never compiled or executed. ast column offsets are UTF-8
byte offsets, so spans map straight onto the original blob bytes.
"""

from __future__ import annotations

import ast
import builtins

from ..source.coordinates import BOM, LineIndex

ANALYZER_VERSION = "py-ast-1"
BUILTIN_NAMES = frozenset(dir(builtins))


def analyze_python(data: bytes) -> dict:
    index = LineIndex.from_bytes(data)
    bom = len(BOM) if data.startswith(BOM) else 0
    try:
        tree = ast.parse(data, type_comments=False)
    except (SyntaxError, ValueError) as exc:
        line = getattr(exc, "lineno", None)
        return {
            "symbols": [_module_symbol(data, index)],
            "imports": [],
            "calls": [],
            "diagnostics": [f"syntax error{f' at line {line}' if line else ''}: {getattr(exc, 'msg', exc)}"],
        }

    def off(line: int, col: int) -> int:
        return index.offset(line, col + (bom if line == 1 else 0))

    def span(node: ast.AST) -> tuple[int, int]:
        start = off(node.lineno, node.col_offset)
        end = off(node.end_lineno, node.end_col_offset)
        return start, max(end, start + 1)

    symbols: list[dict] = [_module_symbol(data, index)]
    imports: list[dict] = []
    calls: list[dict] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.stack: list[int] = [0]  # symbol indexes; 0 = module
            self.local_names: list[set[str]] = [set()]
            self.class_stack: list[int | None] = [None]

        def _define(self, node, kind: str) -> int:
            parent = self.stack[-1]
            parent_q = symbols[parent]["qualname"] if parent else ""
            start, end = span(node)
            # Include decorators in the symbol span.
            for dec in getattr(node, "decorator_list", []):
                start = min(start, off(dec.lineno, max(dec.col_offset - 1, 0)))  # include the "@"
            first, last = index.span_lines(start, end)
            symbols.append(
                {
                    "kind": kind,
                    "name": node.name,
                    "qualname": f"{parent_q}.{node.name}" if parent_q else node.name,
                    "start": start,
                    "end": end,
                    "start_line": first,
                    "end_line": last,
                    "parent": parent,
                    "class_parent": self.class_stack[-1] if kind == "method" else None,
                }
            )
            self.local_names[-1].add(node.name)
            return len(symbols) - 1

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            for d in node.decorator_list + node.bases:
                self.visit(d)
            idx = self._define(node, "class")
            self.stack.append(idx)
            self.local_names.append(set())
            self.class_stack.append(idx)
            for stmt in node.body:
                self.visit(stmt)
            self.class_stack.pop()
            self.local_names.pop()
            self.stack.pop()

        def _visit_func(self, node) -> None:
            for d in node.decorator_list:
                self.visit(d)
            in_class = self.class_stack[-1] is not None and self.stack[-1] == self.class_stack[-1]
            idx = self._define(node, "method" if in_class else "function")
            params = {a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)}
            assigned = {
                t.id
                for sub in ast.walk(node)
                if isinstance(sub, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.For, ast.With))
                for t in ast.walk(sub)
                if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)
            }
            self.stack.append(idx)
            self.local_names.append(params | assigned)
            self.class_stack.append(None)
            for stmt in node.body:
                self.visit(stmt)
            self.class_stack.pop()
            self.local_names.pop()
            self.stack.pop()

        visit_FunctionDef = _visit_func
        visit_AsyncFunctionDef = _visit_func

        def visit_Import(self, node: ast.Import) -> None:
            s, e = span(node)
            for alias in node.names:
                imports.append(
                    {
                        "module": alias.name,
                        "name": None,
                        "alias": alias.asname or alias.name.split(".")[0],
                        "bind_full": alias.asname is not None,
                        "level": 0,
                        "start": s,
                        "end": e,
                        "line": node.lineno,
                        "scope": self.stack[-1],
                    }
                )

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            s, e = span(node)
            for alias in node.names:
                imports.append(
                    {
                        "module": node.module or "",
                        "name": alias.name,
                        "alias": alias.asname or alias.name,
                        "bind_full": True,
                        "level": node.level,
                        "start": s,
                        "end": e,
                        "line": node.lineno,
                        "scope": self.stack[-1],
                    }
                )

        def visit_Call(self, node: ast.Call) -> None:
            chain = _name_chain(node.func)
            if chain:
                s, e = span(node.func)
                shadowed = len(self.stack) > 1 and chain[0] in self.local_names[-1] and chain[0] not in _enclosing_defs(self.stack[-1])
                calls.append(
                    {
                        "chain": chain,
                        "start": s,
                        "end": e,
                        "line": node.lineno,
                        "scope": self.stack[-1],
                        "class_scope": _enclosing_class(self.stack),
                        "shadowed": shadowed,
                    }
                )
            self.generic_visit(node)

    def _enclosing_defs(scope_idx: int) -> set[str]:
        return {s["name"] for s in symbols[1:] if s["parent"] == scope_idx}

    def _enclosing_class(stack: list[int]) -> int | None:
        for idx in reversed(stack):
            if idx and symbols[idx]["kind"] == "class":
                return idx
        return None

    Visitor().visit(tree)
    return {"symbols": symbols, "imports": imports, "calls": calls, "diagnostics": []}


def _module_symbol(data: bytes, index: LineIndex) -> dict:
    end = max(len(data), 1)
    return {
        "kind": "module",
        "name": "",
        "qualname": "",
        "start": 0,
        "end": len(data),
        "start_line": 1 if data else 0,
        "end_line": index.line_of(end - 1) if data else 0,
        "parent": None,
        "class_parent": None,
    }


def _name_chain(node: ast.AST) -> list[str] | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return list(reversed(parts))
    return None
