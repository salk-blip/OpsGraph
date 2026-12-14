from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from langgraph.types import Command

from app.config import Settings
from app.graph.builder import build_graph, initial_state
from app.graph.nodes import Nodes
from app.llm.router import Router
from app.main import create_app
from app.mcp_server.client import MCPClient
from app.memory.episodic_store import EpisodicMemoryStore
from app.schemas.events import SSEEvent
from app.schemas.state import AlertPayload, PostFixVerification, RCAReport

ALERT = AlertPayload(alert_id="A6", title="checkout latency spike", service="order-service",
                     fired_at="2026-12-14T12:00:00Z")
CONFIG = {"configurable": {"thread_id": "cold"}, "recursion_limit": 55}
APPROVE = Command(resume={"approved": True, "comment": "checked"})


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, target_mode="mock", mock_scenario="l3_mq_cascade_noise",
                    artifact_dir=tmp_path / "artifacts", checkpoint_db=str(tmp_path / "checkpoint.db"),
                    memory_db=tmp_path / "memory.db")


def frames(response):
    assert response.status_code == 200
    events = [SSEEvent.model_validate_json(frame[6:]) for frame in response.text.strip().split("\n\n")]
    assert all(e.event != "error" for e in events)
    return events


def test_recovered_persist_recall_and_delete(settings):
    settings.mock_scenario = "l1_order_npe"
    api = "/api/v1/incidents"
    memories = "/api/v1/memories"
    body = dict(**ALERT.model_dump(), scenario_id="l3_mq_cascade_noise")
    with TestClient(create_app(settings)) as client:
        cold = frames(client.post(api + "/analyze", json=dict(**body, thread_id="cold")))
        assert not client.get(memories).json()
        assert cold[-1].event == "interrupt_required"
    live = settings.model_copy(update={"target_mode": "live"})
    with TestClient(create_app(live)) as client:
        assert client.post(api + "/cold/approve", json={"approved": True}).status_code == 409
    with TestClient(create_app(settings)) as client:
        accepted = frames(client.post(api + "/cold/approve", json={"approved": True}))
        check = next(e.payload for e in accepted if e.event == "post_fix_verified")
        assert check["status"] == "recovered" and check["wait_seconds"] == 0
        assert check["before_p99_ms"] == 5000 and check["after_p99_ms"] == 110
        assert accepted[-1].event == "rca_completed"
        saved, = client.get(memories).json()
        assert saved["case_id"] == "cold" and saved["root_cause_category"] == "cascading"
        assert saved["top_log_templates"] and saved["verified_runbook"]
        assert "query_otel_traces" in saved["effective_tools"]
    with TestClient(create_app(settings)) as client:
        warm = frames(client.post(api + "/analyze", json=dict(**body, thread_id="warm")))
        recall = next(e.payload for e in warm if e.event == "memory_recalled")
        assert recall["count"] == 1 and recall["matches"][0]["case_id"] == "cold"
        hypotheses = next(e.payload["hypotheses"] for e in warm if e.event == "hypotheses_updated")
        assert hypotheses[0]["title"] == saved["root_cause_summary"]
        assert hypotheses[0]["status"] == "investigating"
        calls = [e.payload for e in warm if e.event == "tool_call"]
        assert [c["tool_name"] for c in calls] == ["fetch_container_logs", "query_otel_traces"]
        assert all(c["success"] for c in calls)
        assert warm[-1].event == "interrupt_required"
        assert warm[-1].step == 2 < cold[-1].step == 5
        rejected = frames(client.post(api + "/warm/approve", json={"approved": False}))
        assert not any(e.event == "post_fix_verified" for e in rejected)
        assert client.get(memories).json() == [saved]
        assert client.delete(memories + "/cold").is_success
        assert client.delete(memories + "/cold").status_code == 404
        assert client.get(memories).json() == []


@pytest.mark.parametrize("status,approved,verification", [
    ("partial_degraded", True, "recovered"), ("confirmed", False, "recovered"),
    ("confirmed", 1, "recovered"), ("confirmed", True, "pending"),
    ("confirmed", True, "unrecovered"), ("confirmed", True, "skipped"),
])
def test_commit_guard(settings, status, approved, verification):
    nodes = Nodes(MCPClient(settings), Router(settings))
    state = initial_state(ALERT, "cold", settings)
    state.update(rca_report=RCAReport(status=status, root_cause_category="db", root_cause_summary="lock",
                                     confidence=.8, cited_evidence_ids=[]),
                 approval_decision={"approved": approved},
                 post_fix_verification=PostFixVerification(status=verification))
    nodes.memory_commit_node(state)
    assert not nodes.memory.list_recent()


@pytest.mark.parametrize("second_recovers", [False, True])
def test_reinvestigation(settings, second_recovers):
    client = MCPClient(settings)
    healthy = client.fixture["post_fix_metrics"]
    client.fixture["post_fix_metrics"] = client.fixture["unrecovered_metrics"]
    router = Router(settings)
    graph = build_graph(settings, client=client, router=router)
    start = graph.invoke(initial_state(ALERT, "cold", settings), CONFIG)
    assert start["__interrupt__"]
    with patch.object(router, "ask", wraps=router.ask) as ask:
        second = graph.invoke(APPROVE, CONFIG)
    plan = next(c.args[1] for c in ask.call_args_list if c.args[0] == "plan")
    assert "4800" in plan["feedback"] and "0.05" in plan["feedback"]
    assert second["__interrupt__"] and second["approval_decision"] is None
    assert second["reverify_reentries"] == 1
    assert second["step_count"] > start["step_count"]
    assert all(r.success for r in second["tool_history"])
    store = EpisodicMemoryStore(settings.memory_db)
    assert not store.list_recent()
    if second_recovers:
        client.fixture["post_fix_metrics"] = healthy
    final = graph.invoke(APPROVE, CONFIG)
    assert not graph.get_state(CONFIG).next
    assert final["reverify_reentries"] == 1
    assert final["rca_report"].status == ("confirmed" if second_recovers else "partial_degraded")
    assert len(store.list_recent()) == int(second_recovers)


@pytest.mark.parametrize("p99,rate,recovered", [
    (500, .0099, True), (501, .001, False), (200, .01, False),
    (200, .001, True), (100, None, False), (float("nan"), 0, False),
])
def test_live_thresholds(settings, p99, rate, recovered):
    settings.target_mode = "live"
    settings.max_reverify_reentries = 0
    client = MCPClient(settings)
    nodes = Nodes(client, Router(settings))
    state = initial_state(ALERT, "cold", settings)
    state.update(initial_snapshot={"service": "gateway", "peak_p99_ms": 1000 if p99 != 200 else 250},
                 rca_report=RCAReport(status="confirmed", root_cause_category="db",
                                      root_cause_summary="lock", confidence=.8, cited_evidence_ids=[]))
    with patch("app.graph.nodes.emit"), patch("app.graph.nodes.time.sleep") as sleep, patch.object(
            client, "query_prometheus", side_effect=[[{"value": [1, p99]}], [{"value": [1, rate]}]]) as query:
        result = nodes.post_fix_verify_node(state)
    sleep.assert_called_once_with(30)
    assert query.call_count == 2
    assert result["post_fix_verification"].status == ("recovered" if recovered else "unrecovered")
    if not recovered:
        assert result["rca_report"].status == "partial_degraded"


def test_similarity(settings):
    from app.schemas.state import IncidentFingerprint

    store = EpisodicMemoryStore(settings.memory_db)
    for key in ["b", "a", "c"]:
        store.save(IncidentFingerprint(case_id=key, service="cart", alert_title="cart failed",
                   root_cause_category="db", root_cause_summary="lock",
                   top_log_templates=["lock <*>"], created_at=ALERT.fired_at))
    assert not EpisodicMemoryStore(settings.memory_db, "live").list_recent()
    assert not store.search("other", "cart failed", ["lock <*>"])
    assert not store.search("cart", "unrelated", [])
    matches = store.search("cart", "cart failed", ["lock <*>"])
    assert [m.case_id for m in matches] == ["a", "b"]
    assert matches[0].similarity_score == 1
    assert not store.search("cart", "cart failed", ["other"], min_score=.99)


def test_unscoped_memory_is_preserved_but_not_recalled(settings):
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(settings.memory_db)) as db, db:
        db.execute("CREATE TABLE memories(case_id TEXT PRIMARY KEY, fingerprint TEXT)")
        db.execute("INSERT INTO memories VALUES ('legacy', '{}')")
    assert not EpisodicMemoryStore(settings.memory_db, "live").list_recent()
    assert not EpisodicMemoryStore(settings.memory_db).list_recent()
    with closing(sqlite3.connect(settings.memory_db)) as db:
        assert db.execute("SELECT case_id FROM memories_unscoped").fetchone() == ("legacy",)
