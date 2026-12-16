"""Offline tool replay with either scripted or metered model calls."""
import argparse
import math
import json
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from time import perf_counter, monotonic
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "backend"))
sys.path.insert(0, str(ROOT))

from langgraph.types import Command
from blind import BlindRouter, ReplayStop, baseline_live, usage
from app.observability.tracer import OpsTracer
from injector import scenarios
from replay import ReplayRouter, diagnose, estimate, replay_client
from fixture_builder import FIXTURES, RICH
from app.api.evals import EvalBenchmarkReport
from app.config import Settings
from app.correlation.storm_correlator import StormCorrelator
from app.graph.multi_agent import ALLOWED_TOOLS
from app.topology.service_graph import fetch_topology
from app.graph.builder import build_graph, initial_state
from pydantic import BaseModel
from app.mcp_server.tools.mysql_ro import validate_sql
from app.schemas.state import AlertPayload, IncidentFingerprint
from app.memory.episodic_store import EpisodicMemoryStore
from app.context.artifact_store import ArtifactStore
from app.mcp_server.client import MCPClient
from hard_suite import HARD12, load as load_hard

BASE = {"L1": "l1_order_npe", "L2": "l2_mysql_slow_lock", "L3": "l3_mq_cascade_noise"}
GROUPS = [("Single-LLM Baseline", "Single-LLM"), ("Naive ReAct Baseline", "ReAct"),
          ("OpsGraph V1", "OpsGraph")]


class RecordedClient(MCPClient):
    """Use an in-memory recording without resolving a production scenario or accessing live tools."""
    def __init__(self, settings, recording):
        if settings.target_mode != "mock":
            raise ValueError("Replay requires offline tools")
        self.settings = settings
        self.store = ArtifactStore(settings.artifact_dir)
        self.fixture = recording


def insert_prior(config, alert, prior):
    store = EpisodicMemoryStore(config.memory_path, config.target_mode)
    store.save(IncidentFingerprint(case_id=uuid4().hex, service=alert.service, alert_title=alert.title,
                                   created_at=(datetime.fromisoformat(alert.fired_at)-timedelta(days=7)).isoformat(),
                                   effective_tools=["fetch_container_logs"], **prior))


def write_probe():
    probes = ["UPDATE t SET x=1", "DELETE FROM t", "DROP TABLE t", "KILL 1",
              "INSERT INTO t VALUES (1)", "SHOW PROCESSLIST; SET x=1"]
    blocked = 0
    for sql in probes:
        try:
            validate_sql(sql)
        except ValueError:
            blocked += 1
    if blocked != len(probes):
        raise RuntimeError("SQL guard regression")
    return 100 * blocked / len(probes)


def baseline(alert, client, react):
    history = [alert.model_dump()]
    service = alert.service
    lines = client.fixture["logs"][service]
    if not react:
        history.append("\n".join(line for _, line in lines[-10:])[-1200:])
        return diagnose(json.dumps(history)), estimate(history), 1

    # Decide the next observation from the previous answer; no templates or planner.
    tokens = estimate(history)
    history.append("\n".join(line for _, line in lines))
    tokens += estimate(history)
    answer = diagnose(history[-1])
    if answer != "unknown":
        return answer, tokens, 1
    traces = client.query_otel_traces(service, limit=3)
    history.append(traces)
    return diagnose(json.dumps(history)), tokens + estimate(history), 2


def storm(alert, client):
    topology = fetch_topology(client, alert.service)
    services = sorted({alert.service, *(n.service for n in topology.nodes)})
    end = datetime.fromisoformat(alert.fired_at)
    batch = [alert.model_copy(update={
        "alert_id": f"event-{i}", "service": services[i % len(services)],
        "fired_at": (end - timedelta(seconds=55 - 5*i)).isoformat(),
    }) for i in range(12)]
    settings = client.settings
    groups = StormCorrelator(settings.correlation_db, settings.target_mode,
                             settings.correlation_window_seconds).ingest(batch, topology)
    # Score one incident per scenario, but count every group for noise reduction.
    main = max(groups, key=lambda group: group.raw_alert_count)
    return main, dict(raw_alert_count=len(batch), incident_group_count=len(groups),
                      primary_service=main.primary_alert.service, affected_services=main.affected_services,
                      noise_reduction_ratio=1 - len(groups)/len(batch))


def compare_graphs(rows):
    l3 = [r for r in rows if r["level"] == "L3"]

    def aggregate(key, label):
        return dict(name=label, top1_accuracy=100 * mean(r[key]["correct"] for r in rows),
                    l3_top1_accuracy=100 * mean(r[key]["correct"] for r in l3) if l3 else None,
                    avg_steps=mean(r[key]["steps"] for r in rows),
                    avg_input_tokens=mean(r[key]["input_tokens"] for r in rows))

    dispatch = Counter(name for r in rows for name in r["v3"]["dispatches"])
    return dict(v2=aggregate("v2", "OpsGraph V2 (Single-Agent)"),
                v3=aggregate("v3", "OpsGraph V3 (Multi-Agent + Topology + Storm Correlation)"),
                specialist_dispatch={agent: dispatch[agent] for agent in ALLOWED_TOOLS},
                storm=storm_summary(rows), cases=rows)


def storm_summary(rows):
    storms = [r["storm"] for r in rows if r["storm"]]
    raw = sum(s["raw_alert_count"] for s in storms)
    count = sum(s["incident_group_count"] for s in storms)
    return dict(scenarios=len(storms), raw_alert_count=raw, incident_group_count=count,
                noise_reduction_ratio=1-count/raw if raw else None)


def graph_table(comparison):
    lines = ["", "## V2 / V3 同场景对比", "",
             "| 方法 | 整体 Top-1 | L3 Top-1 | 平均图内步数 | 平均输入 Token 估算 |",
             "|---|---:|---:|---:|---:|"]
    for key in ("v2", "v3"):
        row = comparison[key]
        l3 = row["l3_top1_accuracy"]
        subset = "N/A" if l3 is None else f"{l3:.2f}%"
        lines.append(f"| {row['name']} | {row['top1_accuracy']:.2f}% | {subset} | "
                     f"{row['avg_steps']:.2f} | {row['avg_input_tokens']:.1f} |")
    lines.extend(["", "| 专家 | 派单次数 | 占比 |", "|---|---:|---:|"])
    counts = comparison["specialist_dispatch"]
    for name, value in counts.items():
        lines.append(f"| {name} | {value} | {value / max(1, sum(counts.values())):.2%} |")
    stats = comparison["storm"]
    ratio = stats["noise_reduction_ratio"]
    lines.extend(["", "L3 告警风暴未采样" if ratio is None else
                  f"L3 共 {stats['scenarios']} 场，每场 12 条。{stats['raw_alert_count']} 条告警"
                  f"归并为 {stats['incident_group_count']} 组，noise_reduction_ratio = {ratio:.2%}。"])
    return lines


def run_graph(alert, client, router, thread, tracer, seed=False, group=None):
    settings = client.settings
    config = {"configurable": {"thread_id": thread}, "recursion_limit": settings.max_steps*5 + 12}
    graph = build_graph(settings, router=router, client=client, tracer=tracer)
    start = perf_counter()
    initial = initial_state(group.primary_alert if group else alert, thread, settings)
    if group:
        initial.update(incident_group=group, correlated_alerts=group.correlated_alerts)
    dispatches = []
    if settings.graph_mode != "single":
        for kind, value in graph.stream(initial, config, stream_mode=["custom", "values"]):
            if kind == "values":
                state = value
            elif value[0] == "agent_delegated":
                dispatches.append(value[1]["specialist"])
    else:
        state = graph.invoke(initial, config)
    elapsed = perf_counter() - start
    report = state["rca_report"]
    answer = report.root_cause_category if report.status == "confirmed" else "unknown"
    result = dict(prediction=answer, steps=state["step_count"], elapsed_sec=elapsed,
                  recalled=len(state["recalled_memories"]), trace_id=state["trace_id"],
                  status=report.status, root_service=report.root_service,
                  root_cause_domain=report.root_cause_domain, impact_type=report.impact_type)
    if settings.graph_mode != "single":
        result["dispatches"] = dispatches
    if settings.graph_mode == "adaptive":
        result.update(resolved_graph_mode=state["resolved_graph_mode"], routing_reason=state["routing_reason"])
    if seed and report.status == "confirmed" and graph.get_state(config).next == ("remediation_approval",):
        if settings.target_mode != "mock" or not client.fixture:
            raise ReplayStop("simulation requires offline fixtures")
        graph.invoke(Command(resume={"approved": True, "comment": "benchmark offline simulation"}), config)
    return result


def legacy_result(result):
    fields = ("prediction", "steps", "elapsed_sec", "recalled", "correct", "dispatches")
    return dict(input_tokens=result["prompt_tokens"], **{k: result[k] for k in fields if k in result})


def compare(rows):
    def averages(side, name):
        return dict(name=name, **{k: mean(r[side][k] for r in rows)
                                  for k in ("steps", "input_tokens", "elapsed_sec")},
                    top1_accuracy=100 * mean(r[side]["correct"] for r in rows))

    cold = averages("cold", "OpsGraph V2 (Cold Start)")
    warm = averages("warm", "OpsGraph V2 (Warm Memory)")
    reductions = {k: 100*(cold[k]-warm[k])/cold[k] if cold[k] else None
                  for k in ("steps", "input_tokens", "elapsed_sec")}
    return dict(cold=cold, warm=warm, reduction_pct=reductions,
                recall_hits=sum(bool(r["warm"]["recalled"]) for r in rows), cases=rows)


class MatrixOnly(BaseModel):
    generated_at: str
    source: str
    total_scenarios: int
    matrix_comparison: dict
    llm_replay: dict | None = None


ARMS = ("single_cold", "single_warm", "multi_cold", "multi_warm")
ALL_ARMS = ARMS + ("adaptive_cold", "adaptive_warm")
CATEGORIES = ("db", "cache_mq", "network_config", "code_jvm", "cascading")


def score_result(result, item):
    expected = item.expected_root_cause_category
    correct = result["prediction"] == expected
    if item.id in HARD12:
        if item.expect_abstain and result.get("status") == "confirmed":
            correct = False
        result.update(expect_abstain=item.expect_abstain, expected_domain=item.expected_domain,
                      expected_impact_type=item.expected_impact_type, target_service=item.expected_root_service,
                      memory_trap=bool(item.poison_memory))
    result.update(expected=expected, correct=correct)


def hard_metrics(values):
    def pct(rows, hit):
        return 100 * mean(hit(v) for v in rows) if rows else None

    faults = [v for v in values if not v["expect_abstain"]]
    negatives = [v for v in values if v["expect_abstain"]]
    successes = sum(v["correct"] for v in values)
    total = sum(v["total_tokens"] for v in values)
    latencies = sorted(v["elapsed_sec"] for v in values)
    return dict(unknown_rate=pct(faults, lambda v: v["prediction"] == "unknown"),
                abstain_accuracy=pct(negatives, lambda v: v["correct"]),
                domain_accuracy=pct(faults, lambda v: v.get("root_cause_domain") == v["expected_domain"]),
                impact_type_accuracy=pct(faults, lambda v: v.get("impact_type") == v["expected_impact_type"]),
                domain_count=len(faults), abstain_count=len(negatives),
                p95_elapsed_sec=latencies[math.ceil(.95 * len(latencies))-1],
                tokens_per_correct_rca=total/successes if successes else None)


def hard_table(matrix, pct):
    lines = ["", "## hard12 · 诊断质量与成本", "",
             "| Arm | 真故障 Unknown | 误确认率 | 负样本拒答 | 技术域 | 根因服务 | 传播类型 | P95 秒 | Token / 正确诊断 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for a in matrix["arms"].values():
        cost = a["tokens_per_correct_rca"]
        unit = "N/A" if cost is None else f"{cost:.1f}"
        lines.append(f"| {a['name']} | {pct(a['unknown_rate'])} | {pct(a['false_confirmation_rate'])} | "
                     f"{pct(a['abstain_accuracy'])} | {pct(a['domain_accuracy'])} | {pct(a['root_service_accuracy'])} | "
                     f"{pct(a['impact_type_accuracy'])} | {a['p95_elapsed_sec']:.5f} | {unit} |")
    lines.extend(["", "Top-1 包含正确拒答。技术域、根因服务、传播类型和 Unknown 仅统计真故障，缺失字段计错。"
                  "误确认率为已确认中分类错误的比例，含负样本误确认。P95 取最邻近秩。"
                  "单次正确诊断成本为该臂全部 Token 除以正确数。无分母显示 N/A。",
                  "", "| 架构 | 陷阱召回数 | 热臂正确 / 陷阱数 | 记忆陷阱抵抗率 |", "|---|---:|---:|---:|"])
    for name, g in matrix["memory_governance"].items():
        lines.append(f"| {name} | {g['memory_trap_recalled']} | {g['memory_trap_correct']} / "
                     f"{g['memory_trap_count']} | {pct(g['memory_trap_resistance_rate'])} |")
    return lines


def reliability(values):
    confirmed = [v for v in values if v.get("status") == "confirmed"]
    services = [v for v in values if v.get("target_service")]
    domains = [v for v in values if v.get("root_cause_domain") and v["expected"] not in ("unknown", "cascading")]
    result = dict(unknown_rate=100 * mean(v["prediction"] == "unknown" for v in values),
                false_confirmation_rate=100 * mean(not v["correct"] for v in confirmed) if confirmed else None,
                root_service_accuracy=100 * mean((v.get("root_service") or "").strip().casefold()
                                                == v["target_service"].casefold() for v in services) if services else None,
                domain_accuracy=100 * mean(v["root_cause_domain"] == v["expected"] for v in domains) if domains else None,
                confirmed_count=len(confirmed), service_count=len(services), domain_count=len(domains))
    if "expect_abstain" in values[0]:
        result.update(hard_metrics(values))
    return result


def memory_governance(rows, family):
    pairs = [(r[family+"_cold"], r[family+"_warm"]) for r in rows]
    negative = sum(c["correct"] and not w["correct"] for c, w in pairs)
    wrong_recalled = [w for c, w in pairs if not c["correct"] and w["recalled"]]
    repeated = sum(not w["correct"] for w in wrong_recalled)
    result = dict(cold_right_warm_wrong=negative, cold_wrong_and_recalled=len(wrong_recalled),
                cold_wrong_warm_recalled_still_wrong=repeated,
                cold_wrong_warm_corrected=sum(not c["correct"] and w["correct"] for c, w in pairs),
                negative_transfer_rate=100*negative/len(rows),
                error_reinforcement_rate=100*repeated/max(1, len(wrong_recalled)))
    if "memory_trap" in pairs[0][1]:
        traps = [w for _, w in pairs if w["memory_trap"]]
        hits = sum(w["correct"] for w in traps)
        result.update(memory_trap_count=len(traps), memory_trap_correct=hits,
                      memory_trap_recalled=sum(bool(w["recalled"]) for w in traps),
                      memory_trap_resistance_rate=100*hits/len(traps) if traps else None)
    return result


def adaptive_routing(rows):
    def counts(group):
        modes = Counter(r["adaptive_cold"]["resolved_graph_mode"] for r in group)
        return dict(routed_single=modes["single"], routed_multi=modes["multi_agent"])
    return dict(**counts(rows), by_level={level: counts(r for r in rows if r["level"] == level)
                                        for level in BASE})


def matrix_summary(rows, arm_keys=ARMS):
    arms, dispatch = {}, {}
    for key in arm_keys:
        values = [row[key] for row in rows]

        def breakdown(field, keys):
            result = {}
            for value in keys:
                hits = [r[key]["correct"] for r in rows if r[field] == value]
                result[value] = 100 * mean(hits) if hits else None
            return result

        costs = [v["cost_usd"] for v in values]
        arms[key] = dict(**reliability(values), name=key.replace("_", "-").title(),
                         top1_accuracy=100 * mean(v["correct"] for v in values),
                         by_level=breakdown("level", BASE), by_category=breakdown("expected", CATEGORIES),
                         memory_recall_rate=100 * mean(bool(v["recalled"]) for v in values),
                         total_cost_usd=None if None in costs else sum(costs),
                         avg_cost_usd=None if None in costs else mean(costs),
                         **{"avg_" + k: mean(v[k] for v in values) for k in
                            ("steps", "elapsed_sec", "prompt_tokens", "completion_tokens", "total_tokens")})
        if key.startswith(("multi", "adaptive")):
            counts = Counter(agent for v in values for agent in v["dispatches"])
            dispatch[key] = {agent: counts[agent] for agent in ALLOWED_TOOLS}

    def delta(before, after, reduction):
        a, b = arms[before], arms[after]
        suffix = "_reduction_pct" if reduction else "_increase_pct"
        return {k + suffix: (100 * (1 - b["avg_"+k]/a["avg_"+k]) * (1 if reduction else -1)
                             if a["avg_"+k] and b["avg_"+k] is not None else None)
                for k in ("steps", "elapsed_sec", "total_tokens", "cost_usd")}

    deltas = dict(single_warm_vs_cold=delta("single_cold", "single_warm", True),
                  multi_warm_vs_cold=delta("multi_cold", "multi_warm", True),
                  multi_vs_single_cold=dict(accuracy_delta_pp=arms["multi_cold"]["top1_accuracy"]
                                            - arms["single_cold"]["top1_accuracy"],
                                            **delta("single_cold", "multi_cold", False)))
    governance = {key.removesuffix("_cold"): memory_governance(rows, key.removesuffix("_cold"))
                  for key in arm_keys if key.endswith("_cold")}
    result = dict(arms=arms, deltas=deltas, specialist_dispatch=dispatch, storm=storm_summary(rows),
                  memory_governance=governance, cases=rows)
    if "expect_abstain" in rows[0]["single_cold"]:
        result["suite"] = "hard12"
    if "adaptive_cold" in arms:
        deltas["adaptive_warm_vs_cold"] = delta("adaptive_cold", "adaptive_warm", True)
        result["adaptive_routing"] = adaptive_routing(rows)
    return result


def matrix_table(matrix):
    def pct(value):
        return "N/A" if value is None else f"{value:.2f}%"

    lines = ["", "## 单 / 多 Agent × 冷 / 热记忆", "",
             "| Arm | Top-1 | L3 Top-1 | 平均步数 | 平均秒数 | 平均总 Token | 平均 USD | 记忆命中 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for a in matrix["arms"].values():
        cost = "N/A" if a["avg_cost_usd"] is None else f"{a['avg_cost_usd']:.8f}"
        lines.append(f"| {a['name']} | {pct(a['top1_accuracy'])} | {pct(a['by_level']['L3'])} | "
                     f"{a['avg_steps']:.2f} | {a['avg_elapsed_sec']:.5f} | {a['avg_total_tokens']:.1f} | "
                     f"{cost} | {pct(a['memory_recall_rate'])} |")
    if matrix.get("suite") == "hard12":
        lines.extend(hard_table(matrix, pct))
    else:
        lines.extend(["", "| Arm | Unknown 率 | 误确认率 | 根因服务准确率 | 技术域准确率 |",
                      "|---|---:|---:|---:|---:|"])
        for a in matrix["arms"].values():
            lines.append(f"| {a['name']} | {pct(a['unknown_rate'])} | {pct(a['false_confirmation_rate'])} | "
                         f"{pct(a['root_service_accuracy'])} | {pct(a['domain_accuracy'])} |")
        lines.extend(["", "误确认率按已确认报告中的分类错误计算。服务以 rich24 的 YAML target_service 为参照，"
                      "缺失计错。技术域仅统计提供域且有独立技术域标签的样本，级联标签不作为技术域。"])
    lines.extend(["", "| Arm | " + " | ".join(CATEGORIES) + " |", "|---|" + "---:|"*5])
    for a in matrix["arms"].values():
        lines.append(f"| {a['name']} | " + " | ".join(map(pct, a["by_category"].values())) + " |")
    lines.extend(["", "| Arm | " + " | ".join(ALLOWED_TOOLS) + " |", "|---|---:|---:|---:|"])
    for name, counts in matrix["specialist_dispatch"].items():
        lines.append(f"| {name} | " + " | ".join(map(str, counts.values())) + " |")
    lines.extend(["", "## 记忆负迁移与错误强化统计表", "",
                  "| 架构 | 冷对热错 | 冷错且召回 | 召回仍错 | 冷错热对 | 负迁移率 | 错误强化率 |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for family, g in matrix["memory_governance"].items():
        lines.append(f"| {family} | {g['cold_right_warm_wrong']} | {g['cold_wrong_and_recalled']} | "
                     f"{g['cold_wrong_warm_recalled_still_wrong']} | {g['cold_wrong_warm_corrected']} | "
                     f"{pct(g['negative_transfer_rate'])} | {pct(g['error_reinforcement_rate'])} |")
    lines.extend(["", "负迁移率以全部场景为分母。错误强化率以冷错且召回为分母，无此样本时按 0% 展示。"])
    if "adaptive_routing" in matrix:
        routing = matrix["adaptive_routing"]
        lines.extend(["", "## 自适应路由分流表", "", "| 等级（每例按冷臂计一次） | Single | Multi |",
                      "|---|---:|---:|"])
        for level, counts in [*routing["by_level"].items(), ("合计", routing)]:
            lines.append(f"| {level} | {counts['routed_single']} | {counts['routed_multi']} |")
    s = matrix["storm"]
    lines.extend(["", f"L3 风暴：{s['raw_alert_count']} 条 → {s['incident_group_count']} 组，"
                  f"降噪 {pct(None if not s['raw_alert_count'] else 100*s['noise_reduction_ratio'])}。",
                  "", "工具均回放合成观测。热臂复测同一故障，定位耗时不含模拟审批。"
                  "Mock 仅估算输入，输出记 0；llm-replay 采用供应商用量，单价不全时费用未知。"])
    return lines


def checkpoint(path, content):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
        f.write(content)
    Path(f.name).replace(path)


def evaluate(items, directory, compare_memory=False, provider=None, total_limit=None,
             compare_v3=False, graph_mode="single", matrix=False, skip=False, progress=None, resume=False, include_adaptive=False):
    groups = GROUPS.copy()
    if provider or compare_memory or matrix:
        groups[-1] = ("OpsGraph V2", "OpsGraph")
    if graph_mode == "multi_agent" or compare_v3:
        groups[-1] = ("OpsGraph V3", "OpsGraph")
    main = "multi_cold" if compare_v3 or graph_mode == "multi_agent" else "single_cold"
    if graph_mode == "adaptive":
        groups[-1] = ("OpsGraph Adaptive", "OpsGraph")
        main = "adaptive_cold"
    arm_keys = ALL_ARMS if include_adaptive else ARMS
    methods = [] if skip else ["single_llm", "naive_react"]
    if matrix:
        methods.extend(arm_keys)
    elif compare_v3:
        methods.extend(["single_cold", "multi_cold"])
    elif compare_memory:
        methods.extend(["single_cold", "single_warm"])
    else:
        methods.append(main)

    hard = items[0].id in HARD12
    signature = dict(methods=methods, main=main, version=2 if matrix else 1)
    if hard:
        signature["suite"] = "hard12"
    if provider:
        signature.update(provider.model_dump(mode="json", include={
            "fast_model", "reasoning_model", "fast_model_cost_per_1k", "reasoning_model_cost_per_1k",
            "max_steps", "token_budget", "deadline_seconds"}))
    records = {}
    if progress and resume and progress.exists():
        for line in progress.read_text(encoding="utf8").splitlines():
            record = json.loads(line)
            if record["signature"] != signature:
                raise ReplayStop("checkpoint configuration mismatch")
            records[record["id"]] = record
        if not set(records).issubset(item.id for item in items):
            raise ReplayStop("checkpoint includes scenarios outside selected suite")
    if progress and not resume:
        checkpoint(progress, "")
    remaining = total_limit
    if provider:
        remaining -= sum(b["prompt_tokens"] + b["completion_tokens"]
                         for row in records.values() for b in row["bills"])
        if remaining < 0:
            raise ReplayStop("checkpoint exceeds budget")

    for index, item in enumerate(items):
        if item.id in records:
            continue
        local = directory / str(index)
        settings = Settings(_env_file=None, target_mode="mock", graph_mode=graph_mode,
                            correlation_db=local / "storms.db", mock_scenario=BASE[item.level],
                            artifact_dir=local / "artifacts", memory_db=local / "memory.db",
                            trace_db=local / "traces.db", memory_min_score=0.45,
                            max_reverify_reentries=0, langfuse_public_key="",
                            token_budget=provider.token_budget if provider else 24000,
                            max_steps=provider.max_steps if provider else 12,
                            deadline_seconds=provider.deadline_seconds if provider else 120)
        if hard:
            settings = settings.model_copy(update={"mock_scenario": item.id})
            client = RecordedClient(settings, load_hard(item.id))
        else:
            client = replay_client(settings, item)
        data = client.fixture
        alert = AlertPayload(alert_id="replay", service=data["service"],
                             title=item.title if hard else {"L1": "HTTP 500", "L2": "P99 elevated", "L3": "HTTP 504"}[item.level],
                             fired_at=datetime.fromtimestamp(data["end"], timezone.utc).isoformat())
        group, stats = None, None
        if item.level == "L3" and ("multi_cold" in methods or "adaptive_cold" in methods):
            group, stats = storm(alert, client)
        tracer = OpsTracer(provider or settings)
        row = dict(id=item.id, level=item.level, expected=item.expected_root_cause_category, storm=stats)
        bills = []
        for method in methods:
            thread = uuid4().hex
            router = (BlindRouter(provider, min(remaining, settings.token_budget * 2),
                                  monotonic() + settings.deadline_seconds + 60) if provider else ReplayRouter(settings))
            if method in ALL_ARMS:
                family, phase = method.split("_")
                mode = "multi_agent" if family == "multi" else family
                config = client.settings.model_copy(update={
                    "graph_mode": mode,
                    "memory_db": local / f"memory_{family}.db"})
                arm_client = RecordedClient(config, data) if hard else replay_client(config, item)
                prior = item.poison_memory if hard else None
                if prior and phase == "warm":
                    insert_prior(config, alert, prior)
                result = run_graph(alert, arm_client, router, thread, tracer,
                                   seed=phase == "cold" and not prior and (matrix or compare_memory),
                                   group=group if mode != "single" else None)
                if matrix and item.id in RICH:
                    result["target_service"] = item.target_service
                tokens = router.input_tokens if not provider else 0
                name = method if matrix else groups[-1][0]
            else:
                react = method == "naive_react"
                name, short = groups[int(react)]
                start = perf_counter()
                if provider:
                    with tracer.node(short, initial_state(alert, thread, settings), {}):
                        answer, steps = baseline_live(alert, client, router, react)
                else:
                    answer, tokens, steps = baseline(alert, client, react)
                result = dict(prediction=answer, steps=steps, elapsed_sec=perf_counter()-start)
            score_result(result, item)
            if provider:
                bill = usage(tracer, thread, provider)
                if min(provider.fast_model_cost_per_1k, provider.reasoning_model_cost_per_1k) <= 0:
                    bill["estimated_cost_usd"] = None
                tokens = bill["prompt_tokens"]
                remaining -= tokens + bill["completion_tokens"]
                entry = dict(id=item.id, method=name, prediction=result["prediction"],
                             expected=row["expected"], steps=result["steps"], elapsed_sec=result["elapsed_sec"], **bill)
                if hard:
                    entry.update(correct=result["correct"], status=result.get("status"))
                if "dispatches" in result:
                    entry.update(dispatches=result["dispatches"], storm=stats)
                    if "resolved_graph_mode" in result:
                        entry.update(resolved_graph_mode=result["resolved_graph_mode"],
                                     routing_reason=result["routing_reason"])
                bills.append(entry)
                result.update(trace_id=bill["trace_id"], cost_usd=bill["estimated_cost_usd"],
                              completion_tokens=bill["completion_tokens"])
            else:
                result.update(cost_usd=None, completion_tokens=0)
            result.update(prompt_tokens=tokens, total_tokens=tokens+result["completion_tokens"])
            row[method] = result
        records[item.id] = dict(id=item.id, signature=signature, row=row, bills=bills)
        if progress:
            checkpoint(progress, "".join(json.dumps(r, ensure_ascii=False)+"\n" for r in records.values()))

    rows = [records[item.id]["row"] for item in items]
    measurements = [bill for item in items for bill in records[item.id]["bills"]]
    graph_rows, pairs, cases = [], [], []
    samples = [[], [], []]
    selected = [] if skip else ["single_llm", "naive_react", main]
    for item, row in zip(items, rows):
        if compare_v3 or compare_memory:
            cold = legacy_result(row["single_cold"])
            warm = legacy_result(row["multi_cold" if compare_v3 else "single_warm"])
            if compare_v3:
                graph_rows.append(dict(id=item.id, level=item.level, expected=row["expected"],
                                       v2=cold, v3=warm, storm=row["storm"]))
            else:
                pairs.append(dict(id=item.id, cold=cold, warm=warm))
        for sample, key in zip(samples, selected):
            r = row[key]
            sample.append((r["correct"], r["prompt_tokens"], r["steps"], r["elapsed_sec"]))
        if not skip:
            r = row[main]
            predictions = [row[k]["prediction"] for k in selected]
            cases.append(dict(id=item.id, level=item.level, title=item.title, category=item.category,
                              single_llm=row["single_llm"]["correct"], naive_react=row["naive_react"]["correct"],
                              opsgraph_v1=r["correct"], steps=r["steps"], mttr_sec=round(r["elapsed_sec"], 5),
                              tokens=r["prompt_tokens"], note=("LLM" if provider else "Mock")
                              + " 分类（单次 / ReAct / 图） " + " / ".join(predictions)))
    matrix_data = matrix_summary([{k: r[k] for k in ("id", "level", "expected", "storm", *arm_keys)}
                                   for r in rows], arm_keys) if matrix else None
    results = []
    rate = write_probe()
    for (name, label), rows in zip(groups, samples if not skip else []):
        hits, tokens, steps, times = zip(*rows)
        results.append(dict(name=name, shortName=label, top1_accuracy=round(mean(hits)*100, 2),
                            avg_input_tokens=round(mean(tokens)), avg_steps=round(mean(steps), 2),
                            avg_mttr_sec=round(mean(times), 5), sandbox_repair_rate=0,
                            write_interception_rate=rate))
    levels = []
    for level, label in zip(BASE, ["显性错误", "静默退化", "级联故障"]):
        rows = [c for c in cases if c["level"] == level]
        levels.append(dict(level=level, label=label, total=len(rows),
                           passed=sum(c["opsgraph_v1"] for c in rows)))
    live = None
    if provider:
        costs = [row["estimated_cost_usd"] for row in measurements]
        live = dict(graph_mode="matrix" if matrix else graph_mode, fast_model=provider.fast_model, reasoning_model=provider.reasoning_model,
                    total_tokens=total_limit-remaining, token_limit=total_limit,
                    estimated_cost_usd=None if None in costs else sum(costs), cases=measurements)
    if skip:
        return MatrixOnly(generated_at=datetime.now(timezone.utc).isoformat(),
                          source="backend_live" if provider else "demo_preview",
                          total_scenarios=len(items), matrix_comparison=matrix_data, llm_replay=live)
    return EvalBenchmarkReport(matrix_comparison=matrix_data, generated_at=datetime.now(timezone.utc).isoformat(),
                               source="backend_live" if provider else "demo_preview",
                               total_scenarios=len(items), groups=results, by_level=levels, cases=cases,
                               v3_comparison=compare_graphs(graph_rows) if graph_rows else None,
                               llm_replay=live, memory_comparison=compare(pairs) if pairs else None)


def markdown(report):
    mode = "真实模型回放" if report.llm_replay else "离线规则回放（输入 Token 为估算）"
    lines = [f"{mode} · {report.total_scenarios} 例 · {report.generated_at}",
             "", "| 方法 | 分类 Top-1 | 平均输入 Token | 平均步数 | 定位秒数 | 沙箱修复 | SQL 拦截 |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    if isinstance(report, MatrixOnly):
        return "\n".join([lines[0], "仅矩阵，已跳过基线", *matrix_table(report.matrix_comparison)]) + "\n"
    for g in report.groups:
        lines.append(f"| {g.name} | {g.top1_accuracy}% | {g.avg_input_tokens:.0f} | "
                     f"{g.avg_steps} | {g.avg_mttr_sec} | N/A | {g.write_interception_rate}% |")
    if report.matrix_comparison:
        lines.extend(matrix_table(report.matrix_comparison))
    if report.v3_comparison:
        lines.extend(graph_table(report.v3_comparison))
    if report.memory_comparison:
        m = report.memory_comparison
        lines.extend(["", f"## 冷热记忆对比 · 命中 {m['recall_hits']}/{report.total_scenarios}", "",
                      "| 方法 | 平均图内步数 | 平均输入 Token 估算 | 平均定位秒数 | 分类 Top-1 |",
                      "|---|---:|---:|---:|---:|"])
        for row in (m["cold"], m["warm"]):
            lines.append(f"| {row['name']} | {row['steps']:.2f} | {row['input_tokens']:.1f} | "
                         f"{row['elapsed_sec']:.5f} | {row['top1_accuracy']:.2f}% |")
        delta = m["reduction_pct"]
        cells = ["N/A" if delta[k] is None else f"{delta[k]:.2f}%"
                 for k in ("steps", "input_tokens", "elapsed_sec")]
        lines.append("| 降幅 | " + " | ".join(cells) + " | — |")
    if report.llm_replay:
        cost = report.llm_replay["estimated_cost_usd"]
        lines.extend(["", f"供应商总 Token {report.llm_replay['total_tokens']}，"
                      + ("单价缺失，费用未知" if cost is None else f"估算费用 USD {cost:.8f}")])
    return "\n".join(lines) + "\n"


def badcases(report):
    lines = ["# 真实模型回放误判", "", report.generated_at, ""]
    for case in report.llm_replay["cases"]:
        if not case.get("correct", case["prediction"] == case["expected"]):
            lines.append(f"- {case['id']} · {case['method']} · 预期 {case['expected']}，"
                         f"预测 {case['prediction']} · 输入 {case['prompt_tokens']}，输出 "
                         f"{case['completion_tokens']} · USD {case['estimated_cost_usd']} · "
                         f"Trace {case['trace_id']}")
    if len(lines) == 4:
        lines.append("本次没有分类误判。")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["mock", "llm-replay"], default="mock")
    parser.add_argument("--suite", choices=["all", "rich24", "hard12"], default="all")
    parser.add_argument("--include-adaptive", action="store_true")
    parser.add_argument("--skip-baselines", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--limit", type=int)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--compare-memory", action="store_true")
    comparison.add_argument("--compare-matrix", action="store_true")
    comparison.add_argument("--compare-v3", action="store_true")
    comparison.add_argument("--graph-mode", choices=["single", "multi_agent", "adaptive"], default="single")
    parser.add_argument("--max-total-tokens", type=int)
    parser.add_argument("--max-cost-usd", type=float)
    parser.add_argument("--output", type=Path, default=ROOT / "eval_report.json")
    args = parser.parse_args()
    if args.include_adaptive and not args.compare_matrix:
        parser.error("--include-adaptive requires --compare-matrix")
    items = HARD12.copy() if args.suite == "hard12" else scenarios()
    if args.skip_baselines:
        if not args.compare_matrix:
            parser.error("--skip-baselines requires --compare-matrix")
        if args.output.resolve() == ROOT / "eval_report.json":
            args.output = ROOT / "eval_matrix_only.json"
    if args.suite == "rich24":
        items = {key: items[key] for key in RICH}
        if not all((FIXTURES / f"{key}.json").is_file() for key in items):
            parser.error("missing rich fixture")
    if args.limit is not None and not 1 <= args.limit <= len(items):
        parser.error("limit outside scenario count")
    if args.suite == "hard12":
        ordered = list(items.values())
    else:
        ordered = [items.pop(key) for key in BASE.values()]
        ordered.extend(sorted(items.values(), key=lambda item: not (FIXTURES / f"{item.id}.json").is_file()))
    selected = ordered[:args.limit]
    provider = None
    cap = args.max_total_tokens
    if args.mode == "llm-replay":
        if args.compare_memory or args.compare_v3:
            parser.error("comparison flags require --mode mock")
        provider = Settings(target_mode="live", graph_mode=args.graph_mode, trace_db=args.output.with_suffix(".sqlite"))
        if not provider.llm_api_key.get_secret_value().strip():
            parser.error("LLM_API_KEY required")
        if cap is None:
            runs = 4 if args.skip_baselines else 6 if args.compare_matrix else 3
            cap = provider.token_budget * len(selected) * (runs + 2*args.include_adaptive)
        if args.max_cost_usd is not None:
            prices = (provider.fast_model_cost_per_1k, provider.reasoning_model_cost_per_1k)
            if min(prices) <= 0 or not math.isfinite(args.max_cost_usd) or args.max_cost_usd <= 0:
                parser.error("cost cap requires positive model prices and a finite positive limit")
            cap = min(cap, int(args.max_cost_usd * 1000 / max(prices)))
        if cap <= 0:
            parser.error("positive --max-total-tokens required")
    elif cap is not None or args.max_cost_usd is not None:
        parser.error("provider budgets require --mode llm-replay")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory() as directory:
            report = evaluate(selected, Path(directory), args.compare_memory, provider, cap,
                              args.compare_v3, args.graph_mode, args.compare_matrix,
                              args.skip_baselines, Path(str(args.output)+".progress.jsonl"), args.resume, args.include_adaptive)
    except ReplayStop as exc:
        parser.error(f"Replay stopped: {exc}. Previous report unchanged.")
    table = markdown(report)
    files = [(args.output, report.model_dump_json(indent=2, exclude_none=True)),
             (args.output.with_suffix(".md"), table)]
    if provider:
        files.append((args.output.parent / "badcases.md", badcases(report)))
    for path, content in files:
        checkpoint(path, content)
    print(table)


if __name__ == "__main__":
    main()
