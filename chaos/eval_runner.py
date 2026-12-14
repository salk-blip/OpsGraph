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
from replay import ReplayRouter, diagnose, estimate, prepare
from app.api.evals import EvalBenchmarkReport
from app.config import Settings
from app.correlation.storm_correlator import StormCorrelator
from app.graph.multi_agent import ALLOWED_TOOLS
from app.topology.service_graph import fetch_topology
from app.graph.builder import build_graph, initial_state
from app.mcp_server.client import MCPClient
from app.mcp_server.tools.mysql_ro import validate_sql
from app.schemas.state import AlertPayload

BASE = {"L1": "l1_order_npe", "L2": "l2_mysql_slow_lock", "L3": "l3_mq_cascade_noise"}
GROUPS = [("Single-LLM Baseline", "Single-LLM"), ("Naive ReAct Baseline", "ReAct"),
          ("OpsGraph V1", "OpsGraph")]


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

    raw = sum(r["storm"]["raw_alert_count"] for r in l3)
    count = sum(r["storm"]["incident_group_count"] for r in l3)
    dispatch = Counter(name for r in rows for name in r["v3"]["dispatches"])
    return dict(v2=aggregate("v2", "OpsGraph V2 (Single-Agent)"),
                v3=aggregate("v3", "OpsGraph V3 (Multi-Agent + Topology + Storm Correlation)"),
                specialist_dispatch={agent: dispatch[agent] for agent in ALLOWED_TOOLS},
                storm=dict(scenarios=len(l3), raw_alert_count=raw, incident_group_count=count,
                           noise_reduction_ratio=1-count/raw if raw else None), cases=rows)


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
    if settings.graph_mode == "multi_agent":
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
                  recalled=len(state["recalled_memories"]))
    if settings.graph_mode == "multi_agent":
        result["dispatches"] = dispatches
    if seed and state.get("__interrupt__") and report.status == "confirmed":
        # Only the local scripted experiment may simulate human approval.
        assert isinstance(router, ReplayRouter) and settings.target_mode == "mock"
        graph.invoke(Command(resume={"approved": True, "comment": "offline simulation"}), config)
    return result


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


def evaluate(items, directory, compare_memory=False, provider=None, total_limit=None,
             compare_v3=False, graph_mode="single"):
    graph_rows = []
    samples = [[], [], []]
    cases, pairs, measurements = [], [], []
    remaining = total_limit
    groups = GROUPS.copy()
    if provider or compare_memory:
        groups[-1] = ("OpsGraph V2", "OpsGraph")
    if graph_mode == "multi_agent" or compare_v3:
        groups[-1] = ("OpsGraph V3", "OpsGraph")
    for index, item in enumerate(items):
        local = directory / str(index)
        settings = Settings(_env_file=None, target_mode="mock", graph_mode=graph_mode,
                            correlation_db=local / "storms.db", mock_scenario=BASE[item.level],
                            artifact_dir=local / "artifacts", memory_db=local / "memory.db",
                            trace_db=local / "traces.db", memory_min_score=0.45,
                            token_budget=provider.token_budget if provider else 24000,
                            max_steps=provider.max_steps if provider else 12,
                            deadline_seconds=provider.deadline_seconds if provider else 120)
        client = MCPClient(settings)
        prepare(client, item)
        data = client.fixture
        alert = AlertPayload(alert_id="replay", service=data["service"],
                             title={"L1": "HTTP 500", "L2": "P99 elevated", "L3": "HTTP 504"}[item.level],
                             fired_at=datetime.fromtimestamp(data["end"], timezone.utc).isoformat())
        group, storm_stats = None, None
        if item.level == "L3" and (compare_v3 or graph_mode == "multi_agent"):
            group, storm_stats = storm(alert, client)
        predictions = []
        tracer = OpsTracer(provider or settings)
        for i in range(3):
            start = perf_counter()
            thread = uuid4().hex
            if provider:
                router = BlindRouter(provider, min(remaining, settings.token_budget),
                                     monotonic() + settings.deadline_seconds)
                if i == 2:
                    outcome = run_graph(alert, client, router, thread, tracer, group=group)
                    answer, steps = outcome["prediction"], outcome["steps"]
                else:
                    state = initial_state(alert, thread, settings)
                    with tracer.node(groups[i][1], state, {}):
                        answer, steps = baseline_live(alert, client, router, i == 1)
                elapsed = perf_counter() - start
                bill = usage(tracer, thread, provider)
                tokens = bill["prompt_tokens"]
                remaining -= tokens + bill["completion_tokens"]
                measurements.append(dict(id=item.id, method=groups[i][0], prediction=answer,
                                         expected=item.expected_root_cause_category, steps=steps,
                                         elapsed_sec=elapsed, **bill))
                if i == 2 and graph_mode == "multi_agent":
                    measurements[-1].update(dispatches=outcome["dispatches"], storm=storm_stats)
            elif i == 2:
                router = ReplayRouter(settings)
                cold = run_graph(alert, client, router, thread, tracer, seed=compare_memory, group=None if compare_v3 else group)
                answer, steps, tokens = cold["prediction"], cold["steps"], router.input_tokens
                elapsed = cold["elapsed_sec"]
                if compare_v3:
                    multi = settings.model_copy(update={"graph_mode": "multi_agent"})
                    v3_client = MCPClient(multi)
                    prepare(v3_client, item)
                    v3_router = ReplayRouter(multi)
                    v3 = run_graph(alert, v3_client, v3_router, uuid4().hex, tracer, group=group)
                    cold.update(input_tokens=tokens, correct=answer == item.expected_root_cause_category)
                    answer, steps, tokens = v3["prediction"], v3["steps"], v3_router.input_tokens
                    elapsed = v3["elapsed_sec"]
                    v3.update(input_tokens=tokens, correct=answer == item.expected_root_cause_category)
                    graph_rows.append(dict(id=item.id, level=item.level, expected=item.expected_root_cause_category,
                                           v2=cold, v3=v3, storm=storm_stats))
                if compare_memory:
                    warm_router = ReplayRouter(settings)
                    warm = run_graph(alert, client, warm_router, "warm", tracer)
                    cold.update(input_tokens=tokens, correct=answer == item.expected_root_cause_category)
                    warm.update(input_tokens=warm_router.input_tokens,
                                correct=warm["prediction"] == item.expected_root_cause_category)
                    pairs.append(dict(id=item.id, cold=cold, warm=warm))
            else:
                answer, tokens, steps = baseline(alert, client, i == 1)
                elapsed = perf_counter() - start
            predictions.append(answer)
            samples[i].append((answer == item.expected_root_cause_category, tokens, steps, elapsed))
        hits = [group[-1][0] for group in samples]
        cases.append(dict(id=item.id, level=item.level, title=item.title, category=item.category,
                          single_llm=hits[0], naive_react=hits[1], opsgraph_v1=hits[2],
                          steps=steps, mttr_sec=round(elapsed, 5), tokens=tokens,
                          note=("LLM" if provider else "Mock") + " 分类（单次 / ReAct / 图） " + " / ".join(predictions)))
    results = []
    rate = write_probe()
    for (name, label), rows in zip(groups, samples):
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
        live = dict(graph_mode=graph_mode, fast_model=provider.fast_model, reasoning_model=provider.reasoning_model,
                    total_tokens=total_limit-remaining, token_limit=total_limit,
                    estimated_cost_usd=None if None in costs else sum(costs), cases=measurements)
    return EvalBenchmarkReport(generated_at=datetime.now(timezone.utc).isoformat(),
                               source="backend_live" if provider else "demo_preview",
                               total_scenarios=len(items), groups=results, by_level=levels, cases=cases,
                               v3_comparison=compare_graphs(graph_rows) if graph_rows else None,
                               llm_replay=live, memory_comparison=compare(pairs) if pairs else None)


def markdown(report):
    mode = "真实模型回放" if report.llm_replay else "离线规则回放（输入 Token 为估算）"
    lines = [f"{mode} · {report.total_scenarios} 例 · {report.generated_at}",
             "", "| 方法 | 分类 Top-1 | 平均输入 Token | 平均步数 | 定位秒数 | 沙箱修复 | SQL 拦截 |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for g in report.groups:
        lines.append(f"| {g.name} | {g.top1_accuracy}% | {g.avg_input_tokens:.0f} | "
                     f"{g.avg_steps} | {g.avg_mttr_sec} | N/A | {g.write_interception_rate}% |")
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
        if case["prediction"] != case["expected"]:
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
    parser.add_argument("--limit", type=int)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--compare-memory", action="store_true")
    comparison.add_argument("--compare-v3", action="store_true")
    comparison.add_argument("--graph-mode", choices=["single", "multi_agent"], default="single")
    parser.add_argument("--max-total-tokens", type=int)
    parser.add_argument("--max-cost-usd", type=float)
    parser.add_argument("--output", type=Path, default=ROOT / "eval_report.json")
    args = parser.parse_args()
    items = scenarios()
    if args.limit is not None and not 1 <= args.limit <= len(items):
        parser.error("limit outside scenario count")
    ordered = [items.pop(key) for key in BASE.values()] + list(items.values())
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
            cap = provider.token_budget * len(selected) * len(GROUPS)
        if args.max_cost_usd is not None:
            prices = (provider.fast_model_cost_per_1k, provider.reasoning_model_cost_per_1k)
            if min(prices) <= 0 or not math.isfinite(args.max_cost_usd) or args.max_cost_usd <= 0:
                parser.error("cost cap requires positive model prices and a finite positive limit")
            cap = min(cap, int(args.max_cost_usd * 1000 / max(prices)))
        if cap <= 0:
            parser.error("positive --max-total-tokens required")
    elif cap is not None or args.max_cost_usd is not None:
        parser.error("provider budgets require --mode llm-replay")
    try:
        with tempfile.TemporaryDirectory() as directory:
            report = evaluate(selected, Path(directory), args.compare_memory, provider, cap,
                              args.compare_v3, args.graph_mode)
    except ReplayStop as exc:
        parser.error(f"Replay stopped: {exc}. Previous report unchanged.")
    table = markdown(report)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    files = [(args.output, report.model_dump_json(indent=2, exclude_none=True)),
             (args.output.with_suffix(".md"), table)]
    if provider:
        files.append((args.output.parent / "badcases.md", badcases(report)))
    for path, content in files:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
            f.write(content)
        Path(f.name).replace(path)
    print(table)


if __name__ == "__main__":
    main()
