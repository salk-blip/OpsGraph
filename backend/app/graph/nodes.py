import hashlib
import json
import math
import time
from datetime import datetime, timezone

from langgraph.config import get_stream_writer
from langgraph.types import interrupt

from app.llm.router import COUNT_CODE, TOOLS, Router
from app.topology.service_graph import fetch_topology
from app.observability.tracer import span
from app.memory.episodic_store import EpisodicMemoryStore
from app.schemas.state import IncidentFingerprint, PostFixVerification, RemediationAction
from app.mcp_server.client import MCPClient
from app.sandbox.docker_runner import Result, run_python_sandbox
from app.schemas.state import AIOpsState, EvidenceItem, RCAReport, ToolCallRecord


def emit(event, **payload):
    get_stream_writer()((event, payload))


def exhausted(s, used=0):
    return (s["step_count"] >= s["max_steps"] or s["token_used"] + used >= s["token_budget"]
            or time.time() >= s["deadline_ts"])


def reading(value):
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def templates(summary):
    lines = summary.splitlines()
    lines.sort(key=lambda line: not any(word in line for word in ("ERROR", "Exception", "slow", "timeout")))
    return [line.partition("x ")[2] for line in lines[:3]]


def context(s):
    return dict(service=s["initial_snapshot"]["service"],
                alert=s["alert"].model_dump(), hypotheses=[h.model_dump() for h in s["hypotheses"]],
                evidence=[e.model_dump() for e in s["evidence_board"]],
                feedback=s["critic_feedback"],
                recalled_memories=[m.model_dump() for m in s.get("recalled_memories", [])],
                reverify_reentries=s.get("reverify_reentries", 0))


class Nodes:
    specialist_tools = None

    def __init__(self, client: MCPClient, router: Router):
        self.client = client
        self.router = router
        self.memory = EpisodicMemoryStore(client.settings.memory_path, client.settings.target_mode)

    def triage_node(self, s: AIOpsState):
        service = self.client.fixture["service"] if self.client.fixture else s["alert"].service
        snap = self.client.gather_golden_snapshot(service)
        for name, key in (("http_p99_ms", "peak_p99_ms"), ("error_rate", "peak_error_rate")):
            values = [reading(v) for m in snap["metrics"] if m["metric"].get("__name__") == name
                      for _, v in m.get("values", [])]
            snap[key] = max((v for v in values if v is not None), default=None)
        latest = {m["metric"].get("__name__"): m["values"][-1][1]
                  for m in snap.pop("metrics") if m.get("values")}
        snap.update(p99_ms=reading(latest.get("http_p99_ms")),
                    error_rate=latest.get("error_rate", "N/A"),
                    recent_commits=[c["subject"] for c in snap["commits"]],
                    alert_service=s["alert"].service)
        emit("snapshot_ready", **snap)
        topology = fetch_topology(self.client, service)
        if topology.nodes:
            emit("topology_analyzed", **topology.model_dump())
        patterns = []
        if self.memory.has_service(s["alert"].service):
            try:
                patterns = templates(self.client.fetch_container_logs(service, limit=200)["summary"])
            except Exception:
                pass  # Title-only recall remains possible when logs are unavailable.
        matches = self.memory.search(s["alert"].service, s["alert"].title, patterns,
                                     top_k=2, min_score=self.client.settings.memory_min_score)
        if matches:
            emit("memory_recalled", matches=matches, count=len(matches))
        return dict(initial_snapshot=snap, topology=topology, recalled_memories=matches, log_templates=patterns)

    def planner_node(self, s):
        if exhausted(s):
            return {"pending_tool_calls": []}
        plan = self.router.ask("plan", dict(**context(s), snapshot=s["initial_snapshot"],
                               history=[r.model_dump() for r in s["tool_history"]]))
        hypotheses = sorted(plan.hypotheses, key=lambda h: h.priority)
        emit("hypotheses_updated", hypotheses=hypotheses)
        return dict(hypotheses=hypotheses, active_hypothesis_id=hypotheses[0].id,
                    pending_tool_calls=[c.model_dump() for c in plan.calls])

    def sandbox(self, s, code: str, artifact_id: str) -> Result:
        if artifact_id not in {e.artifact_id for e in s["evidence_board"] if e.artifact_id}:
            raise ValueError("Unknown incident artifact")
        if self.client.fixture:
            if code != COUNT_CODE:
                raise ValueError("Unsupported replay")
            count = self.client.store.load(artifact_id).count(b"status=504")
            return Result(0, f"mock: HTTP 504 count={count}", mocked=True)

        def repair(source, stderr):
            if exhausted(s, self.router.used):
                raise ValueError("Budget exhausted")
            return self.router.ask("repair", dict(code=source, stderr=stderr[:1500])).code

        return run_python_sandbox(code, artifact_id, self.client.store, self.client.settings, repair)

    def executor_node(self, s, *, agent=None, patch_builder=None):
        if exhausted(s) or not s["pending_tool_calls"]:
            return dict(raw_tool_outputs=[])
        call, *remaining = s["pending_tool_calls"]
        name, args = call["tool_name"], call["args"]
        canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.md5((name + canonical).encode()).hexdigest()
        started = time.monotonic()
        step = s["step_count"] + 1
        extra, metrics, artifact, error = {}, {}, None, None
        preview = ""
        patch = None
        if self.specialist_tools is not None and name not in self.specialist_tools.get(agent, ()):
            error = f"Permission denied: {agent} cannot call {name}"
            with span("tool_call", name) as denied:
                denied["status"] = "denied"
        elif any(r.call_hash == digest for r in s["tool_history"]):
            error = "Duplicate call blocked"
        else:
            try:
                if name not in TOOLS:
                    raise ValueError("Unknown tool")
                if name == "run_python_sandbox":
                    with span("tool_call", name) as tool:
                        result = self.sandbox(s, **args)
                        if result.exit_code:
                            tool["status"] = "error"
                    extra.update(sandbox_attempts=result.attempts, sandbox_code=args["code"],
                                 sandbox_repaired=result.attempts > 1 and result.exit_code == 0,
                                 sandbox_stderr=result.stderr[:500], mocked=result.mocked)
                    if result.exit_code:
                        raise ValueError("Analysis failed")
                    raw = result.stdout
                else:
                    raw = getattr(self.client, name)(**args)
                if name == "fetch_container_logs":
                    artifact = raw["artifact_id"]
                    metrics = {k: raw[k] for k in ("line_count", "template_count", "reduction")}
                    extra["drain_stats"] = metrics
                    preview = raw["summary"][:2000]
                    if raw.get("samples"):
                        extra["samples"] = raw["samples"]
                else:
                    text = raw if isinstance(raw, str) else json.dumps(raw, default=str, ensure_ascii=False)
                    if len(text) > 1500 or name == "query_otel_traces":
                        artifact = self.client.store.save(text)
                    if name == "query_otel_traces":
                        text = json.dumps([
                            {
                                "trace_id": t.get("traceID") or t.get("traceId"),
                                "spans": [
                                    {
                                        "service": t.get("processes", {}).get(sp.get("processID"), {}).get("serviceName"),
                                        "op": sp.get("operationName"),
                                        "duration_ms": round(float(sp.get("duration", 0)) / 1000, 1),
                                        "error": any(tag.get("key") == "error" and tag.get("value") for tag in sp.get("tags", [])),
                                    }
                                    for sp in t.get("spans", [])[:8]
                                ],
                            }
                            for t in raw[:3]
                        ], ensure_ascii=False)
                    preview = text[:1500]
                if patch_builder and name == "get_git_recent_diff":
                    observations = [s["alert"].title, s["alert"].description, *s.get("log_templates", [])]
                    observations.extend(e.summary for e in s["evidence_board"])
                    patch = patch_builder(raw, " ".join(observations))
                if not raw or (name == "fetch_container_logs" and not raw["line_count"]):
                    error = "No observations"
            except Exception as exc:
                error = f"{name} failed: {type(exc).__name__}"
        record = ToolCallRecord(step=step, tool_name=name, args=args, call_hash=digest,
                                latency_ms=int((time.monotonic()-started)*1000), success=not error,
                                artifact_id=artifact, error=error)
        if agent:
            extra["agent_name"] = agent
        emit("tool_call", **record.model_dump(exclude_none=True), summary=error or preview[:140],
             raw_preview=preview[:400], **extra)
        patterns = s.get("log_templates", [])
        if name == "fetch_container_logs" and not error:
            patterns = templates(raw["summary"])
        if patch and not error:
            emit("patch_proposed", **patch.model_dump())
        return dict(step_count=step, pending_tool_calls=remaining, tool_history=[record], log_templates=patterns,
                    **({"patch_proposal": patch} if patch and not error else {}),
                    raw_tool_outputs=[] if error else [dict(preview=preview, metrics=metrics,
                                                            **({"samples": extra["samples"]} if "samples" in extra else {}))])

    def compactor_node(self, s):
        if not s["raw_tool_outputs"] or exhausted(s):
            return dict(raw_tool_outputs=[])
        record = s["tool_history"][-1]
        finding = self.router.ask("extract", dict(tool=record.tool_name, **s["raw_tool_outputs"][0]))
        item = EvidenceItem(id=f"E{len(s['evidence_board'])+1}", source_tool=record.tool_name,
                            timestamp=datetime.now(timezone.utc).isoformat(),
                            artifact_id=record.artifact_id, **finding.model_dump())
        emit("evidence_added", evidence=item)
        return dict(evidence_board=[item], raw_tool_outputs=[])

    def critic_verifier_node(self, s):
        if not exhausted(s):
            if not s["tool_history"][-1].success:
                return dict(critic_verdict="replan", critic_feedback=s["tool_history"][-1].error)
            inputs = dict(**context(s), pending=s["pending_tool_calls"])
            if s.get("active_specialist"):
                inputs.update(specialist=s["active_specialist"], reason=s["delegation_reason"])
            result = self.router.ask("critic", inputs)
            if not exhausted(s, self.router.used):
                verdict = result.verdict
                if verdict == "continue" and not s["pending_tool_calls"]:
                    verdict = "replan"
                return dict(critic_verdict=verdict, critic_feedback=result.feedback)
        return dict(critic_verdict="budget_exceeded", critic_feedback="诊断预算已耗尽")

    def rca_report_node(self, s):
        valid = {e.id for e in s["evidence_board"]}
        retries = 0
        report = RCAReport(status="partial_degraded", root_cause_category="unknown",
                           root_cause_summary=s["critic_feedback"] or "证据不足",
                           confidence=0, cited_evidence_ids=sorted(valid))
        if valid and not exhausted(s):
            for retries in range(3):
                candidate = self.router.ask("report", dict(**context(s), valid_ids=sorted(valid),
                                                            correction_attempt=retries))
                if exhausted(s, self.router.used):
                    report.root_cause_summary = "诊断预算已耗尽"
                    break
                if set(candidate.cited_evidence_ids).issubset(valid) and candidate.cited_evidence_ids:
                    report = candidate
                    break
                if retries == 2:
                    report.cited_evidence_ids = [i for i in candidate.cited_evidence_ids if i in valid]
                    report.root_cause_summary = "引用未通过验证，仅保留已核实证据"
        if report.status != "confirmed":
            report.remediation = None
        else:
            proposal = s.get("patch_proposal")
            if proposal and report.root_cause_category == "code_jvm":
                report.remediation = RemediationAction(
                    title=f"人工复核只读补丁草案 {proposal.target_file}",
                    command_or_runbook=proposal.summary + " " + proposal.suggested_test,
                    risk_level="medium", impact_scope=s["alert"].service,
                    rollback_plan="不自动应用补丁。人工变更前保留原版本并准备回滚。")
            if report.remediation:
                report.remediation.requires_approval = True
                report.remediation.approval_status = "pending"
            hypotheses = [h.model_copy(update=dict(status="confirmed",
                          supporting_evidence_ids=report.cited_evidence_ids))
                          if h.id == s["active_hypothesis_id"] and h.category == report.root_cause_category
                          else h for h in s["hypotheses"]]
            emit("hypotheses_updated", hypotheses=hypotheses)
        emit("rca_completed", **report.model_dump(), token_used=s["token_used"] + self.router.used)
        return dict(rca_report=report, hallucination_retries=retries,
                    hypotheses=hypotheses if report.status == "confirmed" else s["hypotheses"])

    def remediation_approval_node(self, s):
        report = s["rca_report"].model_copy(deep=True)
        action = report.remediation
        payload = dict(type="remediation_approval", **action.model_dump())
        if s.get("patch_proposal") and report.root_cause_category == "code_jvm":
            payload["patch_proposal"] = s["patch_proposal"].model_dump()
        decision = interrupt(payload)
        action.approval_status = "approved" if decision["approved"] is True else "rejected"
        action.requires_approval = False
        if decision["approved"] is not True:
            emit("rca_completed", **report.model_dump())
        return dict(approval_decision=decision, rca_report=report)

    def post_fix_verify_node(self, s):
        settings = self.client.settings
        wait = settings.post_fix_wait_seconds if settings.target_mode == "live" else 0
        if wait:
            time.sleep(wait)
        snap = s["initial_snapshot"]
        before = snap.get("peak_p99_ms", snap.get("p99_ms"))
        try:
            metrics = self.client.post_fix_metrics(snap["service"])
            after = reading(metrics.get("http_p99_ms"))
            rate = reading(metrics.get("error_rate"))
        except Exception:
            after = rate = None
        recovered = (after is not None and rate is not None and rate < 0.01
                     and (after <= 200 or (before is not None and after <= before / 2)))
        summary = (f"复检{'恢复' if recovered else '未恢复'}：P99 {before} → {after} ms，"
                   f"错误率 {rate}，恢复要求低于 1%")
        check = PostFixVerification(
            status="recovered" if recovered else "unrecovered", wait_seconds=wait,
            before_p99_ms=before, after_p99_ms=after, before_error_rate=snap.get("peak_error_rate"),
            after_error_rate=rate, summary=summary, checked_at=datetime.now(timezone.utc).isoformat())
        emit("post_fix_verified", **check.model_dump())
        update = dict(post_fix_verification=check)
        if recovered:
            return update
        update["critic_feedback"] = summary
        count = s.get("reverify_reentries", 0)
        if count < settings.max_reverify_reentries and not exhausted(s):
            update.update(reverify_reentries=count + 1, critic_verdict="replan",
                          approval_decision=None, recalled_memories=[], rca_report=None)
        else:
            report = s["rca_report"].model_copy(update=dict(
                status="partial_degraded", root_cause_summary=summary + "。已升级人工处理。",
                remediation=None))
            update.update(rca_report=report, critic_verdict="budget_exceeded")
            emit("rca_completed", **report.model_dump())
        return update

    def memory_commit_node(self, s):
        report = s.get("rca_report")
        check = s.get("post_fix_verification")
        if not (report and report.status == "confirmed"
                and (s.get("approval_decision") or {}).get("approved") is True
                and check and check.status == "recovered"):
            return {}
        if report.root_cause_category != "unknown":
            tools = list(dict.fromkeys(e.source_tool for e in s["evidence_board"]
                                      if e.id in report.cited_evidence_ids))
            self.memory.save(IncidentFingerprint(
                case_id=s["thread_id"], service=s["alert"].service, alert_title=s["alert"].title,
                root_cause_category=report.root_cause_category, root_cause_summary=report.root_cause_summary,
                top_log_templates=s.get("log_templates", []), effective_tools=tools,
                verified_runbook=report.remediation.command_or_runbook if report.remediation else "",
                created_at=datetime.now(timezone.utc).isoformat()))
        emit("rca_completed", **report.model_dump())
        return {}
