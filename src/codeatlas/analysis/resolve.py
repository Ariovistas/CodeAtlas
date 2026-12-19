"""Conservative static import and call resolution (plan C006/C007).

Every edge carries a status:
  resolved   - a unique supported static binding (not proof the call runs)
  candidate  - plausible targets, e.g. self.method() that a subclass may override
  external   - builtin or a package outside the snapshot
  unresolved - no supported static binding; the reason says why
"""

from __future__ import annotations

import json
import posixpath
from dataclasses import dataclass, field

from .python_analyzer import BUILTIN_NAMES

RULE_VERSION = "resolve-2"

JS_GLOBALS = frozenset(
    """console JSON Math Object Array Promise Number String Boolean Date Map Set WeakMap Symbol Error TypeError
    RegExp parseInt parseFloat isNaN fetch setTimeout clearTimeout setInterval clearInterval structuredClone
    encodeURIComponent decodeURIComponent window document localStorage sessionStorage crypto Intl BigInt
    require process Buffer URL URLSearchParams AbortController queueMicrotask""".split()
)


@dataclass
class FileAnalysis:
    file_id: int
    path: str
    language: str
    result: dict
    symbol_ids: list[int] = field(default_factory=list)  # analysis index -> symbol_id


def python_module_names(path: str, src_roots: tuple[str, ...] = ("", "src/", "lib/")) -> list[str]:
    if not path.endswith(".py"):
        return []
    names = []
    for root in src_roots:
        if root and not path.startswith(root):
            continue
        rel = path[len(root):-3]
        parts = rel.split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(p.isidentifier() for p in parts):
            names.append(".".join(parts))
    return names


class Resolver:
    def __init__(self, files: list[FileAnalysis]):
        self.files = files
        self.modules: dict[str, list[FileAnalysis]] = {}
        for fa in files:
            if fa.language == "python":
                for name in python_module_names(fa.path):
                    self.modules.setdefault(name, []).append(fa)
        self.by_path = {fa.path: fa for fa in files}
        self.methods_by_name: dict[str, list[int]] = {}
        for fa in files:
            for i, sym in enumerate(fa.result["symbols"]):
                if sym["kind"] == "method":
                    self.methods_by_name.setdefault(sym["name"], []).append(fa.symbol_ids[i])

    # ---------- helpers ----------
    def _module(self, name: str) -> FileAnalysis | None | str:
        hits = self.modules.get(name, [])
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return "ambiguous"
        return None

    @staticmethod
    def _top_level(fa: FileAnalysis, name: str) -> int | None:
        for i, sym in enumerate(fa.result["symbols"]):
            if sym["parent"] == 0 and sym["name"] == name:
                return fa.symbol_ids[i]
        return None

    def _own_module(self, fa: FileAnalysis) -> str:
        names = python_module_names(fa.path)
        return names[-1] if names else fa.path[:-3].replace("/", ".")

    def _absolute(self, fa: FileAnalysis, module: str, level: int) -> str | None:
        if level == 0:
            return module
        parts = self._own_module(fa).split(".") if self._own_module(fa) else []
        if not fa.path.endswith("__init__.py"):
            parts = parts[:-1]
        drop = level - 1
        if drop > len(parts):
            return None
        base = parts[: len(parts) - drop]
        return ".".join([*base, *([module] if module else [])])

    # ---------- edges ----------
    def edges(self) -> list[dict]:
        out: list[dict] = []
        for fa in self.files:
            if fa.language == "python":
                out.extend(self._python_import_edges(fa))
                out.extend(self._python_call_edges(fa))
            elif fa.language in ("javascript", "typescript"):
                out.extend(self._js_import_edges(fa))
                out.extend(self._js_call_edges(fa))
        return out

    def _edge(self, fa, kind, site, scope_idx, target_name, status, reason, target=None, candidates=()):
        return {
            "edge_type": kind,
            "src_symbol_id": fa.symbol_ids[scope_idx],
            "src_file_id": fa.file_id,
            "site_start_byte": site["start"],
            "site_end_byte": site["end"],
            "site_line": site["line"],
            "target_name": target_name,
            "target_symbol_id": target,
            "candidates_json": json.dumps(list(candidates)),
            "status": status,
            "reason": reason,
            "rule_version": RULE_VERSION,
        }

    def _python_import_edges(self, fa: FileAnalysis) -> list[dict]:
        out = []
        for imp in fa.result["imports"]:
            mod = self._absolute(fa, imp["module"], imp["level"])
            shown = ("." * imp["level"]) + imp["module"] + (f".{imp['name']}" if imp["name"] else "")
            if mod is None:
                out.append(self._edge(fa, "IMPORTS", imp, imp["scope"], shown, "unresolved", "relative import climbs above the repository root"))
                continue
            target_mod = mod
            if imp["name"] and isinstance(self._module(f"{mod}.{imp['name']}" if mod else imp["name"]), FileAnalysis):
                target_mod = f"{mod}.{imp['name']}" if mod else imp["name"]
            hit = self._module(target_mod)
            if hit == "ambiguous":
                cands = [f.symbol_ids[0] for f in self.modules[target_mod]]
                out.append(self._edge(fa, "IMPORTS", imp, imp["scope"], shown, "candidate", "several files map to this module", candidates=cands))
            elif hit is None:
                out.append(self._edge(fa, "IMPORTS", imp, imp["scope"], shown, "external", "module is not in this snapshot (package or stdlib)"))
            else:
                target = hit.symbol_ids[0]
                if imp["name"] and target_mod == mod:
                    sym = self._top_level(hit, imp["name"])
                    if sym is not None:
                        target = sym
                out.append(self._edge(fa, "IMPORTS", imp, imp["scope"], shown, "resolved", "local module path", target=target))
        return out

    def _scope_chain(self, fa: FileAnalysis, scope_idx: int) -> list[int]:
        chain, cur = [], scope_idx
        while cur is not None:
            chain.append(cur)
            cur = fa.result["symbols"][cur]["parent"]
        return chain

    def _bindings(self, fa: FileAnalysis, chain: list[int]) -> dict[str, dict]:
        visible = set(chain)
        binds: dict[str, dict] = {}
        for imp in fa.result["imports"]:
            if imp["scope"] in visible and imp["alias"]:
                binds[imp["alias"]] = imp
        return binds

    def _python_call_edges(self, fa: FileAnalysis) -> list[dict]:
        syms = fa.result["symbols"]
        out = []
        for call in fa.result["calls"]:
            chain = call["chain"]
            name = ".".join(chain)
            scopes = self._scope_chain(fa, call["scope"])

            def edge(status, reason, target=None, cands=(), call=call, name=name):
                return self._edge(fa, "CALLS", call, call["scope"], name, status, reason, target, cands)

            head = chain[0]
            # self.method() / cls.method() inside a class
            if len(chain) == 2 and head in ("self", "cls") and call["class_scope"] is not None:
                cls_idx = call["class_scope"]
                hits = [fa.symbol_ids[i] for i, s in enumerate(syms) if s["parent"] == cls_idx and s["name"] == chain[1]]
                if hits:
                    out.append(edge("candidate", "method on self; a subclass may override it", hits[0], hits))
                else:
                    out.append(edge("unresolved", "not defined on the enclosing class (may be inherited or dynamic)"))
                continue
            if call["shadowed"]:
                if len(chain) == 1:
                    out.append(edge("unresolved", f"'{head}' is rebound locally (parameter or assignment)"))
                else:
                    out.append(self._attribute_call(chain, edge, f"method call on local value '{head}' of unknown type"))
                continue

            # Lexical definitions, innermost scope first. Class bodies are not
            # visible from inside their methods (Python scoping rule).
            local = None
            for depth, sc in enumerate(scopes):
                if depth > 0 and syms[sc]["kind"] == "class":
                    continue
                for i, s in enumerate(syms):
                    if s["parent"] == sc and s["name"] == head and i != 0:
                        local = i
                        break
                if local is not None:
                    break
            if local is not None:
                if len(chain) == 1:
                    out.append(edge("resolved", "lexical scope definition", fa.symbol_ids[local]))
                else:
                    hits = [fa.symbol_ids[i] for i, s in enumerate(syms) if s["parent"] == local and s["name"] == chain[1]]
                    if syms[local]["kind"] == "class" and len(chain) == 2 and hits:
                        out.append(edge("resolved", "attribute of a locally defined class", hits[0]))
                    else:
                        out.append(edge("unresolved", "attribute access not statically supported"))
                continue

            binds = self._bindings(fa, scopes)
            if head in binds:
                out.append(self._resolve_import_call(fa, binds[head], chain, edge))
                continue
            if len(chain) == 1 and head in BUILTIN_NAMES:
                out.append(edge("external", "Python builtin"))
                continue
            if len(chain) > 1:
                out.append(self._attribute_call(chain, edge, "attribute call on a value of unknown type"))
                continue
            out.append(edge("unresolved", "no static binding found"))
        return out

    def _attribute_call(self, chain, edge, reason):
        """obj.method(): the receiver type is unknown, so list same-named methods as candidates."""
        cands = self.methods_by_name.get(chain[-1], [])[:5]
        if not cands:
            return edge("unresolved", reason)
        return edge("candidate", f"{reason}; {len(cands)} method(s) named '{chain[-1]}'", cands[0] if len(cands) == 1 else None, cands)

    def _resolve_import_call(self, fa, imp, chain, edge):
        mod = self._absolute(fa, imp["module"], imp["level"])
        if mod is None:
            return edge("unresolved", "relative import climbs above the repository root")
        if imp["name"]:  # from mod import name [as alias]
            dotted = [*(mod.split(".") if mod else []), imp["name"], *chain[1:]]
        elif imp["bind_full"]:  # import a.b as alias
            dotted = [*mod.split("."), *chain[1:]]
        else:  # import a.b  -> binds "a"
            dotted = list(chain)
        # Longest prefix that is a module in this snapshot, then one attribute.
        for cut in range(len(dotted) - 1, 0, -1):
            hit = self._module(".".join(dotted[:cut]))
            if hit == "ambiguous":
                return edge("candidate", "several files map to this module")
            if isinstance(hit, FileAnalysis):
                rest = dotted[cut:]
                sym = self._top_level(hit, rest[0])
                if sym is None:
                    return edge("unresolved", f"'{rest[0]}' is not a top-level definition of {'.'.join(dotted[:cut])}")
                if len(rest) == 1:
                    return edge("resolved", "import alias to a local module definition", sym)
                hits = [
                    hit.symbol_ids[i]
                    for i, s in enumerate(hit.result["symbols"])
                    if s["name"] == rest[1] and s["parent"] is not None and hit.symbol_ids[s["parent"]] == sym
                ]
                if len(rest) == 2 and hits:
                    return edge("resolved", "class attribute via import alias", hits[0])
                return edge("unresolved", "attribute chain not statically supported")
        return edge("external", f"package '{dotted[0]}' is not in this snapshot")

    def _js_files(self, fa: FileAnalysis, spec: str) -> list[FileAnalysis] | str:
        base = posixpath.normpath(posixpath.join(posixpath.dirname(fa.path), spec))
        if base.startswith(".."):
            return "outside"
        stem = base.rsplit(".", 1)[0] if base.endswith((".js", ".jsx", ".mjs")) else base
        tries = [base] + [stem + ext for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs")] + [
            f"{base}/index{ext}" for ext in (".ts", ".tsx", ".js", ".jsx")
        ]
        return [self.by_path[p] for p in dict.fromkeys(tries) if p in self.by_path]

    def _js_call_edges(self, fa: FileAnalysis) -> list[dict]:
        syms = fa.result["symbols"]
        binds: dict[str, tuple[dict, dict]] = {}
        for imp in fa.result["imports"]:
            for b in imp.get("bindings", []):
                binds[b["local"]] = (imp, b)
        out = []
        for call in fa.result.get("calls", []):
            chain = call["chain"]
            name = ".".join(chain)

            def edge(status, reason, target=None, cands=(), call=call, name=name):
                return self._edge(fa, "CALLS", call, call["scope"], name, status, reason, target, cands)

            head = chain[0]
            if head == "this":
                cls_idx = call["class_scope"]
                if len(chain) == 2 and cls_idx is not None:
                    hits = [fa.symbol_ids[i] for i, s in enumerate(syms) if s["parent"] == cls_idx and s["name"] == chain[1]]
                    if hits:
                        out.append(edge("candidate", "method on this; a subclass may override it", hits[0], hits))
                        continue
                if len(chain) > 2:
                    out.append(self._attribute_call(chain, edge, f"method call on field 'this.{chain[1]}' of unknown type"))
                else:
                    out.append(edge("unresolved", "member of this is not a method defined on the class (field or inherited)"))
                continue
            if call["shadowed"]:
                out.append(edge("unresolved", f"'{head}' is a parameter or local variable") if len(chain) == 1
                           else self._attribute_call(chain, edge, f"method call on local value '{head}' of unknown type"))
                continue
            if len(chain) == 1:
                local = next((i for i, s in enumerate(syms) if s["parent"] == 0 and s["name"] == head and i), None)
                if local is not None:
                    out.append(edge("resolved", "same-module definition", fa.symbol_ids[local]))
                    continue
            if head in binds:
                out.append(self._resolve_js_import_call(fa, *binds[head], chain, edge))
                continue
            if head in JS_GLOBALS:
                out.append(edge("external", "JavaScript built-in or runtime global"))
                continue
            if len(chain) > 1:
                out.append(self._attribute_call(chain, edge, "member call on a value of unknown type"))
                continue
            out.append(edge("unresolved", "no static binding found"))
        return out

    def _resolve_js_import_call(self, fa, imp, bind, chain, edge):
        spec = imp["module"]
        if not spec.startswith("."):
            return edge("external", f"package '{spec}' is not in this snapshot")
        files = self._js_files(fa, spec)
        if files == "outside" or not files:
            return edge("unresolved", "import path does not match a file in this snapshot")
        if len(files) > 1:
            return edge("candidate", "several files match the import path")
        target = files[0]
        if bind["imported"] == "*":
            if len(chain) != 2:
                return edge("unresolved", "namespace member chain not statically supported")
            wanted = chain[1]
        elif bind["imported"] == "default":
            return edge("unresolved", "default exports are not tracked by the scanner")
        else:
            wanted = bind["imported"]
        sym = self._top_level(target, wanted)
        if sym is None:
            return edge("unresolved", f"'{wanted}' is not a top-level definition of {target.path}")
        if bind["imported"] != "*" and len(chain) == 2:
            hits = [target.symbol_ids[i] for i, s in enumerate(target.result["symbols"])
                    if s["name"] == chain[1] and s["parent"] is not None and target.symbol_ids[s["parent"]] == sym]
            return edge("resolved", "static method via named import", hits[0]) if hits else edge(
                "unresolved", "member of an imported value not statically supported")
        if len(chain) > 2:
            return edge("unresolved", "attribute chain not statically supported")
        return edge("resolved", "named import from a local module", sym)

    def _js_import_edges(self, fa: FileAnalysis) -> list[dict]:
        out = []
        for imp in fa.result["imports"]:
            spec = imp["module"]
            if not spec.startswith("."):
                out.append(self._edge(fa, "IMPORTS", imp, 0, spec, "external", "package import (not in snapshot)"))
                continue
            hits = self._js_files(fa, spec)
            if hits == "outside":
                out.append(self._edge(fa, "IMPORTS", imp, 0, spec, "unresolved", "path leaves the repository"))
                continue
            if len(hits) == 1:
                out.append(self._edge(fa, "IMPORTS", imp, 0, spec, "resolved", "relative path with documented extensions", target=hits[0].symbol_ids[0]))
            elif hits:
                out.append(self._edge(fa, "IMPORTS", imp, 0, spec, "candidate", "several files match", candidates=[h.symbol_ids[0] for h in hits]))
            else:
                out.append(self._edge(fa, "IMPORTS", imp, 0, spec, "unresolved", "no matching file in snapshot"))
        return out
