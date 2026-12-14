import json
import sqlite3
import sys
from pathlib import Path
from contextlib import closing
from unittest.mock import patch

import httpx
import pytest

from app.api.evals import EvalBenchmarkReport
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from chaos import eval_runner as runner


def invoke(tmp_path, monkeypatch, mode, *extra):
    output = tmp_path / "eval_report.json"
    monkeypatch.setattr(sys, "argv", ["eval_runner.py", "--mode", mode, "--limit", "3",
                                    "--output", str(output), *extra])
    runner.main()
    data = json.loads(output.read_text(encoding="utf8"))
    EvalBenchmarkReport.model_validate(data)
    return data


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test")
    monkeypatch.setenv("LLM_BASE_URL", "https://stub.invalid/v1")
    monkeypatch.setenv("FAST_MODEL", "fast-test")
    monkeypatch.setenv("REASONING_MODEL", "reason-test")
    monkeypatch.setenv("FAST_MODEL_COST_PER_1K", "0.01")
    monkeypatch.setenv("REASONING_MODEL_COST_PER_1K", "0.02")
    monkeypatch.setenv("TOKEN_BUDGET", "24000")
    with patch("httpx.post", side_effect=AssertionError("unexpected HTTP")) as post:
        yield post


def test_compare_memory(tmp_path, monkeypatch, offline):
    report = invoke(tmp_path, monkeypatch, "mock", "--compare-memory")
    offline.assert_not_called()
    metrics = report["memory_comparison"]
    assert metrics["recall_hits"] == 3
    assert metrics["cold"]["top1_accuracy"] == metrics["warm"]["top1_accuracy"] == 100
    assert all(0 < c["warm"]["steps"] < c["cold"]["steps"] for c in metrics["cases"])
    for key, value in metrics["reduction_pct"].items():
        assert value == pytest.approx(100*(1 - metrics["warm"][key]/metrics["cold"][key]))
    assert metrics["reduction_pct"]["input_tokens"] > 0
    assert "Warm Memory" in (tmp_path / "eval_report.md").read_text(encoding="utf8")


def reply(url, **kwargs):
    assert url == "https://stub.invalid/v1/chat/completions"
    body = kwargs["json"]
    assert 0 < body["max_tokens"] <= 1024
    system, user = body["messages"]
    assert not any(k in user["content"] for k in
                   (*runner.BASE.values(), "expected_root_cause_category", "expected_keywords", "injection_spec"))
    schema = json.loads(system["content"].split("matching ", 1)[1])["title"]
    data = json.loads(user["content"])
    choices = {
        "Prediction": dict(category="unknown", reason="need more"),
        "Plan": dict(hypotheses=[dict(id="H1", title="lock", category="db",
                                      priority=1, verification_plan="logs")],
                     calls=[dict(tool_name="fetch_container_logs",
                                 args={"container": data.get("service")})]),
        "Finding": dict(summary="slow query"),
        "Verdict": dict(verdict="sufficient", feedback="done"),
        "RCAReport": dict(status="confirmed", root_cause_category="db", root_cause_summary="lock",
                          confidence=.8, cited_evidence_ids=["E1"]),
    }
    payload = dict(choices=[dict(message=dict(content=json.dumps(choices[schema])))],
                   usage=dict(prompt_tokens=100, completion_tokens=20, total_tokens=120))
    return httpx.Response(200, json=payload, request=httpx.Request("POST", url))


def test_metered_blind_replay(tmp_path, monkeypatch, offline):
    offline.side_effect = reply
    report = invoke(tmp_path, monkeypatch, "llm-replay")
    assert report["source"] == "backend_live"
    assert report["groups"][-1]["top1_accuracy"] == 33.33
    live = report["llm_replay"]
    assert len(live["cases"]) == 9
    assert live["total_tokens"] == offline.call_count * 120 == 2520
    assert live["estimated_cost_usd"] == pytest.approx(3 * (120*.01 + 720*.02)/1000)
    assert all(r["prompt_tokens"] == 100*r["calls"] for r in live["cases"])
    with closing(sqlite3.connect(tmp_path / "eval_report.sqlite")) as db:
        assert db.execute("SELECT count(*) FROM traces").fetchone()[0] == 9
    bad = (tmp_path / "badcases.md").read_text(encoding="utf8")
    assert "l1_order_npe · OpsGraph V2" in bad
    assert "l2_mysql_slow_lock · OpsGraph V2" not in bad


def test_budget_stops_before_http(tmp_path, monkeypatch, offline):
    with pytest.raises(SystemExit):
        invoke(tmp_path, monkeypatch, "llm-replay", "--max-total-tokens", "1")
    offline.assert_not_called()


def test_missing_usage_stops_without_fake_metrics(tmp_path, monkeypatch, offline):
    def missing(*args, **kwargs):
        response = reply(*args, **kwargs)
        return httpx.Response(200, json={"choices": response.json()["choices"]}, request=response.request)

    offline.side_effect = missing
    with pytest.raises(SystemExit):
        invoke(tmp_path, monkeypatch, "llm-replay")
    assert offline.call_count == 1
    assert not (tmp_path / "eval_report.json").exists()



def test_cost_limit_blocks_paid_call(tmp_path, monkeypatch, offline):
    with pytest.raises(SystemExit):
        invoke(tmp_path, monkeypatch, "llm-replay", "--max-cost-usd", "0.00001")
    offline.assert_not_called()
