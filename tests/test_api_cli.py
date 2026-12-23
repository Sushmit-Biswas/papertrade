"""API and CLI integration tests for PaperTrade Arena."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from papertrade.api import app
from papertrade.cli import main as cli_main

client = TestClient(app)


def _pass_report() -> dict[str, object]:
    return {
        "schema_version": "1.0.0",
        "metadata": {"strategy_name": "pass_regime_trend", "dataset_id": "pass_regime_dataset"},
        "verdict": "PASS",
        "realistic_metrics": {"ruin": False},
        "findings": [],
    }


def _fail_report() -> dict[str, object]:
    return {
        "schema_version": "1.0.0",
        "metadata": {"strategy_name": "leaky_neg_shift", "dataset_id": "equities_pit_sample"},
        "verdict": "FAIL",
        "realistic_metrics": {"ruin": False},
        "findings": [{"severity": "CRITICAL", "rule_id": "LOOKAHEAD_NEGATIVE_SHIFT"}],
    }


def test_api_health_graduate_and_session_lifecycle() -> None:
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"

    # Gate rejects FAIL report, admits PASS report
    g_fail = client.post("/api/graduate", json={"audit_report": _fail_report()})
    assert g_fail.status_code == 200
    assert g_fail.json()["admitted"] is False

    g_pass = client.post("/api/graduate", json={"audit_report": _pass_report()})
    assert g_pass.status_code == 200
    assert g_pass.json()["admitted"] is True

    # Creating session without report or override returns 400
    s_bad = client.post("/api/sessions", json={"n_ticks": 60})
    assert s_bad.status_code == 400

    # Creating session with FAIL report returns 403
    s_rej = client.post("/api/sessions", json={"audit_report": _fail_report(), "n_ticks": 60})
    assert s_rej.status_code == 403

    # Creating session with PASS report succeeds (201) and can be retrieved
    s_ok = client.post("/api/sessions", json={"audit_report": _pass_report(), "n_ticks": 80})
    assert s_ok.status_code == 201
    sid = s_ok.json()["session_id"]
    detail = client.get(f"/api/sessions/{sid}")
    assert detail.status_code == 200
    assert len(detail.json()["equity_curve"]) == 80


def test_cli_replay_and_quantcheck_gate(tmp_path: Path) -> None:
    pass_file = tmp_path / "pass.json"
    fail_file = tmp_path / "fail.json"
    out_json = tmp_path / "arena.json"
    out_md = tmp_path / "arena.md"
    pass_file.write_text(json.dumps(_pass_report()), encoding="utf-8")
    fail_file.write_text(json.dumps(_fail_report()), encoding="utf-8")

    # FAIL report rejected with exit code 2
    assert cli_main(["--audit-report", str(fail_file), "--ticks", "50"]) == 2

    # PASS report admitted and emits finite JSON + Markdown
    rc = cli_main(
        [
            "--audit-report",
            str(pass_file),
            "--seed",
            "42",
            "--ticks",
            "120",
            "--output-json",
            str(out_json),
            "--output-md",
            str(out_md),
        ]
    )
    assert rc == 0
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    json.dumps(payload, allow_nan=False)
    assert "# PaperTrade Arena L2 Replay Report" in out_md.read_text(encoding="utf-8")
