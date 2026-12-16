import json
import socket
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import evals
from app.config import Settings
from app.main import create_app
from app.topology.service_graph import analyze_topology

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from chaos import eval_runner as runner
from chaos import fixture_builder as fixtures


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for key, value in dict(LLM_API_KEY="test", LLM_BASE_URL="https://stub.invalid/v1",
                           TOKEN_BUDGET="24000", FAST_MODEL_COST_PER_1K=".01",
                           REASONING_MODEL_COST_PER_1K=".02", LANGFUSE_PUBLIC_KEY="").items():
        monkeypatch.setenv(key, value)
    connect = socket.socket.connect

    def loopback_only(sock, address):
        # asyncio on Windows builds its wakeup socket pair over loopback.
        assert address[0] in ("127.0.0.1", "::1")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    yield


def test_recordings():
    catalog = runner.scenarios()
    assert {p.stem for p in fixtures.FIXTURES.glob("*.json")} == set(fixtures.RICH)
    assert Counter(catalog[k].level for k in fixtures.RICH) == {"L1": 6, "L2": 9, "L3": 9}
    assert Counter(catalog[k].expected_root_cause_category for k in fixtures.RICH) == {
        "db": 4, "code_jvm": 3, "network_config": 3, "cache_mq": 5, "cascading": 9}
    for key in fixtures.RICH:
        data = json.loads((fixtures.FIXTURES / f"{key}.json").read_text(encoding="utf-8-sig"))
        fixtures.check(key, data)
        for sql in data["mysql"]:
            runner.validate_sql(sql)
        if key not in fixtures.ORIGINAL:
            assert len(data["logs"]) >= 2 and len(data["commits"]) >= 2
            assert len(data["metrics"]) >= 3
            for trace in data["traces"]:
                for parent, child in zip(trace["spans"], trace["spans"][1:]):
                    assert child["references"][0]["spanID"] == parent["spanID"]
        if key.startswith("l3"):
            graph = analyze_topology(data["traces"])
            assert graph.suspect_roots
            if key in fixtures.PROFILES:
                assert graph.suspect_roots[0] == fixtures.PROFILES[key][0].split()[-1]
                assert {"victim", "propagator", "suspect_root"} <= {n.role for n in graph.nodes}
    with pytest.raises(ValueError, match="leak"):
        fixtures.check(key, dict(data, scenario_id=key))


def run(path, *args, mode="llm-replay"):
    argv = ["eval_runner.py", "--mode", mode, "--output", str(path), "--compare-matrix", *args]
    with patch.object(sys, "argv", argv):
        runner.main()
    return json.loads(path.read_text(encoding="utf8"))


def test_matrix24(tmp_path, monkeypatch):
    path = tmp_path / "matrix.json"
    with patch("httpx.post") as post:
        report = run(path, "--suite", "rich24", mode="mock")
        post.assert_not_called()
    evals.EvalBenchmarkReport.model_validate(report)
    monkeypatch.setattr(evals, "REPORT", path)
    with TestClient(create_app(Settings(target_mode="mock", checkpoint_db=":memory:", artifact_dir=tmp_path))) as c:
        response = c.get("/api/v1/evals/latest")
        assert response.status_code == 200 and response.json() == report
    matrix = report["matrix_comparison"]
    assert {r["id"] for r in matrix["cases"]} == set(fixtures.RICH)
    assert matrix["storm"]["raw_alert_count"] == 108
    assert set(matrix["arms"]) == set(runner.ARMS)
    for family in ("single", "multi"):
        cold, warm = (matrix["arms"][family+"_"+phase] for phase in ("cold", "warm"))
        assert cold["memory_recall_rate"] == 0 < warm["memory_recall_rate"]
        for k in ("avg_steps", "avg_total_tokens"):
            assert 0 < warm[k] < .9*cold[k]
        for v in (cold, warm):
            assert v["avg_completion_tokens"] == 0 and v["avg_total_tokens"] == v["avg_prompt_tokens"]
            assert v["avg_cost_usd"] is v["total_cost_usd"] is None
            assert set(v["by_category"]) == set(runner.CATEGORIES)
            assert set(v["by_level"]) == set(runner.BASE)
    assert all(r[key]["steps"] and r[key]["trace_id"] for r in matrix["cases"] for key in runner.ARMS)


def reply(url, **kwargs):
    assert url == "https://stub.invalid/v1/chat/completions"
    system, user = kwargs["json"]["messages"]
    assert not any(key in user["content"] for key in (*fixtures.RICH, "expected_root_cause_category",
                   "expected_keywords", "injection_spec", "scenario_id"))
    schema = json.loads(system["content"].split("matching ", 1)[1])["title"]
    data = json.loads(user["content"])
    h = dict(id="H1", title="lock", category="db", priority=1, verification_plan="logs")
    action = dict(tool_name="fetch_container_logs", args={"container": data.get("service")})
    result = {
        "Prediction": dict(category="db", reason="latency"),
        "Plan": dict(hypotheses=[h], calls=[action]),
        "Delegation": dict(specialist="telemetry_agent", reason="logs"),
        "SpecialistAction": dict(hypothesis=h, **action),
        "Finding": dict(summary="slow query"),
        "Verdict": dict(verdict="sufficient", feedback="done"),
        "RCAReport": dict(status="confirmed", root_cause_category="db", root_cause_summary="lock",
                          confidence=.8, cited_evidence_ids=["E1"],
                          remediation=dict(title="review", command_or_runbook="review lock",
                                           risk_level="low", impact_scope="order", rollback_plan="reset")),
    }[schema]
    return httpx.Response(200, request=httpx.Request("POST", url), json={
        "choices": [{"message": {"content": json.dumps(result)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20}})


def test_metered_matrix_resume(tmp_path):
    path = tmp_path / "matrix.json"
    with patch("httpx.post", side_effect=reply) as post:
        complete = run(path, "--limit", "3")
        assert complete["llm_replay"]["total_tokens"] == post.call_count * 120 == 7200
    matrix = complete["matrix_comparison"]
    for key, arm in matrix["arms"].items():
        multi = key.startswith("multi")
        assert arm["avg_prompt_tokens"] == (500 if multi else 400)
        assert arm["avg_completion_tokens"] == (100 if multi else 80)
        assert arm["total_cost_usd"] == pytest.approx(3*120*(.08 if multi else .07)/1000)
        assert arm["memory_recall_rate"] == (100 if key.endswith("warm") else 0)
    with closing(sqlite3.connect(path.with_suffix(".sqlite"))) as db:
        for name in ("post_fix_verify", "memory_commit"):
            assert db.execute("SELECT COUNT(*) FROM spans WHERE name=?", (name,)).fetchone()[0] == 6
    progress = Path(str(path)+".progress.jsonl")
    # Simulate termination immediately after first durable checkpoint.
    original = runner.checkpoint

    def stop(file, content):
        original(file, content)
        if file == progress and content:
            raise KeyboardInterrupt

    with patch("httpx.post", side_effect=reply) as post:
        with patch.object(runner, "checkpoint", stop), pytest.raises(KeyboardInterrupt):
            run(path, "--limit", "3")
        assert post.call_count == 20
        first = json.loads(progress.read_text(encoding="utf8"))["row"]
        resumed = run(path, "--limit", "3", "--resume")
        assert post.call_count == 60
        assert resumed["llm_replay"]["total_tokens"] == complete["llm_replay"]["total_tokens"]
        assert resumed["matrix_comparison"]["cases"][0]["single_cold"] == first["single_cold"]
        for key in runner.ARMS:
            for k in ("avg_total_tokens", "total_cost_usd", "top1_accuracy", "memory_recall_rate"):
                assert resumed["matrix_comparison"]["arms"][key][k] == matrix["arms"][key][k]


def test_missing_usage_aborts_matrix(tmp_path):
    def missing(url, **kwargs):
        payload = reply(url, **kwargs).json()
        payload["usage"] = {"total_tokens": 120}
        return httpx.Response(200, request=httpx.Request("POST", url), json=payload)

    path = tmp_path / "invalid.json"
    with patch("httpx.post", side_effect=missing) as post, pytest.raises(SystemExit):
        run(path, "--limit", "1")
    assert post.call_count == 1 and not path.exists()


def test_limits_and_no_memory_after_failed_verification(tmp_path, monkeypatch):
    path = tmp_path / "only.json"
    with patch("httpx.post", side_effect=reply) as post:
        for option, value in [("--max-total-tokens", "1"), ("--max-cost-usd", ".000001")]:
            with pytest.raises(SystemExit):
                run(path, "--limit", "1", option, value)
        post.assert_not_called()
        monkeypatch.setenv("FAST_MODEL_COST_PER_1K", "0")
        with patch("app.mcp_server.client.MCPClient.post_fix_metrics", return_value={}):
            report = run(path, "--limit", "1", "--skip-baselines")
        assert post.call_count == 18 and "groups" not in report
        assert report["llm_replay"]["estimated_cost_usd"] is None
        for a in report["matrix_comparison"]["arms"].values():
            assert a["avg_cost_usd"] is a["total_cost_usd"] is None
            assert a["memory_recall_rate"] == 0
