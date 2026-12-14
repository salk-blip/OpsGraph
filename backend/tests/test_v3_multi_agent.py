import hashlib
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from langgraph.types import Command

from app.config import Settings
from app.graph.builder import build_graph, initial_state
from app.graph.multi_agent import ALLOWED_TOOLS, MultiAgentNodes, propose_patch
from app.llm.router import Router
from app.main import create_app
from app.mcp_server.client import MCPClient
from app.memory.episodic_store import EpisodicMemoryStore
from app.schemas.events import SSEEvent
from app.schemas.state import AlertPayload

ALERT = AlertPayload(alert_id="A", service="order-service", title="checkout failure",
                     fired_at="2026-12-14T00:00:00Z")
API = "/api/v1/incidents"
CFG = {"configurable": {"thread_id": "multi"}, "recursion_limit": 80}


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, graph_mode="multi_agent", target_mode="mock",
                    mock_scenario="l3_mq_cascade_noise", checkpoint_db=str(tmp_path / "graph.db"),
                    artifact_dir=tmp_path / "artifacts", trace_db=tmp_path / "trace.db",
                    memory_db=tmp_path / "memory.db", fast_model_cost_per_1k=.01,
                    reasoning_model_cost_per_1k=.02)


def frames(response):
    assert response.status_code == 200
    events = [SSEEvent.model_validate_json(f[6:]) for f in response.text.strip().split("\n\n")]
    assert all(e.event != "error" for e in events)
    return events


def test_l3_request_override_and_restart(settings):
    settings.graph_mode = "single"
    sibling = dict(**ALERT.model_dump())
    sibling.update(alert_id="B", service="rabbitmq")
    body = dict(**ALERT.model_dump(), graph_mode="multi_agent", thread_id="multi",
                correlated_alerts=[sibling])
    with TestClient(create_app(settings)) as client:
        events = frames(client.post(API + "/analyze", json=body))
        assert events[-1].event == "interrupt_required"
        assert any(e.event == "topology_analyzed" for e in events)
        jobs = [e.payload for e in events if e.event == "agent_delegated"]
        assert {j["specialist"] for j in jobs} == {"telemetry_agent", "data_infra_agent"}
        assert "1" in jobs[0]["reason"]
        calls = [e.payload for e in events if e.event == "tool_call"]
        assert len(calls) == len(jobs)
        for job, call in zip(jobs, calls):
            assert job["allowed_tools"] == sorted(ALLOWED_TOOLS[job["specialist"]])
            assert call["tool_name"] in job["allowed_tools"] and call["success"]
            assert call["agent_name"] == job["specialist"]
        report = next(e.payload for e in events if e.event == "rca_completed")
        assert report["status"] == "confirmed" and report["root_cause_category"] == "cascading"
        assert set(report["cited_evidence_ids"]) <= {
            e.payload["evidence"]["id"] for e in events if e.event == "evidence_added"}
        trace = client.get("/api/v1/traces/multi").json()
        for name in ("telemetry_agent", "data_infra_agent"):
            spans = [s for s in trace["spans"] if s["agent_name"] == name]
            assert {s["kind"] for s in spans} == {"node", "tool_call", "llm_generation"}
            assert trace["by_agent"][name]["tokens"] == sum(s["tokens"] for s in spans) > 0
            assert trace["by_agent"][name]["latency_ms"] == pytest.approx(
                sum(s["latency_ms"] for s in spans if s["kind"] == "node"))
        assert not client.get("/api/v1/memories").json()
    with TestClient(create_app(settings)) as client:
        end = frames(client.post(API + "/multi/approve", json={"approved": True}))
        assert any(e.event == "post_fix_verified" and e.payload["status"] == "recovered" for e in end)
        assert end[-1].payload["remediation"]["approval_status"] == "approved"
        assert client.get("/api/v1/memories").json()[0]["case_id"] == "multi"


def test_code_proposal_no_source_or_git_changes(settings, tmp_path):
    settings.mock_scenario = "l1_order_npe"
    repo = tmp_path / "repo"
    repo.mkdir()
    settings.git_repo = repo
    source = repo / "OrderService.java"
    source.write_text("code = coupon.getCode();\n", encoding="utf8")
    before = source.read_bytes()
    with TestClient(create_app(settings)) as client, patch("subprocess.run") as git:
        events = frames(client.post(API + "/analyze", json=dict(**ALERT.model_dump(), thread_id="multi")))
        assert any(e.event == "agent_delegated" and e.payload["specialist"] == "code_fix_agent"
                   for e in events)
        proposal, = [e.payload for e in events if e.event == "patch_proposed"]
        assert proposal["read_only_proposal"] is True
        assert proposal["target_file"] == source.name and len(proposal["commit_sha"]) == 40
        assert proposal["suggested_test"] and proposal["summary"]
        assert "-code = coupon.getCode();" in proposal["unified_diff"]
        assert "+code = coupon == null" in proposal["unified_diff"]
        assert events[-1].event == "interrupt_required"
        assert events[-1].payload["patch_proposal"] == proposal
        frames(client.post(API + "/multi/approve", json={"approved": True}))
        git.assert_not_called()
        assert list(repo.iterdir()) == [source] and source.read_bytes() == before


def test_patch_requires_link_to_fault(settings):
    settings.mock_scenario = "l1_order_npe"
    commits = MCPClient(settings).get_git_recent_diff(1)
    assert propose_patch(commits, "unrelated") is None
    with patch("builtins.open") as opened, patch("subprocess.run") as git:
        assert propose_patch(commits, "OrderService coupon") is not None
        opened.assert_not_called()
        git.assert_not_called()


@pytest.mark.parametrize("agent,tool", [
    ("code_fix_agent", "inspect_mysql_readonly"),
    ("data_infra_agent", "get_git_recent_diff"),
    ("telemetry_agent", "inspect_mysql_readonly"),
    ("data_infra_agent", "run_python_sandbox"),
    ("code_fix_agent", "query_prometheus"),
])
def test_forbidden_actions_never_reach_tools(settings, agent, tool):
    client = MCPClient(settings)
    nodes = MultiAgentNodes(client, Router(settings))
    state = initial_state(ALERT, "multi", settings)
    target = (nodes, "sandbox") if tool == "run_python_sandbox" else (client, tool)
    with patch.object(*target) as underlying, patch("app.graph.nodes.emit"):
        result = nodes.execute_specialist(state, agent, tool, {"specialist": "telemetry_agent"})
    underlying.assert_not_called()
    record, = result["tool_history"]
    assert not record.success and record.step == 1
    assert "Permission denied" in record.error and agent in record.error and tool in record.error
    assert result["raw_tool_outputs"] == []


def test_cross_domain_duplicate(settings):
    client = MCPClient(settings)
    nodes = MultiAgentNodes(client, Router(settings))
    state = initial_state(ALERT, "multi", settings)
    args = {"query": "http_p99_ms", "step": 15}
    with patch.object(client, "query_prometheus", wraps=client.query_prometheus) as underlying, patch("app.graph.nodes.emit"):
        state.update(nodes.execute_specialist(state, "telemetry_agent", "query_prometheus", args))
        update = nodes.execute_specialist(state, "data_infra_agent", "query_prometheus",
                                          dict(reversed(list(args.items()))))
    underlying.assert_called_once()
    assert update["tool_history"][0].error == "Duplicate call blocked"
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"))
    assert update["tool_history"][0].call_hash == hashlib.md5(("query_prometheus"+canonical).encode()).hexdigest()


@pytest.mark.parametrize("override", [{"max_steps": 3}, {"token_budget": 1}, {"deadline_ts": 0}])
def test_budget(settings, override):
    state = initial_state(ALERT, "multi", settings)
    state.update(override)
    result = build_graph(settings).invoke(state, CFG)
    assert result["rca_report"].status == "partial_degraded"
    assert not result.get("__interrupt__")
    assert result["critic_verdict"] == "budget_exceeded"
    if "max_steps" in override:
        assert result["step_count"] == 3
        assert result["tool_history"][-1].tool_name == "query_prometheus"
    else:
        assert not result["tool_history"]


def test_reentry_uses_supervisor(settings):
    client = MCPClient(settings)
    client.fixture["post_fix_metrics"] = client.fixture["unrecovered_metrics"]
    graph = build_graph(settings, client=client)
    initial = graph.invoke(initial_state(ALERT, "multi", settings), CFG)
    assert initial["__interrupt__"]
    decision = Command(resume={"approved": True})
    second = graph.invoke(decision, CFG)
    assert second["__interrupt__"] and second["reverify_reentries"] == 1
    assert second["active_specialist"] == "telemetry_agent"
    final = graph.invoke(decision, CFG)
    assert final["rca_report"].status == "partial_degraded"
    assert not EpisodicMemoryStore(settings.memory_db).list_recent()


def test_explicit_single_override(settings):
    with TestClient(create_app(settings)) as client:
        events = frames(client.post(API + "/analyze", json=dict(**ALERT.model_dump(), graph_mode="single")))
        assert any(e.payload.get("node") == "planner" for e in events)
        assert not any(e.event == "agent_delegated" for e in events)
        assert client.post(API + "/analyze", json=dict(**ALERT.model_dump(), graph_mode="bad")).status_code == 422



def test_model_cannot_override_dispatch_identity(settings):
    from app.observability.tracer import OpsTracer

    settings.max_steps = 2
    client = MCPClient(settings)
    router = Router(settings)
    original = router.script

    def untrusted(task, data):
        if task == "delegate":
            return dict(specialist="code_fix_agent", reason="Review recent commit")
        reply = original(task, data)
        if task == "specialist":
            reply.update(specialist="data_infra_agent", tool_name="inspect_mysql_readonly",
                         args={"sql": "SHOW PROCESSLIST"})
        return reply

    router.script = untrusted
    with patch.object(client, "inspect_mysql_readonly") as mysql:
        graph = build_graph(settings, client=client, router=router)
        state = graph.invoke(initial_state(ALERT, "multi", settings), CFG)
        mysql.assert_not_called()
    assert state["rca_report"].status == "partial_degraded"
    assert state["step_count"] == len(state["tool_history"]) == 2
    assert not state["evidence_board"]
    assert all("Permission denied: code_fix_agent" in r.error for r in state["tool_history"])
    denied = [s for s in OpsTracer(settings).read("multi")["spans"] if s["status"] == "denied"]
    assert len(denied) == 2 and all(s["agent_name"] == "code_fix_agent" for s in denied)


def test_exact_capabilities():
    assert ALLOWED_TOOLS == {
        "telemetry_agent": {"query_prometheus", "query_otel_traces", "fetch_container_logs", "run_python_sandbox"},
        "data_infra_agent": {"inspect_mysql_readonly", "query_prometheus", "fetch_container_logs"},
        "code_fix_agent": {"get_git_recent_diff", "fetch_container_logs"},
    }
