import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import docker
import httpx
import pytest
import yaml

from app.config import Settings
from app.graph.builder import build_graph, initial_state
from app.llm.router import Router
from app.mcp_server.client import MCPClient
from app.mcp_server.tools import logs, prometheus
from app.schemas.state import AlertPayload
from app.topology.service_graph import fetch_topology

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from labs.qiwuji import live_drill as lab


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setattr("socket.socket.connect", lambda *_: pytest.fail("unexpected connection"))
    monkeypatch.setattr("httpx.post", lambda *a, **k: pytest.fail("unexpected LLM"))
    monkeypatch.setattr("app.mcp_server.tools.git_diff.get_git_recent_diff",
                        lambda *_: [dict(sha="abc", timestamp=1, subject="docs", diff="notes")])
    monkeypatch.setattr("app.mcp_server.tools.mysql_ro.inspect_mysql_readonly",
                        lambda *_: [{"State": "waiting"}])
    engine = Mock()
    container = engine.containers.get.return_value
    container.name = "lab-store-1"
    container.attrs = {"State": {"Status": "running"}}
    container.logs.return_value = b"ERROR slow query"
    engine.containers.list.return_value = [container]
    monkeypatch.setattr(logs, "_client", lambda _: engine)
    return MCPClient(Settings(_env_file=None, target_mode="live", mysql_password="stub",
                              artifact_dir=tmp_path, memory_db=tmp_path/"memory.db",
                              trace_db=tmp_path/"trace.db", graph_mode="single",
                              langfuse_public_key="", llm_api_key=""))


def prometheus_only(url, params=None, **kwargs):
    if not prom(url):
        raise httpx.ConnectError("Jaeger offline")
    data = []
    if url.endswith("/series"):
        if "job=~" in params["match[]"][0]:
            data = [{"job": "tech-store", "__name__": "http_server_requests_seconds_count"}]
    elif url.endswith(("query_range", "query")):
        match = "job=~" in params["query"] or params["query"] == "up"
        data = {"result": [{"metric": {"__name__": "up"}, "values": [[1, "1"]],
                            "value": [1, "1"]}] if match else []}
    return httpx.Response(200, request=httpx.Request("GET", url), json={"status": "success", "data": data})


def prom(url):
    return "/api/v1/" in url


def test_job_and_jaeger_offline(live):
    with patch("httpx.get", side_effect=prometheus_only) as get:
        caps = live.discover_capabilities("store")
        assert caps["trace_services"] == []
        assert caps["metrics_by_service"]["store"] == ["http_server_requests_seconds_count"]
        assert live.gather_golden_snapshot("store")["metric_names"] == ["up"]
        assert live.query_otel_traces("store") == []
        assert not fetch_topology(live, "store").nodes
        assert [c.kwargs["params"]["query"] for c in get.call_args_list
                if c.args[0].endswith("query_range")] == ['{service="store"}', '{job=~".*store.*"}']
    assert json.loads(list(prometheus.selectors("a.b+"))[1][6:-1]) == r".*a\.b\+.*"


def test_global_hints_bounded_not_samples(live):
    def get(url, **kwargs):
        if not prom(url):
            raise OSError()
        data = []
        if url.endswith("/values"):
            data = ["up", "other", "invalid name", "store_total"] + [f"jvm_gc_{i}" for i in range(60)]
        elif url.endswith("query_range"):
            data = {"result": []}
        return httpx.Response(200, request=httpx.Request("GET", url), json={"status": "success", "data": data})

    with patch("httpx.get", side_effect=get):
        caps = live.discover_capabilities("store")
        snap = live.gather_golden_snapshot("store")
        assert not caps["metrics_by_service"] and snap["metrics"] == []
        assert len(snap["metric_names"]) == len(caps["metric_names"]) == 32
        assert "up" in caps["metric_names"] and "other" not in caps["metric_names"]


def test_post_fix_micrometer(live):
    def query(q):
        if "job=~" in q and "rate(" in q:
            return [{"value": [1, "120" if "histogram_quantile" in q else "0.002"]}]
        return []

    with patch.object(live, "query_prometheus", side_effect=query):
        assert live.post_fix_metrics("store") == {"http_p99_ms": 120, "error_rate": .002}
    for rows in ([], [{"value": [1, "NaN"]}]):
        with patch.object(live, "query_prometheus", return_value=rows):
            assert live.post_fix_metrics("store") == {}


def test_exact_and_label_resolution(live):
    engine = logs._client(live.settings)
    containers = engine.containers
    assert logs.container_health(live.settings, "store")["status"] == "running"
    containers.list.assert_not_called()
    containers.get.side_effect = docker.errors.NotFound("missing")
    assert "ERROR" in logs.fetch_container_logs(live.settings, "store", 1, 2, 10)
    containers.list.assert_called_once_with(all=True, filters={"label": "com.docker.compose.service=store"})
    assert logs.container_health(live.settings, "store")["status"] == "running"
    containers.list.return_value = [Mock(), Mock()]
    with pytest.raises(ValueError, match="Ambiguous"):
        logs.container_health(live.settings, "store")
    with pytest.raises(ValueError):
        logs.fetch_container_logs(live.settings, "store", 1, 2, 10)
    containers.list.return_value = []
    with pytest.raises(docker.errors.NotFound):
        logs.resolve_container(engine, "store")


def test_graph_without_jaeger(live):
    actions = {"fetch_container_logs": {"container": "store"}, "query_prometheus": {"query": "up"},
               "inspect_mysql_readonly": {"sql": "SHOW PROCESSLIST"}, "get_git_recent_diff": {}}
    router = Router(live.settings)

    def ask(task, data):
        payload = {
            "plan": dict(hypotheses=[dict(id="H1", title="lock", category="db", priority=1,
                                          verification_plan="inspect")],
                         calls=[dict(tool_name=k, args=v) for k, v in actions.items()]),
            "extract": dict(summary="slow query"),
            "critic": dict(verdict="continue" if data.get("pending") else "sufficient", feedback="checked"),
            "report": dict(status="confirmed", root_cause_category="db", confidence=.8,
                           root_cause_summary="slow query", cited_evidence_ids=["E1"]),
        }[task]
        return router.schemas[task].model_validate(payload)

    alert = AlertPayload(alert_id="a", service="store", title="latency", fired_at="now")
    with patch("httpx.get", side_effect=prometheus_only), patch.object(router, "ask", side_effect=ask):
        state = build_graph(live.settings, router=router, client=live).invoke(
            initial_state(alert, "offline", live.settings), {"configurable": {"thread_id": "offline"}})
    assert not state["topology"].nodes and state["rca_report"].status == "confirmed"
    assert {t.tool_name for t in state["tool_history"] if t.success} == set(actions)


def test_lab_permissions():
    services = yaml.safe_load((lab.HERE/"docker-compose.override.yml").read_text())["services"]
    assert set(services) == {"mysql", "redis", "rabbitmq", "channel", "mall"}
    assert services["mysql"].pop("ports") == ["127.0.0.1:${OPSGRAPH_LAB_MYSQL_PORT:-13306}:3306"]
    assert all(v == {"labels": {"opsgraph.chaos": "enabled"}} for v in services.values())
    sql = (lab.HERE/"init_readonly_user.sql").read_text()
    assert "IDENTIFIED BY RANDOM PASSWORD" in sql and "IDENTIFIED BY '" not in sql
    assert [s.split(" TO ")[0] for s in sql.splitlines() if s.startswith("GRANT ")] == [
        "GRANT PROCESS ON *.*", "GRANT SELECT ON performance_schema.*", "GRANT SELECT ON qiwuji.*"]


@pytest.mark.parametrize("service", ["redis", "rabbitmq"])
def test_pause_cleanup_on_interrupt(service):
    container = Mock(attrs={"State": {"Paused": True}})
    with patch.object(lab, "probe", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        with lab.fault(service + "_pause", {service: container}, Mock(), None, {}):
            pytest.fail()
    container.pause.assert_called_once()
    container.unpause.assert_called_once()


def test_rollback_on_interrupt(monkeypatch):
    monkeypatch.setenv("OPSGRAPH_LAB_LOCK_USER", "lab")
    monkeypatch.setenv("OPSGRAPH_LAB_LOCK_PASSWORD", "stub")
    with patch.object(lab.pymysql, "connect") as connect, pytest.raises(KeyboardInterrupt):
        with lab.row_lock(SimpleNamespace(mysql_port=13306), 1):
            raise KeyboardInterrupt
    db = connect.return_value
    db.rollback.assert_called_once()
    db.close.assert_called_once()
    db.commit.assert_not_called()


def test_wrong_project_refused():
    engine = Mock()
    engine.containers.get.return_value.labels = {"opsgraph.chaos": "enabled",
                                                "com.docker.compose.project": "other",
                                                "com.docker.compose.service": "redis"}
    with pytest.raises(RuntimeError):
        lab.target(engine, "redis")
    engine.containers.get.return_value.pause.assert_not_called()


def test_check_only_no_model_or_fault(monkeypatch, tmp_path):
    monkeypatch.setenv("OPSGRAPH_LAB_RO_PASSWORD", "stub")
    monkeypatch.setattr(sys, "argv", ["live_drill.py", "--check-only"])
    with patch.object(lab.docker, "DockerClient"), patch.object(lab, "check") as check, \
            patch.object(lab, "drill") as drill, patch.object(lab, "build_graph") as graph:
        lab.main()
    check.assert_called_once()
    drill.assert_not_called()
    graph.assert_not_called()


def test_watchdog_restores_during_wait(monkeypatch):
    from threading import Event
    done = Event()
    container = Mock(attrs={"State": {"Paused": True}})
    container.unpause.side_effect = done.set
    monkeypatch.setattr(lab, "MAX_SECONDS", .01)
    with patch.object(lab, "probe"), lab.fault("redis_pause", {"redis": container}, Mock(), None, {}):
        assert done.wait(2)
    container.unpause.assert_called_once()


def test_approval_after_cleanup_and_safe_archive(live, tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "HERE", tmp_path)
    container = Mock(attrs={"State": {"Paused": True}})
    from app.schemas.state import RCAReport, PostFixVerification
    report = RCAReport(status="confirmed", root_cause_category="cache_mq", confidence=.8,
                       root_cause_summary="sensitive", cited_evidence_ids=["E1"],
                       remediation=dict(title="review", command_or_runbook="sensitive",
                                        risk_level="low", impact_scope="local", rollback_plan="reset"))

    def invoke(value, config):
        if isinstance(value, lab.Command):
            container.unpause.assert_called_once()
            assert value.resume["approved"]
            return {"post_fix_verification": PostFixVerification(status="recovered", summary="sensitive")}
        return {"rca_report": report, "__interrupt__": [True]}

    with patch.object(lab, "build_graph") as build, patch.object(lab, "probe"), \
            patch("builtins.input", return_value="y"), patch.object(lab.OpsTracer, "read",
            return_value={"model_name": "sensitive", "spans": []}):
        build.return_value.invoke.side_effect = invoke
        lab.drill("redis_pause", {"redis": container}, live, None)
    raw = next((tmp_path/"reports").glob("*.json")).read_text()
    assert "sensitive" not in raw
    assert json.loads(raw)["verification"]["status"] == "recovered"
