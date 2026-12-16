"""Offline graph-level reliability checks with controlled tool misses."""
from unittest.mock import patch

import pytest

from app.config import Settings
from app.graph.builder import build_graph, initial_state
from app.graph.multi_agent import ALLOWED_TOOLS
from app.llm.router import Router
from app.observability.tracer import OpsTracer
from app.schemas.state import AlertPayload


@pytest.fixture
def settings(tmp_path):
    with patch("httpx.post", side_effect=AssertionError("offline only")) as post:
        yield Settings(_env_file=None, target_mode="mock", mock_scenario="l3_mq_cascade_noise",
                       langfuse_public_key="", artifact_dir=tmp_path / "raw",
                       checkpoint_db=str(tmp_path / "graph.sqlite"))
        post.assert_not_called()


def execute(settings, hook=None, **updates):
    alert = AlertPayload(alert_id="a", service="upstream", title="High latency",
                         fired_at="2026-12-14T09:45:00Z")
    state = initial_state(alert, "audit", settings)
    state.update(correlated_alerts=[alert.model_copy(update=dict(service="edge", alert_id="b"))])
    state.update(updates)
    router = Router(settings)
    script = router.script
    calls = []

    def intercept(task, data):
        calls.append((task, data))
        result = script(task, data)
        if hook:
            hook(task, data, result)
        return result

    router.script = intercept
    graph = build_graph(settings, router=router)
    result = graph.invoke(state, {"configurable": {"thread_id": "audit"}, "recursion_limit": 80})
    return result, calls


def test_specialist_and_decision_context(settings):
    settings.graph_mode = "multi_agent"
    state, calls = execute(settings)
    assert state["__interrupt__"] and state["approval_decision"] is None
    assert {"specialist", "critic", "report"} <= {t for t, _ in calls}
    for task, data in calls:
        if task == "specialist":
            assert data["snapshot"] == state["initial_snapshot"]
            assert "http_p99_ms" in data["snapshot"]["metric_names"]
            assert set(state["topology"].suspect_roots) <= set(data["snapshot"]["known_services"])
            assert data["topology"] == state["topology"].model_dump()
            assert set(data["allowed_tools"]) == ALLOWED_TOOLS[data["specialist"]]
        if task in ("critic", "report"):
            topology = data["topology"]
            assert topology["suspect_roots"] == state["topology"].suspect_roots
            assert topology["propagation_paths"]
            assert {"victim", "suspect_root"} <= {n["role"] for n in topology["nodes"]}
            assert data["correlated_alerts"] == dict(count=1, affected_services=["edge", "upstream"])
    assert set(state["rca_report"].cited_evidence_ids) <= {e.id for e in state["evidence_board"]}


def metric(name):
    return dict(tool_name="query_prometheus", args=dict(query=name))


@pytest.mark.parametrize("second", [metric("missing_two"),
                                   dict(tool_name="inspect_mysql_readonly", args={"sql": "INVALID sensitive"})])
def test_prior_evidence_survives_failed_tools(settings, second):
    def hook(task, data, result):
        if task == "plan":
            result["calls"] = [result["calls"][0], metric("missing_one"), second]
        if task == "critic" and data.get("consecutive_failures"):
            result.update(verdict="sufficient", feedback="verified")

    state, calls = execute(settings, hook)
    assert state["step_count"] == 3 and state["rca_report"].status == "confirmed"
    assert len(state["evidence_board"]) == 1
    _, first, last = state["tool_history"]
    assert not first.success and not last.success
    assert '{service="' in first.error and "http_p99_ms" in first.error
    if "sql" in second["args"]:
        assert "SHOW PROCESSLIST" in last.error and "EXPLAIN SELECT" in last.error
    assert all(word not in last.error for word in ("sensitive", "expected_", settings.mock_scenario))
    decision = [d for t, d in calls if t == "critic"][-1]
    assert decision["consecutive_failures"] == 2 and decision["feedback"] == last.error
    assert decision["evidence"][0]["id"] == "E1"
    spans = OpsTracer(settings).read("audit")["spans"]
    assert any(s["name"] == "query_prometheus" and s["status"] == "empty" for s in spans)


@pytest.mark.parametrize("with_evidence", [False, True])
def test_stalled_never_fabricates_confirmation(settings, with_evidence):
    def hook(task, data, result):
        if task == "plan":
            first = result["calls"][:1] if with_evidence else []
            result["calls"] = first + [metric("absent")] * 3
        if task == "critic":
            result.update(verdict="continue", feedback="need evidence")

    state, calls = execute(settings, hook)
    assert state["critic_verdict"] == "stalled"
    assert state["step_count"] == 3 + int(with_evidence)
    assert state["rca_report"].status == "partial_degraded" and not state["rca_report"].remediation
    assert not any(t == "report" for t, _ in calls)
    assert state["tool_history"][-1].error == "Duplicate call blocked"
    spans = OpsTracer(settings).read("audit")["spans"]
    assert sum(s["status"] == "duplicate" for s in spans) == 2


@pytest.mark.parametrize("limits", [dict(max_steps=1), dict(token_budget=1), dict(deadline_ts=0)])
def test_hard_budget_precedes_recovery(settings, limits):
    state, calls = execute(settings, **limits)
    assert state["critic_verdict"] == "budget_exceeded"
    assert state["rca_report"].status == "partial_degraded"
    assert not any(t in ("critic", "report") for t, _ in calls)
    assert not state.get("__interrupt__")
