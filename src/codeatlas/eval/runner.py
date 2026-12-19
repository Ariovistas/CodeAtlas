"""Evaluation lab (plan E01-E08, T040-T046).

Runs a labelled question set against an indexed snapshot and reports retrieval
quality per search variant, call-graph precision and coverage, citation validity
and abstention. Everything is deterministic: bootstrap intervals use a fixed seed,
and the dataset split is fingerprinted so a report can't silently mix splits.

Ground rules the runner enforces:
  * holdout families are reported separately and never used to pick a variant;
  * a question may not appear (normalised) in both splits;
  * a dataset whose labels point at files missing from the snapshot is rejected.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sqlite3
import time
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from ..qa.answer import answer_question
from ..qa.extractive import ExtractiveAnswerer
from ..retrieval.search import SearchOptions, search_detailed

EVAL_VERSION = "eval-1"
KS = (1, 5, 10)
BOOTSTRAP_SEED = 1234
BOOTSTRAP_ROUNDS = 1000

VARIANTS: dict[str, SearchOptions] = {
    "exact": SearchOptions(mode="exact"),
    "lexical": SearchOptions(mode="lexical"),
    "dense": SearchOptions(mode="dense"),
    "hybrid": SearchOptions(mode="hybrid"),
    "hybrid+rerank": SearchOptions(mode="hybrid", rerank=True),
    "hybrid+graph": SearchOptions(mode="hybrid", graph=True),
    "hybrid+graph+rerank": SearchOptions(mode="hybrid", graph=True, rerank=True),
}


class DatasetError(ValueError):
    pass


# ---------------------------------------------------------------- dataset

def builtin_datasets() -> list[str]:
    folder = resources.files("codeatlas.eval") / "datasets"
    return sorted(p.name.removesuffix(".json") for p in folder.iterdir() if p.name.endswith(".json"))


def load_dataset(name_or_path: str) -> dict:
    p = Path(name_or_path)
    if p.suffix == ".json" and p.exists():
        data = json.loads(p.read_text(encoding="utf-8"))
    else:
        if name_or_path not in builtin_datasets():
            raise DatasetError(f"unknown dataset {name_or_path!r}")
        data = json.loads((resources.files("codeatlas.eval") / "datasets" / f"{name_or_path}.json").read_text(encoding="utf-8"))
    validate_dataset(data)
    return data


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def split_of(data: dict, q: dict) -> str:
    if q["family"] == "unanswerable":
        return "unanswerable"
    return "holdout" if q["family"] in data.get("holdout_families", []) else "dev"


def validate_dataset(data: dict) -> None:
    ids, seen_text = set(), {}
    for q in data.get("questions", []):
        for key in ("id", "family", "question", "expected"):
            if key not in q:
                raise DatasetError(f"question missing {key!r}")
        if q["id"] in ids:
            raise DatasetError(f"duplicate id {q['id']}")
        ids.add(q["id"])
        if q["family"] != "unanswerable" and not q["expected"]:
            raise DatasetError(f"{q['id']} has no expected source")
        if q["family"] == "unanswerable" and q["expected"]:
            raise DatasetError(f"{q['id']} is unanswerable but lists expected sources")
        key = _norm(q["question"])
        split = split_of(data, q)
        if key in seen_text and seen_text[key][1] != split:
            raise DatasetError(f"leakage: {q['id']} repeats {seen_text[key][0]} across splits")
        if key in seen_text:
            raise DatasetError(f"duplicate question text in {q['id']} and {seen_text[key][0]}")
        seen_text[key] = (q["id"], split)
    if not ids:
        raise DatasetError("dataset has no questions")


def split_fingerprint(data: dict) -> dict:
    out = {}
    for split in ("dev", "holdout", "unanswerable"):
        members = sorted(q["id"] for q in data["questions"] if split_of(data, q) == split)
        out[split] = {"count": len(members), "sha256": hashlib.sha256(",".join(members).encode()).hexdigest()[:16]}
    return out


def check_labels(conn: sqlite3.Connection, snapshot_id: int, data: dict) -> list[str]:
    """Labels must name files (and symbols) that exist in the snapshot being scored."""
    paths = {r[0] for r in conn.execute("SELECT path FROM files WHERE snapshot_id=?", (snapshot_id,))}
    symbols = {(r[0], r[1]) for r in conn.execute(
        "SELECT f.path, s.qualname FROM symbols s JOIN files f USING (file_id) WHERE s.snapshot_id=?", (snapshot_id,))}
    problems = []
    for q in data["questions"]:
        for e in q["expected"]:
            if e["path"] not in paths:
                problems.append(f"{q['id']}: {e['path']} is not in the snapshot")
            elif e.get("symbol") and (e["path"], e["symbol"]) not in symbols:
                problems.append(f"{q['id']}: {e['symbol']} is not defined in {e['path']}")
    return problems


# ---------------------------------------------------------------- metrics

def _base_label(label: str) -> str:
    return re.sub(r" \((class header|part \d+)\)$", "", label)


def is_relevant(hit: dict, expected: list[dict]) -> bool:
    for e in expected:
        if hit["path"] != e["path"]:
            continue
        if not e.get("symbol") or _base_label(hit["label"]) == e["symbol"]:
            return True
    return False


def first_relevant_rank(hits: list[dict], expected: list[dict]) -> int | None:
    for i, h in enumerate(hits, 1):
        if is_relevant(h, expected):
            return i
    return None


def summarise(ranks: list[int | None]) -> dict:
    n = len(ranks) or 1
    out = {f"recall@{k}": sum(1 for r in ranks if r is not None and r <= k) / n for k in KS}
    out["mrr"] = sum(1 / r for r in ranks if r is not None) / n
    # Binary relevance, one ideal hit: nDCG@10 = 1/log2(rank+1) when found in the top 10.
    out["ndcg@10"] = sum(1 / math.log2(r + 1) for r in ranks if r is not None and r <= 10) / n
    return {k: round(v, 4) for k, v in out.items()}


def bootstrap_ci(ranks: list[int | None], metric: str = "mrr", rounds: int = BOOTSTRAP_ROUNDS,
                 seed: int = BOOTSTRAP_SEED) -> tuple[float, float]:
    if not ranks:
        return (0.0, 0.0)
    rng = random.Random(seed)
    vals = []
    for _ in range(rounds):
        sample = [ranks[rng.randrange(len(ranks))] for _ in ranks]
        vals.append(summarise(sample)[metric])
    vals.sort()
    return (round(vals[int(0.025 * rounds)], 4), round(vals[int(0.975 * rounds) - 1], 4))


def graph_quality(conn: sqlite3.Connection, snapshot_id: int, truth: list[dict]) -> dict:
    """Precision of resolved CALLS edges leaving the labelled callers, and coverage of the
    labelled calls by resolved or candidate edges."""
    truth_pairs = {(t["src"], t["dst"]) for t in truth}
    sources = {s for s, _ in truth_pairs}
    rows = conn.execute(
        """SELECT s.qualname AS src, t.qualname AS dst, e.status FROM edges e
           JOIN symbols s ON s.symbol_id = e.src_symbol_id
           JOIN symbols t ON t.symbol_id = e.target_symbol_id
           WHERE e.snapshot_id=? AND e.edge_type='CALLS' AND e.status IN ('resolved','candidate')""",
        (snapshot_id,),
    ).fetchall()
    resolved = {(r["src"], r["dst"]) for r in rows if r["status"] == "resolved" and r["src"] in sources}
    found = {(r["src"], r["dst"]) for r in rows if r["src"] in sources}
    correct = resolved & truth_pairs
    missed = sorted(truth_pairs - found)
    return {
        "labelled_calls": len(truth_pairs),
        "resolved_edges_checked": len(resolved),
        "precision_resolved": round(len(correct) / len(resolved), 4) if resolved else None,
        "coverage_resolved": round(len(correct) / len(truth_pairs), 4) if truth_pairs else None,
        "coverage_any": round(len(found & truth_pairs) / len(truth_pairs), 4) if truth_pairs else None,
        "wrong_resolved": sorted(f"{a} -> {b}" for a, b in resolved - truth_pairs),
        "missed": [f"{a} -> {b}" for a, b in missed],
    }


# ---------------------------------------------------------------- runner

@dataclass
class EvalReport:
    dataset: str
    snapshot_id: int
    commit: str
    eval_version: str = EVAL_VERSION
    splits: dict = field(default_factory=dict)
    variants: dict = field(default_factory=dict)
    graph: dict = field(default_factory=dict)
    answers: dict = field(default_factory=dict)
    per_question: list = field(default_factory=list)
    elapsed_s: float = 0.0

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def run_eval(conn: sqlite3.Connection, snapshot_id: int, data: dict, variants: list[str] | None = None,
             limit: int = 10, answers: bool = True, progress=None) -> EvalReport:
    t0 = time.monotonic()
    problems = check_labels(conn, snapshot_id, data)
    if problems:
        raise DatasetError("labels do not match this snapshot: " + "; ".join(problems[:5]))
    commit = conn.execute("SELECT commit_oid FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()[0]
    report = EvalReport(dataset=data.get("name", "custom"), snapshot_id=snapshot_id, commit=commit)
    report.splits = split_fingerprint(data)
    names = variants or list(VARIANTS)
    answerable = [q for q in data["questions"] if q["family"] != "unanswerable"]
    per_q = {q["id"]: {"id": q["id"], "family": q["family"], "split": split_of(data, q), "ranks": {}} for q in data["questions"]}

    for vi, name in enumerate(names):
        if name not in VARIANTS:
            raise DatasetError(f"unknown variant {name!r}")
        opts = VARIANTS[name]
        ranks: dict[str, list] = {"dev": [], "holdout": [], "all": []}
        latencies = []
        for q in answerable:
            s0 = time.monotonic()
            hits = [h.to_dict() if hasattr(h, "to_dict") else h for h in search_detailed(conn, snapshot_id, q["question"], limit, opts)["hits"]]
            latencies.append((time.monotonic() - s0) * 1000)
            r = first_relevant_rank(hits, q["expected"])
            per_q[q["id"]]["ranks"][name] = r
            ranks[split_of(data, q)].append(r)
            ranks["all"].append(r)
        latencies.sort()
        report.variants[name] = {
            split: {**summarise(rs), "n": len(rs), "mrr_ci95": list(bootstrap_ci(rs))} for split, rs in ranks.items()
        }
        report.variants[name]["latency_ms"] = {
            "p50": round(latencies[len(latencies) // 2], 2),
            "p95": round(latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))], 2),
        }
        if progress:
            progress(f"scoring {name}", (vi + 1) / (len(names) + 2))

    report.graph = graph_quality(conn, snapshot_id, data.get("graph_truth", {}).get("edges", []))

    if answers:
        llm = ExtractiveAnswerer()
        stats = {"answerable": 0, "answered": 0, "unanswerable": 0, "abstained": 0, "citations": 0, "citations_valid": 0}
        for q in data["questions"]:
            res = answer_question(conn, snapshot_id, q["question"], llm)
            answered = res["status"] == "answered"
            if q["family"] == "unanswerable":
                stats["unanswerable"] += 1
                stats["abstained"] += 0 if answered else 1
            else:
                stats["answerable"] += 1
                stats["answered"] += 1 if answered else 0
            cited = {i for c in res.get("claims", []) for i in c["evidence_ids"]}
            for ev in res.get("evidence", []):
                if ev["id"] in cited:
                    stats["citations"] += 1
                    stats["citations_valid"] += 1 if ev.get("verified") else 0
            per_q[q["id"]]["answer_status"] = res["status"]
        stats["abstention_rate_unanswerable"] = round(stats["abstained"] / stats["unanswerable"], 4) if stats["unanswerable"] else None
        stats["answer_rate_answerable"] = round(stats["answered"] / stats["answerable"], 4) if stats["answerable"] else None
        stats["citation_validity"] = round(stats["citations_valid"] / stats["citations"], 4) if stats["citations"] else None
        stats["answerer"] = llm.name
        report.answers = stats
        if progress:
            progress("scoring answers", 1.0)

    report.per_question = list(per_q.values())
    report.elapsed_s = round(time.monotonic() - t0, 2)
    return report


# ---------------------------------------------------------------- output

def to_markdown(rep: dict) -> str:
    lines = [f"# Evaluation: {rep['dataset']}", "",
             f"Snapshot {rep['snapshot_id']} at commit `{rep['commit'][:12]}`, {rep['eval_version']}.", "",
             "| Variant | Split | n | R@1 | R@5 | R@10 | MRR (95% CI) | nDCG@10 |", "|---|---|---|---|---|---|---|---|"]
    for name, v in rep["variants"].items():
        for split in ("dev", "holdout"):
            m = v[split]
            ci = m["mrr_ci95"]
            lines.append(f"| {name} | {split} | {m['n']} | {m['recall@1']:.2f} | {m['recall@5']:.2f} | {m['recall@10']:.2f} | "
                         f"{m['mrr']:.2f} ({ci[0]:.2f}-{ci[1]:.2f}) | {m['ndcg@10']:.2f} |")
    g = rep["graph"]
    lines += ["", "## Call graph", "",
              f"- Labelled calls: {g['labelled_calls']}",
              f"- Precision of resolved edges: {g['precision_resolved']}",
              f"- Coverage by resolved edges: {g['coverage_resolved']}; by resolved or candidate: {g['coverage_any']}"]
    if g["missed"]:
        lines.append("- Missed: " + ", ".join(f"`{m}`" for m in g["missed"]))
    if rep.get("answers"):
        a = rep["answers"]
        lines += ["", f"## Answers ({a['answerer']})", "",
                  f"- Answered {a['answered']} of {a['answerable']} answerable questions",
                  f"- Abstained on {a['abstained']} of {a['unanswerable']} unanswerable questions",
                  f"- Citation validity: {a['citation_validity']}"]
    lines += ["", "Split fingerprints: " + ", ".join(f"{k} {v['count']} ({v['sha256']})" for k, v in rep["splits"].items())]
    return "\n".join(lines) + "\n"


def bar_chart_svg(rep: dict, metric: str = "mrr", split: str = "dev", title: str | None = None) -> str:
    """A small self-contained SVG bar chart (no plotting library needed)."""
    names = list(rep["variants"])
    vals = [rep["variants"][n][split][metric] for n in names]
    w, row, left = 640, 34, 190
    h = 60 + row * len(names)
    title = title or f"{metric.upper()} by search variant ({split} split)"
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" font-family="system-ui, sans-serif" font-size="13">',
           '<rect width="100%" height="100%" fill="#ffffff"/>',
           f'<text x="16" y="26" font-size="15" font-weight="600" fill="#1f2933">{title}</text>']
    for i, (n, v) in enumerate(zip(names, vals)):
        y = 44 + i * row
        bw = (w - left - 70) * v
        out.append(f'<text x="{left - 10}" y="{y + 17}" text-anchor="end" fill="#3e4c59">{n}</text>')
        out.append(f'<rect x="{left}" y="{y + 4}" width="{w - left - 70}" height="18" rx="3" fill="#eef2f6"/>')
        out.append(f'<rect x="{left}" y="{y + 4}" width="{bw:.1f}" height="18" rx="3" fill="#2f6fde"/>')
        out.append(f'<text x="{left + bw + 6:.1f}" y="{y + 18}" fill="#1f2933">{v:.2f}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def save_report(rep: EvalReport, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    d = rep.to_dict()
    files = {
        "json": out_dir / "report.json",
        "markdown": out_dir / "report.md",
        "chart_mrr": out_dir / "mrr-by-variant.svg",
        "chart_recall5": out_dir / "recall5-by-variant.svg",
    }
    files["json"].write_text(json.dumps(d, indent=1), encoding="utf-8")
    files["markdown"].write_text(to_markdown(d), encoding="utf-8")
    files["chart_mrr"].write_text(bar_chart_svg(d, "mrr"), encoding="utf-8")
    files["chart_recall5"].write_text(bar_chart_svg(d, "recall@5", title="Recall@5 by search variant (dev split)"), encoding="utf-8")
    return files
