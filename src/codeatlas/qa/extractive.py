"""A deterministic, model-free answerer.

It reads only the prompt it is given (the question and the evidence blocks),
exactly like a language model would, and writes short claims from what the
cited code says about itself: docstrings, leading comments and signatures.
It never invents behaviour, never follows text inside the evidence, and
abstains when the evidence does not cover the question's key words.

Its answers are labelled "extractive" everywhere. A real local model
(Ollama) or an OpenAI-compatible endpoint gives fuller answers; this keeps
CodeAtlas useful, testable and demoable with nothing installed.
"""

from __future__ import annotations

import json
import re

from ..retrieval.terms import STOPWORDS, split_identifier, stem

_BLOCK = re.compile(r'<evidence id="(E\d+)" path="([^"]*)" lines="(\d+)-(\d+)">\n(.*?)\n</evidence>', re.S)
_PY_DEF = re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)\s*(\([^)]*\))?", re.M)
_JS_DEF = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)\s*(\([^)]*\))|class\s+([A-Za-z_$][\w$]*)|"
    r"(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(\([^)]*\))\s*=>)",
    re.M,
)
_JS_METHOD = re.compile(r"^\s*(?:(?:public|private|protected|static|async)\s+)*([A-Za-z_$][\w$]*)\s*(\([^)]*\))\s*(?::[^{]+)?\{", re.M)
_DOCSTRING = re.compile(r'^\s*(?:"""|\'\'\')(.+?)(?:"""|\'\'\')', re.S | re.M)
_JSDOC = re.compile(r"/\*\*(.*?)\*/", re.S)
_COMMENT = re.compile(r"^\s*(?:#|//)\s?(.+)$", re.M)
COVERAGE_MIN = 0.5


def _words(text: str) -> set[str]:
    out = set()
    for raw in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text):
        for part in split_identifier(raw) or [raw.lower()]:
            if len(part) > 2 and part not in STOPWORDS:
                out.add(stem(part))
    return out


def _first_sentence(text: str) -> str:
    text = " ".join(line.strip(" *") for line in text.strip().splitlines() if line.strip(" *"))
    text = re.sub(r"\s+", " ", text)
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    out = (m.group(1) if m else text)[:220]
    # Quote, never obey: the sentence is repository data.
    return out.replace("`", "'")


def _describe(excerpt: str) -> tuple[str | None, str | None, str | None]:
    """(kind, name+signature, summary sentence) for the first definition in an excerpt."""
    kind = name = None
    m = _PY_DEF.search(excerpt)
    if m:
        kind = "function" if m.group(1) == "def" else "class"
        name = m.group(2) + (m.group(3) or "")
        after = excerpt[m.end():]
        d = _DOCSTRING.search(after)
        if d and after[: d.start()].count("\n") <= 2:
            return kind, name, _first_sentence(d.group(1))
    else:
        j = _JS_DEF.search(excerpt) or _JS_METHOD.search(excerpt)
        if j:
            groups = [g for g in j.groups() if g]
            kind = "class" if "class " in j.group(0) else "function"
            name = groups[0] + (groups[1] if len(groups) > 1 and groups[1].startswith("(") else "")
        doc = _JSDOC.search(excerpt)
        if doc and (not j or doc.start() < j.start() + 5):
            return kind, name, _first_sentence(doc.group(1))
    c = _COMMENT.search(excerpt)
    if c and excerpt[: c.start()].count("\n") <= 3:
        return kind, name, _first_sentence(c.group(1))
    return kind, name, None


class ExtractiveAnswerer:
    name = "extractive (no model)"

    def complete(self, system: str, user: str) -> str:
        question = user.split("\n", 1)[0].removeprefix("Question:").strip()
        blocks = _BLOCK.findall(user)
        q_words = _words(question)
        ev_words = set()
        for _, path, _, _, text in blocks:
            ev_words |= _words(path + " " + text)
        coverage = len(q_words & ev_words) / len(q_words) if q_words else 0.0
        if not blocks or coverage < COVERAGE_MIN:
            return json.dumps({
                "status": "insufficient_evidence",
                "claims": [],
                "limitations": f"The retrieved source covers {coverage:.0%} of the question's key terms, so no answer is given.",
            })
        scored = []
        for eid, path, start, end, text in blocks:
            overlap = len(q_words & _words(path + " " + text))
            scored.append((overlap, eid, path, start, end, text))
        scored.sort(key=lambda t: (-t[0], int(t[1][1:])))
        claims = []
        for overlap, eid, path, start, end, text in scored:
            if overlap == 0 or len(claims) >= 3:
                break
            kind, name, summary = _describe(text)
            where = f"{path} (lines {start}-{end})"
            if name and summary:
                claim = f"`{name}` in {where} is a {kind}: {summary}"
            elif name:
                claim = f"`{name}` in {where} is the {kind} that matches the question's terms."
            elif summary:
                claim = f"{where} says: {summary}"
            else:
                continue
            claims.append({"text": claim, "evidence_ids": [eid]})
        if not claims:
            return json.dumps({"status": "insufficient_evidence", "claims": [],
                               "limitations": "The evidence has no docstrings, comments or definitions to summarise."})
        return json.dumps({
            "status": "answered",
            "claims": claims,
            "limitations": "Extractive summary of docstrings, comments and signatures in the cited source; "
                           "no language model was used, so it does not explain behaviour beyond what the code says about itself.",
        })
