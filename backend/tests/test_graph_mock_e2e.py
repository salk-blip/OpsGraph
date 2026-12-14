import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.graph.builder import build_graph, initial_state
from app.llm.router import Router
from app.main import create_app
from app.schemas.events import SSEEvent
from app.schemas.state import AlertPayload

ALERT = AlertPayload(alert_id="ALT-2026-9031", title="Checkout timeout", service="order-service",
                     severity="P0", fired_at="2026-12-14T09:45:00Z")
CONFIG = {"configurable": {"thread_id": "inc-1"}, "recursion_limit": 80}
API = "/api/v1/incidents"


@pytest.fixture
def settings(tmp_path):
    return Settings(target_mode="mock", mock_scenario="l3_mq_cascade_noise",
                    artifact_dir=tmp_path / "raw", checkpoint_db=str(tmp_path / "checkpoints.db"))


def run(settings, router=None, **override):
    state = initial_state(ALERT, "inc-1", settings)
    state.update(override)
    return build_graph(settings, router=router).invoke(state, CONFIG)


def test_cascade(settings):
    state = run(settings)
    assert state["__interrupt__"]
    board = state["evidence_board"]
    assert board[0].key_metrics["reduction"] > .8
    assert board[-1].source_tool == "run_python_sandbox"
    assert "count=24" in board[-1].summary
    assert state["rca_report"].root_cause_category == "cascading"
    assert state["rca_report"].status == "confirmed"
    assert state["hypotheses"][0].status == "confirmed"
    assert len({r.call_hash for r in state["tool_history"]}) == 5
    assert state["token_used"] > 0


@pytest.mark.parametrize("override", [{"max_steps": 1}, {"token_budget": 1}, {"deadline_ts": 0}])
def test_budget(settings, override):
    state = run(settings, **override)
    assert state["critic_verdict"] == "budget_exceeded"
    assert state["rca_report"].status == "partial_degraded"
    assert not state["rca_report"].remediation


@pytest.mark.parametrize("failures", [1, 3])
def test_citations(settings, failures):
    router = Router(settings)
    script = router.script

    def fabricated(task, data):
        result = script(task, data)
        if task == "report" and data["correction_attempt"] < failures:
            result["cited_evidence_ids"].append("E999")
        return result

    router.script = fabricated
    state = run(settings, router)
    report = state["rca_report"]
    assert state["hallucination_retries"] == min(2, failures)
    assert set(report.cited_evidence_ids) == {e.id for e in state["evidence_board"]}
    assert report.status == ("confirmed" if failures == 1 else "partial_degraded")


def frames(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.endswith("\n\n")
    events = []
    for frame in response.text.strip().split("\n\n"):
        assert frame.startswith("data: ")
        item = SSEEvent.model_validate_json(frame[6:])
        assert item.event != "error", response.text[-500:]
        events.append(item)
    return events


@pytest.mark.parametrize("scenario,category,approved", [
    ("l3_mq_cascade_noise", "cascading", True),
    ("l2_mysql_slow_lock", "db", False),
    ("l1_order_npe", "code_jvm", True),
])
def test_http_restart(settings, scenario, category, approved):
    body = dict(**ALERT.model_dump(), thread_id="inc-1", scenario_id=scenario)
    with TestClient(create_app(settings)) as client:
        events = frames(client.post(API + "/analyze", json=body))
        assert events[-1].event == "interrupt_required"
        assert events[-1].payload["type"] == "remediation_approval"
        assert all(e.thread_id == "inc-1" for e in events)
        if category == "cascading":
            assert sum(e.payload.get("node") == "planner" for e in events) == 2
        report = next(e.payload for e in events if e.event == "rca_completed")
        assert report["root_cause_category"] == category
        log = next(e.payload for e in events if e.payload.get("drain_stats"))
        raw = client.get("/api/v1/artifacts/" + log["artifact_id"])
        assert len(raw.text.splitlines()) == 720
        assert client.get("/api/v1/artifacts/bad").status_code == 400
        assert client.get("/api/v1/artifacts/" + "0"*32).status_code == 404
        assert client.post(API + "/analyze", json=body).status_code == 409
        body["scenario_id"] = "../other"
        assert client.post(API + "/analyze", json=body).status_code == 422

    with TestClient(create_app(settings)) as client:
        path = API + "/inc-1/approve"
        decision = dict(approved=approved, comment="reviewed")
        final = frames(client.post(path, json=decision))[-1]
        assert final.event == "rca_completed"
        action = final.payload["remediation"]
        assert action["approval_status"] == ("approved" if approved else "rejected")
        assert not action["requires_approval"]
        assert client.post(path, json=decision).status_code == 409


def test_duplicate(settings):
    router = Router(settings)
    script = router.script

    def repeat(task, data):
        result = script(task, data)
        if task == "plan":
            result["calls"] = [result["calls"][0]] * 2
        return result

    router.script = repeat
    state = run(settings, router, max_steps=2)
    assert state["tool_history"][1].error == "Duplicate call blocked"


def test_model_routing(settings):
    settings.target_mode = "live"
    from pydantic import SecretStr
    settings.llm_api_key = SecretStr("test")
    with patch("app.llm.router.httpx.post") as post:
        router = Router(settings)
        for task, output, model in [("extract", {"summary": "ok"}, settings.fast_model),
                                    ("critic", {"verdict": "continue", "feedback": "ok"},
                                     settings.reasoning_model)]:
            post.return_value.json.return_value = {
                "choices": [{"message": {"content": json.dumps(output)}}], "usage": {"total_tokens": 10}}
            router.ask(task, {})
            assert post.call_args.kwargs["json"]["model"] == model
        assert router.used == 20

def test_auxiliary_routes(settings):
    with TestClient(create_app(settings)) as client:
        base = "/api/v1/chaos"
        assert client.post(base + "/inject", json={"scenario_id": "invalid"}).status_code == 422
        assert client.post(base + "/inject", json={"scenario_id": "l1_order_npe"}).is_success
        events = frames(client.post(API + "/analyze", json=ALERT.model_dump()))
        report = next(e.payload for e in events if e.event == "rca_completed")
        assert report["root_cause_category"] == "code_jvm"
        assert client.post(base + "/reset").json()["scenario_id"] is None
        assert client.get("/api/v1/evals/latest").status_code in (200, 404)
        response = client.options(API + "/analyze", headers={
            "Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
        assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_live_sandbox_dispatch(settings):
    from app.graph.nodes import Nodes
    from app.mcp_server.client import MCPClient
    from app.sandbox.docker_runner import Result
    from app.schemas.state import EvidenceItem

    settings.target_mode = "live"
    nodes = Nodes(MCPClient(settings), Router(settings))
    key = nodes.client.store.save("test")
    state = initial_state(ALERT, "inc-1", settings)
    state["evidence_board"] = [EvidenceItem(id="E1", source_tool="fetch_container_logs",
                                            summary="log", timestamp=ALERT.fired_at, artifact_id=key)]
    with patch("app.graph.nodes.run_python_sandbox", return_value=Result(0, "ok", attempts=1)) as runner:
        with pytest.raises(ValueError):
            nodes.sandbox(state, "print(1)", "0"*32)
        result = nodes.sandbox(state, "print(1)", key)
        assert result.stdout == "ok" and callable(runner.call_args.args[-1])
        runner.assert_called_once()
