import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from app.api import evals

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from chaos import eval_runner as runner


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://provider.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "offline-only")
    monkeypatch.setenv("TOKEN_BUDGET", "24000")
    with patch("socket.socket.connect", side_effect=AssertionError("network forbidden")) as network:
        yield
        network.assert_not_called()


def run(tmp_path, monkeypatch, *args):
    output = tmp_path / "eval_report.json"
    monkeypatch.setattr(sys, "argv", ["eval_runner.py", "--output", str(output), *args])
    runner.main()
    monkeypatch.setattr(evals, "REPORT", output)
    report = json.loads(output.read_text(encoding="utf8"))
    assert evals.latest().model_dump(exclude_none=True) == report
    return report


def test_compare_v3(tmp_path, monkeypatch):
    with patch("httpx.post", side_effect=AssertionError("unexpected provider call")) as post:
        data = run(tmp_path, monkeypatch, "--mode", "mock", "--limit", "3", "--compare-v3")
        post.assert_not_called()
    assert data["source"] == "demo_preview"
    comp = data["v3_comparison"]
    assert [c["level"] for c in comp["cases"]] == ["L1", "L2", "L3"]
    assert [c["id"] for c in comp["cases"]] == [c["id"] for c in data["cases"]]
    for key in ("v2", "v3"):
        rows = [c[key] for c in comp["cases"]]
        assert comp[key]["top1_accuracy"] == pytest.approx(100 * sum(r["correct"] for r in rows) / 3)
        assert comp[key]["l3_top1_accuracy"] == 100 * rows[-1]["correct"]
        assert comp[key]["avg_steps"] == pytest.approx(sum(r["steps"] for r in rows) / 3)
        assert comp[key]["avg_input_tokens"] == pytest.approx(sum(r["input_tokens"] for r in rows) / 3)
    counts = Counter(s for row in comp["cases"] for s in row["v3"]["dispatches"])
    assert set(counts) == {"telemetry_agent", "code_fix_agent", "data_infra_agent"}
    assert comp["specialist_dispatch"] == counts
    assert comp["storm"] == dict(scenarios=1, raw_alert_count=12, incident_group_count=1,
                                 noise_reduction_ratio=pytest.approx(11/12))
    assert comp["cases"][-1]["storm"]["primary_service"] == "rabbitmq"
    table = (tmp_path / "eval_report.md").read_text(encoding="utf8")
    assert all(word in table for word in ("91.67%", "OpsGraph V2", "OpsGraph V3", *counts))


def test_storm_counts_real_groups_not_a_fixed_ratio(tmp_path, monkeypatch):
    from app.schemas.state import ServiceNode, TopologyAnalysis

    # No known edges: gateway, payment and rabbitmq only merge within each service.
    isolated = TopologyAnalysis(nodes=[ServiceNode(service=s) for s in ("gateway", "payment", "rabbitmq")])
    with patch.object(runner, "fetch_topology", return_value=isolated):
        data = run(tmp_path, monkeypatch, "--compare-v3", "--limit", "3")
    storm = data["v3_comparison"]["storm"]
    assert storm["raw_alert_count"] == 12
    assert storm["incident_group_count"] == 3
    assert storm["noise_reduction_ratio"] == .75


def test_no_l3_not_reported_as_zero(tmp_path, monkeypatch):
    comp = run(tmp_path, monkeypatch, "--compare-v3", "--limit", "1")["v3_comparison"]
    assert comp["storm"]["noise_reduction_ratio"] is None
    assert comp["v3"]["l3_top1_accuracy"] is None


@pytest.mark.parametrize("mode", ["single", "multi_agent"])
def test_real_router_with_mocked_http(mode, tmp_path, monkeypatch):
    seen = []
    def provider(url, **kwargs):
        assert url == "https://provider.invalid/v1/chat/completions"
        assert 0 < kwargs["json"]["max_tokens"] <= 1024
        system, user = kwargs["json"]["messages"]
        assert not any(s in user["content"] for s in (*runner.BASE.values(),
                       "expected_root_cause_category", "expected_keywords", "injection_spec"))
        schema = json.loads(system["content"].split("matching ", 1)[1])["title"]
        seen.append(schema)
        data = json.loads(user["content"])
        h = dict(id="H1", title="Timeout", category="db", priority=1, verification_plan="logs")
        action = dict(tool_name="fetch_container_logs", args={"container": data.get("service")})
        if schema == "Delegation" and data["alert"]["title"] == "HTTP 504":
            assert len(data["correlated_alerts"]) == 11
        reply = {
            "Prediction": dict(category="db", reason="latency"),
            "Plan": dict(hypotheses=[h], calls=[action]),
            "Delegation": dict(specialist="telemetry_agent", reason="inspect logs"),
            "SpecialistAction": dict(hypothesis=h, **action),
            "Finding": dict(summary="database slow"),
            "Verdict": dict(verdict="sufficient", feedback="ok"),
            "RCAReport": dict(status="confirmed", root_cause_category="db", root_cause_summary="lock",
                              confidence=.8, cited_evidence_ids=["E1"]),
        }[schema]
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices": [{"message": {"content": json.dumps(reply)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20}})
    with patch("httpx.post", side_effect=provider):
        report = run(tmp_path, monkeypatch, "--mode", "llm-replay", "--limit", "3", "--graph-mode", mode)
    assert report["source"] == "backend_live"
    live = report["llm_replay"]
    assert live["graph_mode"] == mode and live["total_tokens"] == 120 * len(seen)
    if mode == "multi_agent":
        assert seen.count("Delegation") == seen.count("SpecialistAction") == 3
        assert "Plan" not in seen and live["cases"][-1]["dispatches"] == ["telemetry_agent"]
    else:
        assert seen.count("Plan") == 3 and "Delegation" not in seen

