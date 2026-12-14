import json
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.llm.router import Router
from app.main import create_app
from app.observability.tracer import OpsTracer

API = "/api/v1"
INCIDENT = dict(thread_id="inc-7", scenario_id="l3_mq_cascade_noise", service="order-service",
                title="checkout timeout", fired_at="2026-12-14T10:00:00Z", alert_id="A7")
SUMMARY = {"trace_id", "trace_url", "fast_tokens", "reasoning_tokens",
           "total_cost_usd", "langfuse_enabled"}


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, target_mode="mock", checkpoint_db=str(tmp_path / "graph.db"),
                    trace_db=tmp_path / "timeline.db", artifact_dir=tmp_path / "artifacts",
                    memory_db=tmp_path / "memory.db", langfuse_public_key="", langfuse_secret_key="",
                    fast_model_cost_per_1k=.002, reasoning_model_cost_per_1k=.013)


def summary(client, resume=False):
    path = "/incidents/inc-7/approve" if resume else "/incidents/analyze"
    response = client.post(API + path, json={"approved": True} if resume else INCIDENT)
    assert response.status_code == 200
    frames = [json.loads(f[6:]) for f in response.text.strip().split("\n\n")]
    assert frames[-1]["event"] == ("rca_completed" if resume else "interrupt_required")
    assert all(f["event"] != "error" for f in frames)
    event, = [f for f in frames if f["event"] == "trace_summary"]
    assert event == frames[-2] and set(event["payload"]) == SUMMARY
    return event["payload"]


def test_sqlite_timeline_across_restart(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get(API + "/traces/missing").status_code == 404
        before = summary(client)
        assert not before["langfuse_enabled"] and before["trace_url"] is None
        assert before["fast_tokens"] > 0 and before["reasoning_tokens"] > 0
        trace = client.get(API + "/traces/inc-7").json()
        assert {key: trace[key] for key in SUMMARY} == before
        assert trace["scenario_id"] == INCIDENT["scenario_id"]
        spans = trace["spans"]
        assert {s["kind"] for s in spans} == {"node", "llm_generation", "tool_call"}
        assert all(s["latency_ms"] >= 0 for s in spans)
        assert any(s["name"] == "run_python_sandbox" for s in spans)
        assert any(s["status"] == "interrupted" for s in spans)
        assert all(s["parent_id"] in {p["span_id"] for p in spans}
                   for s in spans if s["kind"] != "node")
        for tier, rate in [("fast", .002), ("reasoning", .013)]:
            gens = [s for s in spans if s["model_tier"] == tier]
            tokens = sum(s["prompt_tokens"] + s["completion_tokens"] for s in gens)
            assert before[tier + "_tokens"] == tokens
            assert trace["cost_by_tier_usd"][tier] == pytest.approx(rate * tokens / 1000)
        assert sum(trace["cost_by_tier_usd"].values()) == pytest.approx(before["total_cost_usd"])
    with TestClient(create_app(settings)) as client:
        assert summary(client, True) == before
        after = client.get(API + "/traces/inc-7").json()
        assert after["spans"][:len(spans)] == spans
        assert after["spans"][-1]["name"] == "memory_commit"
    with closing(sqlite3.connect(settings.trace_db)) as db:
        assert db.execute("SELECT count(*) FROM traces").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM spans").fetchone() == (len(after["spans"]),)


def test_provider_counts_and_failed_parse(settings):
    settings.target_mode = "live"
    settings.llm_api_key = SecretStr("test")
    tracer = OpsTracer(settings)
    router = Router(settings)
    state = {"thread_id": "measured", "trace_id": "a"*32}
    with patch("app.llm.router.httpx.post") as post:
        with pytest.raises(ValueError), tracer.node("test", state, {}):
            for task, content, usage in [
                ("extract", '{"summary":"ok"}', {"prompt_tokens": 19, "completion_tokens": 4}),
                ("critic", "invalid", {"prompt_tokens": 23, "completion_tokens": 5})]:
                post.return_value.json.return_value = {
                    "choices": [{"message": {"content": content}}], "usage": usage}
                router.ask(task, {})
    trace = tracer.read("measured")
    assert (trace["fast_tokens"], trace["reasoning_tokens"]) == (23, 28)
    assert trace["total_cost_usd"] == pytest.approx((23*.002 + 28*.013)/1000)
    assert trace["spans"][-1]["status"] == "error"
    assert trace["spans"][-1]["usage_source"] == "provider"


@pytest.mark.parametrize("fault", ["none", "missing_sdk", "network", "flush"])
def test_langfuse(settings, fault):
    settings.langfuse_public_key = "pk-example"
    settings.langfuse_secret_key = SecretStr("sk-example")
    settings.langfuse_host = "https://example.invalid"
    factory = MagicMock()
    sdk = factory.return_value
    sdk.get_trace_url.return_value = "https://example.invalid/trace/7"
    if fault == "network":
        sdk.auth_check.side_effect = TimeoutError()
    if fault == "flush":
        sdk.flush.side_effect = ConnectionError()
    module = None if fault == "missing_sdk" else SimpleNamespace(Langfuse=factory)
    with patch.dict(sys.modules, langfuse=module), TestClient(create_app(settings)) as client:
        first = summary(client)
        trace = client.get(API + "/traces/inc-7").json()
        assert trace["spans"] and trace["fast_tokens"] == first["fast_tokens"]
        assert "sk-example" not in json.dumps(trace)
        assert first["langfuse_enabled"] is (fault == "none")
        if fault == "none":
            assert first["trace_url"] == sdk.get_trace_url.return_value
            root = sdk.start_observation.return_value
            assert sdk.start_observation.call_args.kwargs["trace_context"]["trace_id"] == first["trace_id"]
            assert root.update_trace.call_args.kwargs["metadata"]["scenario_id"] == INCIDENT["scenario_id"]
            calls = root.start_observation.return_value.start_observation.call_args_list
            gens = [c.kwargs for c in calls if c.kwargs["as_type"] == "generation"]
            assert sum(g["usage_details"]["total"] for g in gens) == first["fast_tokens"] + first["reasoning_tokens"]
            assert sum(g["cost_details"]["total"] for g in gens) == pytest.approx(first["total_cost_usd"])
            sdk.flush.assert_called_once()
        else:
            assert first["trace_url"] is None
        assert summary(client, True)["trace_id"] == first["trace_id"]

