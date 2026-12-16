import json
from unittest.mock import Mock, patch

import pytest

from app.config import Settings
from app.graph.builder import build_graph, initial_state
from app.graph.nodes import Nodes, failure_streak, semantic_key, tool_guidance
from app.graph.verifier import verify_rca_report
from app.llm.router import Router
from app.mcp_server.client import MCPClient
from app.observability.tracer import OpsTracer
from app.schemas.state import AlertPayload, EvidenceItem, RCAReport, ServiceNode, TopologyAnalysis

ALERT = AlertPayload(alert_id="A", title="unavailable", service="web", fired_at="2026-12-14T09:45:00Z")


@pytest.fixture
def settings(tmp_path):
    with patch("httpx.post", side_effect=AssertionError("offline only")) as post:
        yield Settings(_env_file=None, target_mode="mock", artifact_dir=tmp_path / "raw",
                       checkpoint_db=str(tmp_path / "graph.db"), langfuse_public_key="")
        post.assert_not_called()


def report(**kw):
    fields = dict(status="confirmed", root_cause_summary="unreachable", root_cause_category="cache_mq",
                  confidence=.8, cited_evidence_ids=["E1"])
    return RCAReport(**(fields | kw))


def direct():
    return dict(initial_snapshot={"known_services": ["web", "store"]}, alert=ALERT,
                topology=TopologyAnalysis(nodes=[ServiceNode(service=s) for s in ("web", "store")],
                                          propagation_paths=[["store", "web"]]),
                evidence_board=[EvidenceItem(id="E1", source_tool="logs", timestamp="t",
                                             summary="store connection refused", key_metrics={"peer": "node-8"})])


def test_contract():
    old = report()
    assert old.evidence_claims == [] and old.root_service is old.impact_type is old.root_cause_domain is None
    assert not verify_rca_report(old, direct())
    full = report(root_service="STORE", failure_mechanism="refused", impact_type="isolated",
                  root_cause_domain="cache_mq", evidence_claims=[dict(claim="refused", supporting_evidence=["E1"])])
    assert not verify_rca_report(full, direct())
    assert not verify_rca_report(report(root_service="node-8"), direct())


@pytest.mark.parametrize("change", [
    dict(cited_evidence_ids=[]), dict(cited_evidence_ids=["fake"]),
    dict(evidence_claims=[dict(claim="x", supporting_evidence=["E2"])]),
    dict(evidence_claims=[dict(claim="x")]), dict(root_service="ghost"),
    dict(root_service="node"), dict(root_cause_domain="db", impact_type="isolated"),
    dict(root_cause_domain="db", impact_type="cascading"),
    dict(root_cause_category="cascading"),
])
def test_conflicts(change):
    state = direct()
    state["evidence_board"].append(EvidenceItem(id="E2", summary="ghost", timestamp="t", source_tool="logs"))
    assert verify_rca_report(report(**change), state)


@pytest.mark.parametrize("signal", ["path", "storm", "secondary"])
def test_propagation(signal):
    s = direct()
    if signal == "path":
        s["topology"].propagation_paths = [["store", "web", "proxy"]]
    elif signal == "storm":
        s["correlated_alerts"] = [ALERT.model_copy(update={"service": x}) for x in ("proxy", "store")]
    else:
        s["evidence_board"][0].summary = "retry queue full, gateway 504"
    assert not verify_rca_report(report(root_cause_domain="db", impact_type="cascading",
                                        root_cause_category="cascading"), s)


@pytest.mark.parametrize("scenario,sql", [("l1_cache_down", False), ("l2_pool_wait", True)])
def test_mock_discovery(settings, scenario, sql):
    client = MCPClient(settings.model_copy(update={"mock_scenario": scenario}))
    snap = client.discover_capabilities(client.fixture["service"])
    assert snap["mysql_available"] is sql and snap["git_available"]
    assert set(snap["available_containers"]) == client.fixture["logs"].keys()
    assert snap["trace_services"]
    for metric, row in client.fixture["metrics"].items():
        assert metric in snap["metrics_by_service"][row["service"]]
    assert not any(k in json.dumps(snap) for k in (scenario, "expected_", "injection_spec", "scenario_id"))
    with patch("app.graph.nodes.emit"):
        data = Nodes(client, Router(settings)).triage_node(initial_state(ALERT, "x", settings))["initial_snapshot"]
    assert set(data["capabilities"]["metric_names"]) <= set(data["metric_names"])
    assert "metrics_by_service" in tool_guidance("query_prometheus", data)
    assert len(client.discover_capabilities("web", list(map(str, range(50))))["available_services"]) == 32


def test_live_partial_failure(settings):
    settings.target_mode = "live"
    client = MCPClient(settings)
    response = Mock()
    response.json.return_value = {"data": [{"service": "x", "__name__": f"m{i}"} for i in range(90)]}
    with patch("httpx.get", side_effect=[OSError(), response]) as get, patch(
            "app.mcp_server.client.logs._client", side_effect=OSError), patch.object(
            client, "get_git_recent_diff", side_effect=OSError), patch.object(
            client, "inspect_mysql_readonly", side_effect=OSError):
        caps = client.discover_capabilities("x")
        assert not caps["available_containers"] and not caps["trace_services"]
        assert not caps["mysql_available"] and not caps["git_available"]
        assert len(caps["metric_names"]) == 32 and len(caps["metrics_by_service"]["x"]) == 12
        get.side_effect = OSError()
        with patch.object(client, "query_prometheus", side_effect=OSError), patch.object(
                client, "query_otel_traces", side_effect=OSError), patch("app.graph.nodes.emit"):
            snap = Nodes(client, Router(settings)).triage_node(initial_state(ALERT, "x", settings))
        assert snap["initial_snapshot"]["capabilities"]["metric_names"] == []


@pytest.mark.parametrize("tool,first,second", [
    ("query_prometheus", dict(query="http_p99_ms"), dict(query=" http_p99_ms ", step=20)),
    ("query_prometheus", dict(query='{service="order"}'), dict(query='{ service = "order" }', start=10)),
    ("query_prometheus", dict(query="absent"), dict(query="absent", step=2)),
    ("fetch_container_logs", dict(container="order", limit=10), dict(container="order", limit=5)),
    ("query_otel_traces", dict(service="order"), dict(service="order", limit=4, errors_only=False)),
    ("inspect_mysql_readonly", dict(sql="SHOW PROCESSLIST"), dict(sql=" show  processlist;")),
    ("get_git_recent_diff", dict(limit=3), dict(limit=1)),
])
def test_semantic_duplicates(settings, tool, first, second):
    client = MCPClient(settings)
    nodes = Nodes(client, Router(settings))
    s = initial_state(ALERT, "audit", settings)
    tracer = OpsTracer(settings)
    with patch("app.graph.nodes.emit"), patch.object(client, tool, wraps=getattr(client, tool)) as call:
        for args in [first, second, first]:
            s["pending_tool_calls"] = [dict(tool_name=tool, args=args)]
            with tracer.node("executor", s, {}):
                record, = nodes.executor_node(s)["tool_history"]
            s["tool_history"].append(record)
        assert call.call_count == 1
    assert s["tool_history"][1].error.startswith("Semantic duplicate call blocked")
    assert record.error == "Duplicate call blocked" and failure_streak(s["tool_history"]) >= 2
    assert sum(x["status"] == "duplicate" for x in tracer.read("audit")["spans"]) == 2


def test_empty_sql_family(settings):
    s = initial_state(ALERT, "audit", settings)
    nodes = Nodes(MCPClient(settings), Router(settings))
    with patch("app.graph.nodes.emit"), patch.object(nodes.client, "inspect_mysql_readonly", return_value=[]) as call:
        for sql in ("SHOW PROCESSLIST", "SHOW FULL PROCESSLIST"):
            s["pending_tool_calls"] = [dict(tool_name="inspect_mysql_readonly", args={"sql": sql})]
            record, = nodes.executor_node(s)["tool_history"]
            s["tool_history"].append(record)
    assert call.call_count == 1 and record.error.startswith("Semantic duplicate")


def test_unavailable_source(settings):
    s = initial_state(ALERT, "audit", settings)
    s["initial_snapshot"] = {"capabilities": {"mysql_available": False}}
    s["pending_tool_calls"] = [dict(tool_name="inspect_mysql_readonly", args={"sql": "SHOW PROCESSLIST"})]
    nodes = Nodes(MCPClient(settings), Router(settings))
    with patch("app.graph.nodes.emit"), patch.object(nodes.client, "inspect_mysql_readonly") as call:
        record, = nodes.executor_node(s)["tool_history"]
        call.assert_not_called()
    assert not record.success and "MySQL unavailable" in record.error
    assert semantic_key("query_otel_traces", {"service": "x"}) != semantic_key(
        "query_otel_traces", {"service": "x", "errors_only": True})


@pytest.mark.parametrize("correct", [True, False])
def test_report_retry(settings, correct):
    client = MCPClient(settings.model_copy(update={"mock_scenario": "l1_cache_down"}))
    router = Router(settings)
    script = router.script
    attempts = []

    def generate(task, data):
        result = script(task, data)
        if task == "report":
            attempts.append(data["verification_errors"])
            fixed = correct and len(attempts) > 1
            result.update(root_cause_domain="cache_mq", root_service="redis",
                          impact_type="isolated" if fixed else "cascading",
                          root_cause_category="cache_mq" if fixed else "cascading",
                          evidence_claims=[dict(claim="refused", supporting_evidence=["E1"])])
        return result

    router.script = generate
    graph = build_graph(settings, router=router, client=client)
    state = graph.invoke(initial_state(ALERT, "retry", settings), {"configurable": {"thread_id": "retry"}})
    assert not attempts[0] and "isolated" in attempts[1][0]
    r = state["rca_report"]
    if correct:
        assert len(attempts) == 2 and r.impact_type == "isolated" and state["__interrupt__"]
    else:
        assert len(attempts) == 3 and r.status == "partial_degraded"
        assert r.remediation is None and not state.get("__interrupt__")

def test_metric_denominators():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from chaos.eval_runner import reliability

    row = dict(status="confirmed", prediction="db", correct=True, target_service="X", root_service="x",
               root_cause_domain="db", expected="db")
    scores = reliability([row, row | dict(correct=False, expected="cascading", root_service=None),
                          row | dict(status="partial_degraded", correct=False, root_cause_domain=None,
                                     prediction="unknown", root_service=None)])
    assert scores["false_confirmation_rate"] == 50 and scores["domain_accuracy"] == 100
    assert scores["root_service_accuracy"] == scores["unknown_rate"] == pytest.approx(100/3)
