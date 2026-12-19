"""Evaluation lab (plan E01-E08): metrics, splits, leakage, reports."""

import copy
import math

import pytest

from codeatlas.eval.runner import (
    DatasetError,
    bootstrap_ci,
    builtin_datasets,
    check_labels,
    is_relevant,
    load_dataset,
    run_eval,
    save_report,
    split_fingerprint,
    summarise,
    validate_dataset,
)


def test_metric_oracle():
    m = summarise([1, 2, None, 11])
    assert m["recall@1"] == 0.25 and m["recall@5"] == 0.5 and m["recall@10"] == 0.5
    assert m["mrr"] == pytest.approx((1 + 0.5 + 1 / 11) / 4, abs=1e-4)
    assert m["ndcg@10"] == pytest.approx((1 + 1 / math.log2(3)) / 4, abs=1e-4)


def test_bootstrap_is_deterministic_and_brackets_the_mean():
    ranks = [1, 3, None, 2, 1, 5, None, 1]
    lo, hi = bootstrap_ci(ranks)
    assert (lo, hi) == bootstrap_ci(ranks)
    assert lo <= summarise(ranks)["mrr"] <= hi
    assert bootstrap_ci([]) == (0.0, 0.0)


def test_builtin_dataset_is_valid_and_split_by_family():
    assert "ledgerly-v1" in builtin_datasets()
    data = load_dataset("ledgerly-v1")
    validate_dataset(data)
    fp = split_fingerprint(data)
    assert fp["dev"]["count"] == 32 and fp["holdout"]["count"] == 10 and fp["unanswerable"]["count"] == 6
    assert split_fingerprint(data) == fp


def test_leakage_and_duplicates_are_detected():
    data = load_dataset("ledgerly-v1")
    dev = next(q for q in data["questions"] if q["family"] == "money")
    hold = next(q for q in data["questions"] if q["family"] == "reports")
    leaked = copy.deepcopy(data)
    next(q for q in leaked["questions"] if q["id"] == hold["id"])["question"] = dev["question"].upper() + "  "
    with pytest.raises(DatasetError, match="leakage"):
        validate_dataset(leaked)
    dup = copy.deepcopy(data)
    dup["questions"].append(dict(dup["questions"][0]))
    with pytest.raises(DatasetError, match="duplicate id"):
        validate_dataset(dup)
    bad = copy.deepcopy(data)
    bad["questions"][-1]["expected"] = [{"path": "x.py"}]
    with pytest.raises(DatasetError):
        validate_dataset(bad)


def test_labels_must_exist_in_the_snapshot(ledgerly_ws):
    ws, old, new = ledgerly_ws
    data = load_dataset("ledgerly-v1")
    assert check_labels(ws.conn, new["snapshot_id"], data) == []
    assert check_labels(ws.conn, old["snapshot_id"], data)  # older commit lacks later files
    with pytest.raises(DatasetError, match="labels"):
        run_eval(ws.conn, old["snapshot_id"], data, ["lexical"], answers=False)


def test_relevance_ignores_chunk_suffixes():
    exp = [{"path": "a.py", "symbol": "Store"}]
    assert is_relevant({"path": "a.py", "label": "Store (class header)"}, exp)
    assert is_relevant({"path": "a.py", "label": "Store (part 2)"}, exp)
    assert not is_relevant({"path": "b.py", "label": "Store"}, exp)


def test_full_run_writes_reports(tmp_path, ledgerly_ws):
    ws, _, new = ledgerly_ws
    rep = run_eval(ws.conn, new["snapshot_id"], load_dataset("ledgerly-v1"), ["lexical", "hybrid"])
    d = rep.to_dict()
    assert d["variants"]["hybrid"]["dev"]["recall@5"] >= 0.9
    assert d["variants"]["lexical"]["dev"]["mrr"] > 0.6
    assert d["graph"]["precision_resolved"] == 1.0
    assert d["answers"]["citation_validity"] == 1.0
    files = save_report(rep, tmp_path / "out")
    assert all(p.exists() for p in files.values())
    assert files["chart_mrr"].read_text().startswith("<svg")
    assert "| hybrid |" in files["markdown"].read_text()


def test_eval_runs_as_a_job(ledgerly_ws, tmp_path):
    ws, _, new = ledgerly_ws
    jid = ws.submit_eval(new["snapshot_id"], variants=["lexical"], out_dir=str(tmp_path / "e"))["job_id"]
    ws.run_jobs()
    assert ws.job(jid)["state"] == "succeeded"
    assert ws.latest_eval(new["snapshot_id"])["variants"]["lexical"]
