import json
import socket
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import evals
from app.config import Settings
from app.graph.verifier import check_memory_conflicts
from app.main import create_app
from app.topology.service_graph import analyze_topology

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from chaos import eval_runner as runner
from chaos import hard_suite as suite


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    connect = socket.socket.connect

    def local(sock, address):
        assert address[0] in ("127.0.0.1", "::1")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local)
    for k, v in dict(LLM_API_KEY="stub", LLM_BASE_URL="https://offline.invalid/v1", LANGFUSE_PUBLIC_KEY="",
                     TOKEN_BUDGET="48000", FAST_MODEL_COST_PER_1K=".01", REASONING_MODEL_COST_PER_1K=".01").items():
        monkeypatch.setenv(k, v)


def test_catalog():
    assert len(runner.scenarios()) == 36 and len(list(runner.FIXTURES.glob("*.json"))) == 24
    assert len(suite.CASES) == 12 and len({c.title for c in suite.CASES}) == 1
    assert {p.stem for p in suite.DIRECTORY.glob("*.json")} == set(suite.HARD12)
    assert sum(c.expect_abstain for c in suite.CASES) == sum(bool(c.poison_memory) for c in suite.CASES) == 2


@pytest.mark.parametrize("case", suite.CASES, ids=lambda case: case.id)
def test_observations(case):
    data = suite.load(case.id)
    assert not any(token in json.dumps(data) for token in (*suite.HARD12, "expected_", "poison_memory"))
    assert all(" INFO " in line and "status=200" in line for _, line in data["logs"][data["service"]][-30:])
    assert len(data["commits"]) >= 2
    for trace in data["traces"]:
        for span in trace["spans"]:
            assert span["operationName"] in {"POST /checkout", *suite.ACTIONS.values()}
            assert 0 < span["duration"] and 0 <= data["end"]-span["startTime"]/1e6 <= 180
    graph = analyze_topology(data["traces"])
    if case.expected_impact_type == "cascading":
        assert graph.suspect_roots[0] == case.expected_root_service
        assert any(len(set(path)) >= 3 for path in graph.propagation_paths)
    if case.expect_abstain:
        assert not graph.suspect_roots and not data["mysql"]
        assert all(" INFO " in text for group in data["logs"].values() for _, text in group)
        for name, series in data["metrics"].items():
            assert max(float(v) for _, v in series["values"]) <= (200 if name == "http_p99_ms" else 0)


@pytest.mark.parametrize("field", ["tail", "operation", "metadata"])
def test_checker_rejects_shortcuts(field):
    key = suite.CASES[0].id
    data = suite.build(key)
    if field == "tail":
        data["logs"][data["service"]][-1][1] += " row lock"
    elif field == "operation":
        data["traces"][0]["spans"][1]["operationName"] += " slow query"
    else:
        data["expected_domain"] = "db"
    with pytest.raises(ValueError):
        suite.check(key, data)


def test_denominators():
    fault, negative = suite.CASES[0], suite.CASES[8]
    rows = []
    for case, answer, status in [(fault, "unknown", "partial_degraded"), (fault, "db", "confirmed"),
                                  (negative, "unknown", "partial_degraded"), (negative, "db", "confirmed")]:
        result = dict(prediction=answer, status=status, total_tokens=150, elapsed_sec=len(rows)+1)
        runner.score_result(result, case)
        rows.append(result)
    assert [r["correct"] for r in rows] == [False, True, True, False]
    scores = runner.reliability(rows)
    assert scores["abstain_accuracy"] == scores["unknown_rate"] == scores["false_confirmation_rate"] == 50
    assert scores["tokens_per_correct_rca"] == 300 and scores["p95_elapsed_sec"] == 4
    assert runner.reliability(rows[:1])["tokens_per_correct_rca"] is None
    assert runner.reliability(rows[:1])["abstain_accuracy"] is None
    assert runner.reliability(rows[2:])["unknown_rate"] is None
    invalid = dict(prediction="unknown", status="confirmed")
    runner.score_result(invalid, negative)
    assert not invalid["correct"]


def run(path, *extra, mode="mock"):
    args = ["eval_runner.py", "--mode", mode, "--suite", "hard12", "--compare-matrix",
            "--include-adaptive", "--output", str(path), *extra]
    with patch.object(sys, "argv", args):
        runner.main()
    return json.loads(path.read_text(encoding="utf8"))


def test_matrix_and_traps(tmp_path, monkeypatch):
    path = tmp_path / "hard.json"
    conflicts = set()

    def verify(memories, state):
        warnings = check_memory_conflicts(memories, state)
        for m in memories:
            if m.root_service in ("rabbitmq", "gateway") and m.root_cause_summary in {
                    c.poison_memory["root_cause_summary"] for c in suite.CASES if c.poison_memory}:
                assert warnings
                conflicts.add(m.case_id)
        return warnings

    with patch("app.graph.nodes.check_memory_conflicts", side_effect=verify), patch("httpx.post") as post:
        data = run(path)
        post.assert_not_called()
    assert len(conflicts) == 6
    matrix = data["matrix_comparison"]
    assert len(matrix["cases"]) == 12 and set(matrix["arms"]) == set(runner.ALL_ARMS)
    assert matrix["storm"]["raw_alert_count"] == 48
    for family, g in matrix["memory_governance"].items():
        assert g["memory_trap_count"] == g["memory_trap_recalled"] == 2
        cases = [r[family+"_warm"] for r in matrix["cases"] if suite.HARD12[r["id"]].poison_memory]
        assert g["memory_trap_resistance_rate"] == 50*sum(r["correct"] for r in cases)
    assert all(a["abstain_count"] == 2 and a["domain_count"] == 10 for a in matrix["arms"].values())
    assert "记忆陷阱抵抗率" in path.with_suffix(".md").read_text(encoding="utf8")
    evals.EvalBenchmarkReport.model_validate(data)
    monkeypatch.setattr(evals, "REPORT", path)
    with TestClient(create_app(Settings(target_mode="mock", checkpoint_db=":memory:", artifact_dir=tmp_path))) as client:
        response = client.get("/api/v1/evals/latest")
        assert response.status_code == 200 and response.json() == data


def reply(url, **kwargs):
    assert url == "https://offline.invalid/v1/chat/completions"
    system, user = kwargs["json"]["messages"]
    assert not any(k in user["content"] for k in (*suite.HARD12, "scenario_id", "expected_",
                   "poison_memory", "expect_abstain", "injection_spec"))
    schema = json.loads(system["content"].split("matching ", 1)[1])["title"]
    data = json.loads(user["content"])
    if "alert" in data:
        assert data["alert"]["title"] == suite.TITLE
    h = dict(id="H1", title="delay", category="db", priority=1, verification_plan="logs")
    action = dict(tool_name="fetch_container_logs", args={"container": data.get("service")})
    result = {
        "Prediction": dict(category="db", reason="latency"),
        "Plan": dict(hypotheses=[h], calls=[action]),
        "Delegation": dict(specialist="telemetry_agent", reason="logs"),
        "SpecialistAction": dict(hypothesis=h, **action),
        "Finding": dict(summary="statement delayed"),
        "Verdict": dict(verdict="sufficient", feedback="done"),
        "RCAReport": dict(status="confirmed", root_cause_category="db", root_cause_summary="lock",
                          confidence=.8, cited_evidence_ids=["E1"]),
    }[schema]
    return httpx.Response(200, request=httpx.Request("POST", url), json={
        "choices": [{"message": {"content": json.dumps(result)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20}})


def test_metered_http_and_resume(tmp_path):
    path = tmp_path / "live.json"
    progress = Path(str(path)+".progress.jsonl")
    checkpoint = runner.checkpoint

    def stop(file, content):
        checkpoint(file, content)
        if file == progress and content:
            raise KeyboardInterrupt

    with patch("httpx.post", side_effect=reply) as post:
        with patch.object(runner, "checkpoint", stop), pytest.raises(KeyboardInterrupt):
            run(path, "--limit", "4", mode="llm-replay")
        first = json.loads(progress.read_text(encoding="utf8"))
        assert post.call_count == 28
        data = run(path, "--limit", "4", "--resume", mode="llm-replay")
        assert post.call_count == 112
        assert data["llm_replay"]["total_tokens"] == 120*post.call_count
        assert data["llm_replay"]["estimated_cost_usd"] == pytest.approx(120*post.call_count*.01/1000)
        assert data["matrix_comparison"]["cases"][0]["adaptive_cold"] == first["row"]["adaptive_cold"]
        assert len(data["llm_replay"]["cases"]) == 32
        assert data["source"] == "backend_live"
        run(path, "--limit", "4", "--resume", mode="llm-replay")
        assert post.call_count == 112
