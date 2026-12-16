import json
import sys
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from langgraph.types import Command

from app.config import Settings
from app.graph.builder import build_graph, initial_state
from app.graph.multi_agent import ALLOWED_TOOLS
from app.graph.nodes import Nodes, select_execution_route
from app.graph.verifier import check_memory_conflicts
from app.llm.router import Router
from app.main import create_app
from app.mcp_server.client import MCPClient
from app.memory.episodic_store import EpisodicMemoryStore
from app.schemas.state import (AlertPayload, EvidenceItem, IncidentFingerprint, PostFixVerification,
                               RCAReport, ServiceNode, TopologyAnalysis)

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from chaos import eval_runner as runner

ALERT = AlertPayload(alert_id="a", service="order", title="High checkout latency",
                     fired_at="2026-12-14T09:45:00Z")
CFG = {"configurable": {"thread_id": "adaptive"}, "recursion_limit": 80}


@pytest.fixture(autouse=True)
def settings(tmp_path):
    with patch("httpx.post", side_effect=AssertionError("offline only")) as post:
        yield Settings(_env_file=None, target_mode="mock", graph_mode="adaptive", langfuse_public_key="",
                       artifact_dir=tmp_path / "raw", memory_db=tmp_path / "mem.db",
                       checkpoint_db=str(tmp_path / "graph.db"), trace_db=tmp_path / "trace.db")
        post.assert_not_called()


def memory(key="old", **values):
    return IncidentFingerprint.model_validate(dict(case_id=key, service=ALERT.service, alert_title=ALERT.title,
        root_cause_category="db", root_cause_summary="legacy diagnosis", created_at=ALERT.fired_at) | values)


def test_route_signals():
    s = dict(graph_mode="adaptive", alert=ALERT, correlated_alerts=[ALERT, ALERT])
    assert select_execution_route(s)[0] == "single"
    s["correlated_alerts"][1] = ALERT.model_copy(update={"service": "edge"})
    assert select_execution_route(s)[0] == "multi_agent"
    s["correlated_alerts"] = []
    s["topology"] = TopologyAnalysis(propagation_paths=[["a", "b", "a"]])
    assert select_execution_route(s)[0] == "single"
    s["topology"].propagation_paths = [["a", "b", "c"]]
    assert select_execution_route(s)[0] == "multi_agent"
    s["topology"] = TopologyAnalysis(nodes=[ServiceNode(service=r, role=r)
                                     for r in ("suspect_root", "propagator", "victim")])
    assert select_execution_route(s)[0] == "multi_agent"
    for mode in ("single", "multi_agent"):
        assert select_execution_route(dict(s, graph_mode=mode))[0] == mode


def frames(response):
    assert response.status_code == 200
    return [json.loads(line[6:]) for line in response.text.strip().split("\n\n")]


@pytest.mark.parametrize("scenario,mode", [("l1_order_npe", "single"), ("l2_mysql_slow_lock", "single"),
                                           ("l3_mq_cascade_noise", "multi_agent")])
def test_restart_permissions_and_traces(settings, scenario, mode):
    settings.graph_mode = "single"
    body = dict(**ALERT.model_dump(), graph_mode="adaptive", scenario_id=scenario, thread_id="adaptive")
    with TestClient(create_app(settings)) as client:
        events = frames(client.post("/api/v1/incidents/analyze", json=body))
        assert events[-1]["event"] == "interrupt_required"
        snap = next(e["payload"] for e in events if e["event"] == "snapshot_ready")
        assert snap["routing_mode"] == mode and snap["routing_reason"]
        assert not client.get("/api/v1/memories").json()
        jobs = [e for e in events if e["event"] == "agent_delegated"]
        assert bool(jobs) == (mode == "multi_agent")
        for call in (e["payload"] for e in events if e["event"] == "tool_call"):
            assert call["success"]
            if jobs:
                assert call["tool_name"] in ALLOWED_TOOLS[call["agent_name"]]
    with TestClient(create_app(settings)) as client:
        resumed = frames(client.post("/api/v1/incidents/adaptive/approve", json={"approved": True}))
        assert any(e["event"] == "post_fix_verified" for e in resumed)
        saved, = client.get("/api/v1/memories").json()
        assert saved["trust_score"] == .94 and saved["evidence_count"] > 0
        spans = client.get("/api/v1/traces/adaptive").json()["spans"]
        assert any(s["name"] == "supervisor" for s in spans) == bool(jobs)
        if jobs:
            assert any(s["name"] == "specialist" and s["agent_name"] in ALLOWED_TOOLS for s in spans)
        else:
            assert all(s["agent_name"] is None for s in spans)


def test_adaptive_denial(settings):
    settings.mock_scenario = "l3_mq_cascade_noise"
    client = MCPClient(settings)
    router = Router(settings)
    script = router.script

    def denied(task, data):
        result = script(task, data)
        if task == "specialist":
            result.update(tool_name="inspect_mysql_readonly", args={"sql": "SHOW PROCESSLIST"})
        return result

    router.script = denied
    with patch.object(client, "inspect_mysql_readonly") as mysql:
        state = build_graph(settings, router=router, client=client).invoke(initial_state(ALERT, "adaptive", settings), CFG)
        mysql.assert_not_called()
    assert "Permission denied" in state["tool_history"][0].error


@pytest.mark.parametrize("scenario,task", [("l1_order_npe", "plan"), ("l3_mq_cascade_noise", "delegate")])
def test_reentry_keeps_branch(settings, scenario, task):
    settings.mock_scenario = scenario
    client = MCPClient(settings)
    client.fixture["post_fix_metrics"] = client.fixture["unrecovered_metrics"]
    router = Router(settings)
    graph = build_graph(settings, router=router, client=client)
    first = graph.invoke(initial_state(ALERT, "adaptive", settings), CFG)
    assert first["__interrupt__"]
    with patch.object(router, "ask", wraps=router.ask) as asks:
        second = graph.invoke(Command(resume={"approved": True}), CFG)
    assert asks.call_args_list[0].args[0] == task and second["reverify_reentries"] == 1
    assert not EpisodicMemoryStore(settings.memory_db).list_recent()


@pytest.mark.parametrize("change", [{"confidence": .64}, {"root_service": "fictional"},
                                      {"cited_evidence_ids": ["fake"]}, {"cited_evidence_ids": []}, {}])
def test_commit_quality(settings, change):
    state = initial_state(ALERT, "adaptive", settings)
    state.update(approval_decision={"approved": True}, post_fix_verification=PostFixVerification(status="recovered"),
                 evidence_board=[EvidenceItem(id="E1", source_tool="logs", summary="slow", timestamp="t")],
                 rca_report=RCAReport.model_validate(dict(status="confirmed", confidence=.65,
                    root_cause_summary="slow", root_cause_category="db", root_cause_domain="db",
                    root_service="order", impact_type="isolated", cited_evidence_ids=["E1"]) | change))
    nodes = Nodes(MCPClient(settings), Router(settings))
    with patch("app.graph.nodes.emit"):
        nodes.memory_commit_node(state)
    saved = nodes.memory.list_recent()
    if change:
        assert not saved
    else:
        item, = saved
        assert item.trust_score == .65 and item.evidence_count == 1
        assert (item.root_cause_domain, item.impact_type, item.root_service) == ("db", "isolated", "order")


def test_conflict_demotion_ranking_and_isolation(settings):
    store = EpisodicMemoryStore(settings.memory_db)
    live = EpisodicMemoryStore(settings.memory_db, "live")
    assert memory().trust_score == 1 and memory().status == "active"
    store.save(memory())
    live.save(memory())
    store.save(memory("new", root_cause_category="code_jvm", alert_title=ALERT.title+" warning"))
    new, old = store.search(ALERT.service, ALERT.title, [])
    assert new.case_id == "new" and new.similarity_score < old.similarity_score
    assert old.status == "demoted" and old.trust_score == .5
    assert store.search(ALERT.service, ALERT.title, [], min_trust=.6) == [new]
    assert live.list_recent()[0].trust_score == 1
    assert store.record_feedback("old", True).status == "active"


def test_legacy_sqlite_record(settings):
    store = EpisodicMemoryStore(settings.memory_db)
    old = memory().model_dump_json(exclude_defaults=True)
    assert "trust_score" not in old
    with closing(sqlite3.connect(settings.memory_db)) as db, db:
        db.execute("INSERT INTO memories VALUES (?,?,?,?,?)", ("mock", "old", ALERT.service, ALERT.fired_at, old))
    item, = store.search(ALERT.service, ALERT.title, [])
    assert item.trust_score == 1 and item.status == "active" and item.evidence_count == 0


def test_feedback(settings):
    store = EpisodicMemoryStore(settings.memory_db)
    store.save(memory(trust_score=.9))
    url = "/api/v1/memories/old/feedback"
    with TestClient(create_app(settings)) as c:
        assert c.post(url.replace("old", "missing"), json={"useful": False}).status_code == 404
        assert c.post(url, json={"useful": "false"}).status_code == 422
        first = c.post(url, json={"useful": False, "reason": "wrong"}).json()
        assert first["status"] == "demoted" and first["trust_score"] == .55
        second = c.post(url, json={"useful": False}).json()
        assert second["status"] == "revoked" and second["negative_feedback_count"] == 2
        assert c.post(url, json={"useful": True}).json() == second
        store.save(memory())
        assert not store.search(ALERT.service, ALERT.title, [], min_trust=0)


@pytest.mark.parametrize("mode,task", [("adaptive", "plan"), ("multi_agent", "delegate")])
def test_conflicting_prior_suppressed(settings, mode, task):
    settings.graph_mode = mode
    settings.mock_scenario = "l2_mysql_slow_lock"
    store = EpisodicMemoryStore(settings.memory_db)
    store.save(memory(root_cause_category="cascading", root_service="phantom"))
    router = Router(settings)
    with patch.object(router, "ask", wraps=router.ask) as asks:
        state = build_graph(settings, router=router).invoke(initial_state(ALERT, "adaptive", settings), CFG)
    assert state["recalled_memories"] and state["rca_report"].root_cause_category == "db"
    assert {task, "critic", "report"} <= {c.args[0] for c in asks.call_args_list}
    for call in asks.call_args_list:
        if call.args[0] != "extract":
            data = call.args[1]
            assert len(data["memory_conflict_warnings"]) >= 2
            assert not data["recalled_memories"]
    assert check_memory_conflicts([memory(status="demoted")], state)
    assert check_memory_conflicts([memory(trust_score=.69)], state)


def test_governance_math():
    pairs = [(True, False, 1), (False, False, 1), (False, True, 1), (False, False, 0)]
    rows = [dict(single_cold=dict(correct=c), single_warm=dict(correct=w, recalled=r)) for c, w, r in pairs]
    metrics = runner.memory_governance(rows, "single")
    assert metrics["negative_transfer_rate"] == 25 and metrics["error_reinforcement_rate"] == 50
    assert metrics["cold_wrong_warm_corrected"] == metrics["cold_wrong_warm_recalled_still_wrong"] == 1


def test_six_arms(tmp_path):
    path = tmp_path / "report.json"
    with patch.object(sys, "argv", ["eval_runner.py", "--suite", "rich24", "--compare-matrix",
                                   "--include-adaptive", "--output", str(path)]):
        runner.main()
    matrix = json.loads(path.read_text(encoding="utf8"))["matrix_comparison"]
    assert len(runner.ARMS) == 4 and len(matrix["arms"]) == 6
    assert set(matrix["memory_governance"]) == {"single", "multi", "adaptive"}
    routing = matrix["adaptive_routing"]
    assert routing["routed_single"] + routing["routed_multi"] == 24
    assert routing["by_level"]["L1"]["routed_single"] == 6
    assert routing["by_level"]["L3"]["routed_multi"] == 9
    for row in matrix["cases"]:
        cold, warm = row["adaptive_cold"], row["adaptive_warm"]
        assert cold["resolved_graph_mode"] == warm["resolved_graph_mode"]
        assert cold["recalled"] == 0 and warm["recalled"] == 1
        if row["level"] == "L2" and cold["resolved_graph_mode"] == "multi_agent":
            assert cold["routing_reason"] == "Multi-hop propagation"
    assert "自适应路由分流表" in path.with_suffix(".md").read_text(encoding="utf8")


def test_adaptive_cli(tmp_path):
    path = tmp_path / "adaptive.json"
    with patch.object(sys, "argv", ["eval_runner.py", "--graph-mode", "adaptive", "--limit", "3",
                                   "--output", str(path)]):
        runner.main()
    assert json.loads(path.read_text(encoding="utf8"))["groups"][2]["name"] == "OpsGraph Adaptive"
