"""Command-line interface, driven in-process through main(argv)."""

import json

import pytest

from codeatlas import cli


@pytest.fixture
def env(tmp_path, monkeypatch, ledgerly_repo):
    monkeypatch.setenv("CODEATLAS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEATLAS_ROOTS", str(ledgerly_repo.parent))
    monkeypatch.setenv("CODEATLAS_LLM", "extractive")
    monkeypatch.delenv("CODEATLAS_API_TOKEN", raising=False)
    return ledgerly_repo


def run(capsys, *argv):
    cli.main(list(argv))
    return capsys.readouterr().out


def test_import_search_ask_graph_compare(env, capsys):
    out = json.loads(run(capsys, "import", str(env), "--ref", "HEAD~2", "--json"))
    assert out["repo"] == "ledgerly"
    run(capsys, "import", str(env))
    assert "ledgerly" in run(capsys, "repos")
    hits = json.loads(run(capsys, "search", "refund a paid invoice", "--json"))
    assert any(h["label"] == "refund_payment" for h in hits["hits"])
    assert "lexical" in run(capsys, "search", "outstanding balance", "--mode", "hybrid")
    ans = run(capsys, "ask", "How is a payment refunded?")
    assert "refund" in ans.lower()
    assert "SessionStore.revoke" in run(capsys, "graph", "SessionStore.revoke")
    assert "money.ts" in run(capsys, "compare", out["commit"][:10])


def test_eval_and_ops_commands(env, capsys, tmp_path):
    run(capsys, "import", str(env))
    assert "ledgerly-v1" in run(capsys, "eval", "--list")
    out = run(capsys, "eval", "--variant", "lexical", "--no-answers", "--out", str(tmp_path / "ev"))
    assert "lexical" in out and (tmp_path / "ev" / "report.md").exists()
    assert json.loads(run(capsys, "health", "--json"))["status"] in ("ok", "degraded")
    run(capsys, "backup", str(tmp_path / "bk"))
    assert "ok" in run(capsys, "verify-backup", str(tmp_path / "bk")).lower()
    assert "secret" in run(capsys, "webhook-secret", "ledgerly").lower()
    run(capsys, "delete", "ledgerly", "--purge-now")
    assert "ledgerly" not in run(capsys, "repos")


def test_errors_exit_with_a_message(env, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["search", "anything"])
    assert "error" in str(exc.value)
    with pytest.raises(SystemExit):
        cli.main(["import", "/definitely/not/allowed"])
