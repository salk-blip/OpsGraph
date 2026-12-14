from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.correlation.storm_correlator import StormCorrelator
from app.main import create_app
from app.mcp_server.client import MCPClient
from app.schemas.events import SSEEvent
from app.schemas.state import AlertPayload
from app.topology.service_graph import analyze_topology


def alert(i, service, second):
    t = datetime(2026, 12, 14, tzinfo=timezone.utc) + timedelta(seconds=second)
    return AlertPayload(alert_id=f"A{i}", service=service, fired_at=t.isoformat(), title="P99")


def chain():
    return dict(processes={"p": {"serviceName": "gateway"}}, spans=[
        dict(processID="p", spanID="1", duration=5000000, startTime=1000, tags={"http.status_code": 504}),
        dict(serviceName="order-service", spanID="2", parentSpanID="1", duration=4500000,
             startTime=1010, tags=[{"key": "error", "value": True}]),
        dict(tags={"service.name": "rabbitmq", "error": True}, spanID="3",
             references=[{"refType": "CHILD_OF", "spanID": "2"}], duration=4100000, startTime=1020),
    ])


def test_upstream_ranking_and_order_independence():
    trace = chain()
    graph = analyze_topology([trace, trace])
    nodes = {n.service: n for n in graph.nodes}
    assert graph.suspect_roots[0] == "rabbitmq"
    assert graph.propagation_paths == [["rabbitmq", "order-service", "gateway"]]
    assert nodes["gateway"].role == "victim"
    assert nodes["order-service"].role == "propagator"
    assert nodes["rabbitmq"].role == "suspect_root"
    assert nodes["rabbitmq"].blame_score > nodes["order-service"].blame_score > nodes["gateway"].blame_score
    assert nodes["rabbitmq"].p99_ms == 4100
    assert all(e.call_count == 2 and e.error_rate == 1 for e in graph.edges)
    assert graph.edges[0].avg_latency_ms == 4500
    trace["spans"].reverse()
    assert graph == analyze_topology([trace, trace])


@pytest.mark.parametrize("tag,peer", [("db.system", "mysql"), ("messaging.system", "rabbitmq"),
                                      ("peer.service", "inventory")])
def test_otlp_peer_inference(tag, peer):
    def attrs(key, value):
        return [{"key": key, "value": {"stringValue": value}}]

    graph = analyze_topology({"resourceSpans": [{
        "resource": {"attributes": attrs("service.name", "order")},
        "scopeSpans": [{"spans": [
            dict(spanId="1", traceId="t", startTimeUnixNano="1000000", endTimeUnixNano="91000000",
                 attributes=attrs(tag, peer), status={"code": 2})]}]}]})
    assert graph.suspect_roots == [peer]
    assert graph.edges[0].source == "order" and graph.edges[0].target == peer
    assert graph.edges[0].avg_latency_ms == 90


def test_healthy_and_cycle():
    healthy = [dict(serviceName="api", spanID="a", duration=1000)]
    assert not analyze_topology(healthy).suspect_roots
    assert analyze_topology(healthy, {"api": {"error_rate": .4}}).suspect_roots == ["api"]
    trace = chain()
    trace["spans"][0]["parentSpanID"] = "3"
    graph = analyze_topology([trace])
    assert graph.suspect_roots and all(0 <= n.blame_score <= 1 for n in graph.nodes)


def test_storm_persistence_scope_and_expiry(tmp_path):
    db = tmp_path / "groups.db"
    topology = analyze_topology([chain()])
    services = ["gateway", "order-service", "rabbitmq"]
    batch = [alert(i, services[i % 3], i*5) for i in range(12)]
    group, = StormCorrelator(db).ingest(batch[::-1], topology)
    assert group.raw_alert_count == 12 and len(group.correlated_alerts) == 11
    assert group.noise_reduction_ratio == pytest.approx(11/12)
    assert group.primary_alert == batch[2]
    store = StormCorrelator(db)
    assert store.ingest(batch, topology) == [group]
    assert store.list_recent() == [group]
    live = StormCorrelator(db, target_mode="live")
    assert not live.list_recent()
    assert live.ingest(batch[:1], topology)[0].raw_alert_count == 1
    assert store.ingest([alert(12, "other", 57)], topology)[0].group_id != group.group_id
    assert store.ingest([alert(13, "gateway", 116)], topology)[0].group_id != group.group_id
    assert len(store.list_recent()) == 3


def test_late_bridge_and_sliding_window(tmp_path):
    store = StormCorrelator(tmp_path / "test.db")
    old = alert(1, "a", 0)
    recent = alert(2, "a", 120)
    assert len(store.ingest([recent, old])) == 2
    merged, = store.ingest([alert(3, "a", 60)])
    assert merged.raw_alert_count == 3 and merged.primary_alert == old
    assert store.ingest([recent]) == [merged]
    assert len(store.list_recent()) == 1
    extended, = store.ingest([alert(4, "a", 180)])
    assert extended.group_id == merged.group_id


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, target_mode="mock", checkpoint_db=str(tmp_path/"graph.db"),
                    artifact_dir=tmp_path/"artifacts", correlation_db=tmp_path/"groups.db")


def test_ingest_api(settings):
    url = "/api/v1/alerts/ingest"
    batch = [alert(i, ["gateway", "payment", "rabbitmq"][i%3], i).model_dump() for i in range(12)]
    with TestClient(create_app(settings)) as client:
        response = client.post(url, json={"alerts": batch, "scenario_id": "l3_mq_cascade_noise"})
        assert response.status_code == 200
        body = response.json()
        assert body["group_count"] == 1 and body["raw_count"] == 12
        assert body["noise_reduction_ratio"] >= .90
        assert body["groups"][0]["primary_alert"]["service"] == "rabbitmq"
        assert client.post(url, json=alert(13, "unrelated", 20).model_dump()).is_success
        assert client.post(url, json={"alerts": []}).status_code == 422
        assert client.post(url, json={**batch[0], "scenario_id": "../invalid"}).status_code == 422
        assert client.post(url, json={**batch[0], "fired_at": "bad"}).status_code == 422
    with TestClient(create_app(settings)) as client:
        groups = client.get("/api/v1/incidents/groups").json()
        assert len(groups) == 2 and body["groups"][0] in groups


@pytest.mark.parametrize("offline", [False, True])
def test_triage_sse(settings, offline):
    assert settings.graph_mode == "single"
    body = dict(**alert(1, "gateway", 0).model_dump(), scenario_id="l3_mq_cascade_noise")
    original = MCPClient.query_otel_traces
    def fetch(client, service, *args, **kwargs):
        if offline and not kwargs:
            raise TimeoutError
        return original(client, service, *args, **kwargs)
    with patch.object(MCPClient, "query_otel_traces", fetch), TestClient(create_app(settings)) as client:
        response = client.post("/api/v1/incidents/analyze", json=body)
        events = [SSEEvent.model_validate_json(f[6:]) for f in response.text.strip().split("\n\n")]
        assert events[-1].event == "interrupt_required"
        results = [e.payload for e in events if e.event == "topology_analyzed"]
        if offline:
            assert not results
        else:
            assert results[0]["suspect_roots"][0] == "rabbitmq"
            assert results[0]["propagation_paths"] == [["rabbitmq", "payment", "gateway"]]
        assert not any(e.event in ("agent_delegated", "patch_proposed") for e in events)


def test_live_batch_unrelated_first_and_partial_trace_outage(settings):
    settings.target_mode = "live"
    services = ["billing", "gateway", "order-service", "rabbitmq", "gateway"]
    batch = [alert(i, name, i).model_dump() for i, name in enumerate(services)]

    def query(service):
        if service == "billing":
            raise TimeoutError
        return [dict(traceID="shared", **chain())]

    with patch.object(MCPClient, "query_otel_traces", side_effect=query) as fetch:
        with TestClient(create_app(settings)) as client:
            response = client.post("/api/v1/alerts/ingest", json={"alerts": batch})
            assert response.status_code == 200
            assert fetch.call_count == 4
            groups = response.json()["groups"]
            assert [g["raw_alert_count"] for g in groups] == [1, 4]
            assert groups[1]["primary_alert"]["service"] == "rabbitmq"
