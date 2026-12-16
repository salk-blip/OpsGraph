from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict
from pydantic import BaseModel, Field


class AlertPayload(BaseModel):
    alert_id: str
    title: str
    service: str
    severity: Literal["P0", "P1", "P2"] = "P1"
    fired_at: str
    labels: dict[str, str] = Field(default_factory=dict)
    description: str = ""


class Hypothesis(BaseModel):
    id: str  # H1, H2, H3
    title: str
    category: Literal["db", "cache_mq", "code_jvm", "network_config", "cascading"]
    priority: int = Field(ge=1, le=5)
    status: Literal["pending", "investigating", "confirmed", "refuted"] = "pending"
    verification_plan: str
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    refutation_reason: str | None = None


class EvidenceItem(BaseModel):
    id: str  # E1, E2, E3...
    source_tool: str
    summary: str
    key_metrics: dict[str, Any] = Field(default_factory=dict)
    artifact_id: str | None = None
    timestamp: str


class ToolCallRecord(BaseModel):
    step: int
    tool_name: str
    args: dict[str, Any]
    call_hash: str
    success: bool
    latency_ms: int
    error: str | None = None
    artifact_id: str | None = None


class RemediationAction(BaseModel):
    title: str
    command_or_runbook: str
    risk_level: Literal["low", "medium", "high"]
    impact_scope: str
    rollback_plan: str
    requires_approval: bool = True
    approval_status: Literal["pending", "approved", "rejected", "executed"] = "pending"


class CausalEdge(BaseModel):
    source: str
    target: str
    relation: str


class EvidenceClaim(BaseModel):
    claim: str
    supporting_evidence: list[str] = Field(default_factory=list)


class RCAReport(BaseModel):
    root_cause_domain: Literal["db", "cache_mq", "code_jvm", "network_config", "unknown"] | None = None
    impact_type: Literal["isolated", "cascading", "unknown"] | None = None
    root_service: str | None = None
    failure_mechanism: str | None = None
    evidence_claims: list[EvidenceClaim] = Field(default_factory=list)
    status: Literal["confirmed", "partial_degraded"]
    root_cause_category: Literal[
        "db", "cache_mq", "code_jvm", "network_config", "cascading", "unknown"
    ]
    root_cause_summary: str
    confidence: float = Field(ge=0.0, le=1.0)
    cited_evidence_ids: list[str]
    causal_chain: list[CausalEdge] = Field(default_factory=list)
    ruled_out_hypotheses: list[str] = Field(default_factory=list)
    remediation: RemediationAction | None = None


class IncidentFingerprint(BaseModel):
    case_id: str
    service: str
    alert_title: str
    root_cause_category: Literal["db", "cache_mq", "code_jvm", "network_config", "cascading"]
    root_cause_summary: str
    top_log_templates: list[str] = Field(default_factory=list)
    effective_tools: list[str] = Field(default_factory=list)
    verified_runbook: str = ""
    root_cause_domain: Literal["db", "cache_mq", "code_jvm", "network_config", "unknown"] | None = None
    impact_type: Literal["isolated", "cascading", "unknown"] | None = None
    root_service: str | None = None
    trust_score: float = Field(default=1.0, ge=0, le=1)
    status: Literal["active", "demoted", "revoked"] = "active"
    negative_feedback_count: int = Field(default=0, ge=0)
    evidence_count: int = Field(default=0, ge=0)
    similarity_score: float = Field(default=0.0, ge=0.0, le=1.0)
    created_at: str


class PostFixVerification(BaseModel):
    status: Literal["pending", "recovered", "unrecovered", "skipped"] = "pending"
    wait_seconds: int = 0
    before_p99_ms: float | None = None
    after_p99_ms: float | None = None
    before_error_rate: float | None = None
    after_error_rate: float | None = None
    summary: str = ""
    checked_at: str = ""


class ServiceNode(BaseModel):
    service: str
    error_rate: float = 0.0
    p99_ms: float = 0.0
    first_anomaly_ts: int | None = None
    blame_score: float = Field(default=0.0, ge=0.0, le=1.0)
    role: Literal["suspect_root", "propagator", "victim", "healthy"] = "healthy"


class ServiceEdge(BaseModel):
    source: str
    target: str
    call_count: int = 0
    error_rate: float = 0.0
    avg_latency_ms: float = 0.0


class TopologyAnalysis(BaseModel):
    nodes: list[ServiceNode] = Field(default_factory=list)
    edges: list[ServiceEdge] = Field(default_factory=list)
    propagation_paths: list[list[str]] = Field(default_factory=list)
    suspect_roots: list[str] = Field(default_factory=list)
    summary: str = ""


class PatchProposal(BaseModel):
    target_file: str
    commit_sha: str | None = None
    summary: str
    unified_diff: str
    suggested_test: str = ""
    read_only_proposal: bool = True


class IncidentGroup(BaseModel):
    group_id: str
    primary_alert: AlertPayload
    correlated_alerts: list[AlertPayload] = Field(default_factory=list)
    affected_services: list[str] = Field(default_factory=list)
    raw_alert_count: int = 1
    noise_reduction_ratio: float = 0.0
    created_at: str
    window_expires_at: str


class AIOpsState(TypedDict):
    thread_id: str
    alert: AlertPayload
    initial_snapshot: dict[str, Any]

    hypotheses: list[Hypothesis]
    active_hypothesis_id: str | None
    pending_tool_calls: list[dict[str, Any]]
    raw_tool_outputs: list[dict[str, Any]]
    evidence_board: Annotated[list[EvidenceItem], operator.add]
    tool_history: Annotated[list[ToolCallRecord], operator.add]

    critic_verdict: Literal["continue", "replan", "sufficient", "stalled", "budget_exceeded"]
    critic_feedback: str
    hallucination_retries: int
    step_count: int
    max_steps: int
    token_used: int
    token_budget: int
    deadline_ts: float

    rca_report: RCAReport | None
    approval_decision: dict[str, Any] | None
    recalled_memories: list[IncidentFingerprint]
    post_fix_verification: PostFixVerification | None
    semantic_history_start: int
    reverify_reentries: int
    trace_id: str
    trace_url: str | None
    cost_usd: float
    scenario_id: str | None
    log_templates: list[str]
    resolved_graph_mode: Literal["single", "multi_agent"]
    routing_reason: str
    graph_mode: Literal["single", "multi_agent", "adaptive"]
    topology: TopologyAnalysis | None
    correlated_alerts: list[AlertPayload]
    incident_group: IncidentGroup | None
    patch_proposal: PatchProposal | None
    active_specialist: str | None
    delegation_reason: str
