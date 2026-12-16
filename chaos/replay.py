"""Offline observations and a deterministic evidence-only model for ablations."""
import json
import re

from fixture_builder import FIXTURES, enrich
from app.mcp_server.client import MCPClient
from app.llm.router import COUNT_CODE, Router


def replay_client(settings, case):
    # The production API retains its three-scenario allowlist.
    if (FIXTURES / f"{case.id}.json").is_file():
        client = MCPClient(settings.model_copy(update={"mock_scenario": case.id}))
        enrich(client.fixture)
        return client
    client = MCPClient(settings)
    prepare(client, case)
    return client


def prepare(client, case):
    data = client.fixture
    if case.id == client.settings.mock_scenario:
        return
    service, end = data["service"], data["end"]
    # Reuse only background traffic, never another incident's diagnostic observations.
    noise = [pair for pair in data["logs"][service] if pair[0] < end - 60]
    status = {"L1": 500, "L2": 200, "L3": 504}[case.level]
    operation = "POST /checkout" if status != 200 else "GET /orders"
    for j, trace in enumerate(data["traces"]):
        ts = end - 6 - j*2
        signal = case.signal if status != 504 else "upstream request timed out"
        noise.append([ts, f"{ts} {'ERROR' if status != 200 else 'WARN'} traceId={trace['traceID']} {operation} status={status} {signal}"])
        trace["spans"] = trace["spans"][:2]
        for i, span in enumerate(trace["spans"]):
            span["operationName"] = case.signal if i else operation
            span["tags"] = [{"key": "error", "value": status != 200}]
        trace["processes"] = {"0": {"serviceName": service}, "1": {"serviceName": case.target_service}}
    data["logs"] = {service: sorted(noise)}
    data["metrics"] = {"http_p99_ms": data["metrics"]["http_p99_ms"]}
    data["commits"] = []
    data["mysql"] = {}


def estimate(value):
    return (len(json.dumps(value, ensure_ascii=False)) + 3) // 4


def diagnose(text):
    # Shared classifier: no scenario identifiers, reference labels or YAML answers.
    patterns = [
        ("cascading", r"callback.await|pool exhausted|offline HikariPool|AMQP backlog|retry worker|"
                      r"miss row lock|proxy timeout|producer retry|refill stalled|consumer lag|"
                      r"retry pool|breaker open|timeout.*retry queue|lock wait.*AMQP"),
        ("db", r"SQLSTATE|hikaricp_connections_pending|mysql_rows_examined|DuplicateKey|row lock|slow query|HikariPool|mysql SELECT"),
        ("cache_mq", r"Redis|rabbitmq_messages_ready|AMQP|cache miss|prefetch|RabbitMQ"),
        ("network_config", r"UnknownHost|SSLHandshake|DNS lookup|TLS handshake|route detour"),
        ("code_jvm", r"NullPointerException|JsonMappingException|GC pause|worker queue|serializer CPU"),
    ]
    return next((label for label, pattern in patterns if re.search(pattern, text, re.I)), "unknown")


class ReplayRouter(Router):
    input_tokens = 0

    def ask(self, task, data):
        self.input_tokens += estimate(data)
        return super().ask(task, data)

    def script(self, task, data):
        if task == "extract":
            lines = data["preview"].splitlines()
            lines.sort(key=lambda line: not re.search(r"ERROR|WARN|Exception|timeout|slow query", line, re.I))
            return {"summary": "\n".join(lines)[:600], "key_metrics": data["metrics"]}
        board = data["evidence"]
        text = " ".join(e["summary"] for e in board)
        category = diagnose(text)
        prior = next(iter(data.get("recalled_memories", [])), None)
        if task == "delegate":
            roots = data["topology"].get("suspect_roots", [])
            if not board:
                return dict(specialist="telemetry_agent", reason="先核验告警窗口内的日志")
            if category == "code_jvm" and data["snapshot"]["commits"]:
                return dict(specialist="code_fix_agent", reason="比对异常栈与最新提交")
            if len(board) == 1:
                return dict(specialist="telemetry_agent", reason="核验下游调用树")
            return dict(specialist="data_infra_agent", reason=f"复核上游 {roots} 和基础设施指标")
        if task == "specialist":
            agent, service = data["specialist"], data["service"]
            if agent == "code_fix_agent":
                name, args = "get_git_recent_diff", {"limit": 1}
            elif agent == "data_infra_agent":
                if "row lock" in text.lower() and "mysql SELECT" in text:
                    name, args = "inspect_mysql_readonly", {"sql": "SHOW PROCESSLIST"}
                else:
                    metric = "rabbitmq_messages_ready" if "callback.await" in text else "http_p99_ms"
                    name, args = "query_prometheus", {"query": metric}
            elif not board:
                name, args = "fetch_container_logs", {"container": service}
            else:
                name, args = "query_otel_traces", {"service": service, "limit": 3}
            return dict(hypothesis=dict(id="H1", title=data["reason"], priority=1,
                        category=category if category != "unknown" else "network_config",
                        verification_plan=name), tool_name=name, args=args)
        if task == "plan":
            if prior:
                tools = prior["effective_tools"]
                use_trace = "query_otel_traces" in tools and "fetch_container_logs" not in tools
                if board:
                    use_trace = board[0]["source_tool"] == "fetch_container_logs"
                calls = ([dict(tool_name="query_otel_traces", args={"service": data["service"], "limit": 3})]
                         if use_trace else [dict(tool_name="fetch_container_logs", args={"container": data["service"]})])
                category = prior["root_cause_category"]
            elif not board:
                calls = [dict(tool_name="fetch_container_logs", args={"container": data["service"]})]
            elif len(board) == 1:
                calls = [dict(tool_name="query_otel_traces", args={"service": data["service"], "limit": 3})]
            else:
                calls = [dict(tool_name="run_python_sandbox",
                              args={"artifact_id": board[0]["artifact_id"], "code": COUNT_CODE})]
            return dict(hypotheses=[dict(id="H1", title=prior["root_cause_summary"] if prior else "检查请求失败与下游延迟",
                         category=category if category != "unknown" else "network_config",
                         priority=1, status="investigating", verification_plan=calls[0]["tool_name"])],
                        calls=calls)
        if task == "critic":
            more = len(board) < 2 or (category == "cascading" and len(board) == 2)
            if data.get("specialist"):
                more = len(board) < 2 or (len(board) == 2 and category in ("db", "cache_mq", "cascading"))
            if prior:
                more = len(board) < 2 and category != prior["root_cause_category"]
            return dict(verdict="replan" if more else "sufficient", feedback="核对下游证据")
        relevant = [e for e in board if diagnose(e["summary"]) == category]
        # Credit only observations that substantiate this classification.
        evidence = relevant or board
        roots = data.get("topology", {}).get("suspect_roots", [])
        domain = category if category != "cascading" else "unknown"
        return dict(root_cause_domain=domain,
                    impact_type="cascading" if category == "cascading" else "isolated",
                    root_service=roots[0] if roots else data["service"],
                    failure_mechanism=evidence[0]["summary"][:120],
                    evidence_claims=[dict(claim=e["summary"][:180], supporting_evidence=[e["id"]])
                                     for e in evidence if e["summary"].strip()],
                    status="confirmed" if category != "unknown" else "partial_degraded",
                    root_cause_category=category, root_cause_summary=evidence[0]["summary"][:180],
                    remediation=dict(title="Review runbook", command_or_runbook="Simulated recovery",
                                     risk_level="low", impact_scope=data["service"], rollback_plan="Reset fixture"),
                    cited_evidence_ids=[e["id"] for e in evidence], confidence=0.7 if category != "unknown" else 0)

