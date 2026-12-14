from unittest.mock import Mock, patch

import pytest

from app.config import Settings
from app.mcp_server.client import MCPClient
from app.mcp_server.server import create_server
from app.mcp_server.tools import logs

SCENARIOS = ["l1_order_npe", "l2_mysql_slow_lock", "l3_mq_cascade_noise"]


@pytest.fixture(params=SCENARIOS)
def client(request, tmp_path):
    return MCPClient(Settings(target_mode="mock", mock_scenario=request.param,
                              artifact_dir=tmp_path))


@pytest.mark.asyncio
async def test_fastmcp(client):
    server = create_server(client)
    service = client.fixture["service"]
    calls = {
        "query_prometheus": {"query": "http_p99_ms"},
        "query_otel_traces": {"service": service},
        "fetch_container_logs": {"container": service},
        "get_git_recent_diff": {},
        "inspect_mysql_readonly": {"sql": "SHOW PROCESSLIST"},
    }
    assert {t.name for t in await server.list_tools()} == set(calls)
    for name, args in calls.items():
        result = await server.call_tool(name, args)
        assert result


def test_snapshot(client):
    service = client.fixture["service"]
    snap = client.gather_golden_snapshot(service)
    assert snap == client.gather_golden_snapshot(service)
    assert snap["end"] - snap["start"] == 180
    assert snap["container_health"]["status"] == "running"
    assert len(snap["commits"]) == 3 and "diff" not in snap["commits"][0]
    assert all(len(m["values"]) == 13 for m in snap["metrics"])
    assert client.get_git_recent_diff(1)[0]["diff"].startswith("---")
    assert client.query_prometheus("http_p99_ms")[0]["value"][0] == snap["end"]


def test_replay(client):
    service = client.fixture["service"]
    traces = client.query_otel_traces(service)
    assert len(traces) == 20
    stats = client.fetch_container_logs(service)
    raw = client.store.load(stats["artifact_id"]).decode()
    assert traces[0]["traceID"] in raw and traces[0]["traceID"] not in stats["summary"]
    assert stats["line_count"] == 720 and stats["reduction"] > .8
    assert client.fetch_container_logs(service, limit=4)["line_count"] == 4
    rows = client.inspect_mysql_readonly("SHOW PROCESSLIST;")
    scenario = client.settings.mock_scenario
    if scenario == SCENARIOS[0]:
        assert "NullPointerException" in stats["summary"]
        assert "coupon" in client.get_git_recent_diff()[0]["diff"]
    elif scenario == SCENARIOS[1]:
        assert not client.query_otel_traces(service, errors_only=True)
        assert client.query_otel_traces(service, min_duration_ms=4000)
        assert rows[-1]["State"] == "Waiting for row lock"
        assert client.inspect_mysql_readonly(
            "EXPLAIN SELECT * FROM orders WHERE buyer_id=42")[0]["type"] == "ALL"
    else:
        assert all(s in stats["summary"] for s in ["RabbitMQ", "callback", "upstream"])
        assert client.query_prometheus("rabbitmq_messages_ready")[0]["value"][1] == "38400"
        for svc in ["payment", "rabbitmq"]:
            assert traces[0]["traceID"] in client.store.load(
                client.fetch_container_logs(svc)["artifact_id"]).decode()


def test_limits(client):
    for tool, args in [
        (client.query_prometheus, ("up", 0, 3601)),
        (client.query_otel_traces, ("order", 1, 2, 21)),
        (client.fetch_container_logs, ("order", 1, 2, 10001)),
        (client.get_git_recent_diff, (11,)),
        (client.inspect_mysql_readonly, ("SHOW PROCESSLIST; DROP TABLE t",)),
    ]:
        with pytest.raises(ValueError):
            tool(*args)


def test_live_adapters(tmp_path):
    live = MCPClient(Settings(target_mode="live", artifact_dir=tmp_path))
    with patch("httpx.get") as get:
        get.return_value.json.return_value = {"status": "success", "data": {"result": []}}
        assert live.query_prometheus("up", 0, 3600) == []
        assert get.call_args.kwargs["timeout"] == 5
        assert get.call_args.args[0].endswith("/query_range")
        get.return_value.json.return_value = {"data": [{}] * 22}
        assert len(live.query_otel_traces("order", 1, 2)) == 20
        assert get.call_args.kwargs["params"]["start"] == 1000000
    with patch.object(logs, "_client") as docker:
        container = docker.return_value.containers.get.return_value
        container.logs.return_value = b"a\nb\nc"
        assert live.fetch_container_logs("order", limit=2)["line_count"] == 2
        docker.return_value.close.assert_called_once()
    with patch("subprocess.run", side_effect=[Mock(stdout="abc\t100\tfix\n"),
                                             Mock(stdout="patch")]) as run:
        assert live.get_git_recent_diff(1)[0]["diff"] == "patch"
        assert [c.args[0][2] for c in run.call_args_list] == ["log", "show"]
