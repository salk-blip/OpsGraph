# OpsGraph V3 Architecture & Technical Specification

> **V3 Theme**: Production-scale SRE depth — **Alert Storm Correlation, Deterministic OTel Service Topology & Upstream Blame Walk, and Least-Privilege Domain Multi-Agent Orchestration (with Read-Only Code Patch Proposals)**.

---

## 1. V3 Incremental Scope (Built on V2, 100% Backward Compatible)

All 89 existing V1+V2 tests MUST remain green. V3 introduces 3 production architecture upgrades controlled via clean config flags (`graph_mode: "single" | "multi_agent"`):

### 1.1 Alert Storm Correlation & Deduplication (`backend/app/correlation/storm_correlator.py`)
- **Problem**: A single DB lock or MQ backlog triggers 10–50 cascading alerts within 60 seconds across gateway, order, payment, and inventory services.
- **Design**:
  - SQLite-backed sliding-window correlator (`correlation_window_seconds=60`, scoped by `target_mode`).
  - Incoming alerts via `POST /api/v1/alerts/ingest` (single alert or batch alert storm) are grouped into an `IncidentGroup` when they fall within the sliding window AND share either the same service or a connected component in the known service topology.
  - **Primary Alert Election**: Chooses the deepest upstream (or earliest-fired) service in the topology as the primary trigger for a single LangGraph run; attaches all sibling alerts as `correlated_alerts` context so the agent sees the full blast radius without spawning duplicate runs.
  - **Metrics**: Tracks `raw_alert_count`, `incident_group_count`, and `noise_reduction_ratio` (e.g., 12 alerts -> 1 incident group = `91.7%` storm compression).

### 1.2 Deterministic OTel Service Topology & Root-Cause Walk (`backend/app/topology/service_graph.py`)
- **Why NOT LLM-extracted GraphRAG**: Microservice call dependencies are deterministic facts already present in OpenTelemetry traces (`parentSpanID` + `serviceName` + peer/db/mq tags).
- **Design**:
  - Builds a directed weighted service dependency graph directly from OTel spans (`ServiceNode`: `service`, `error_rate`, `p99_ms`, `first_anomaly_ts`, `role: "suspect_root" | "propagator" | "victim" | "healthy"`; `ServiceEdge`: `source`, `target`, `call_count`, `error_rate`, `avg_latency_ms`).
  - **Upstream Blame Scoring Algorithm**:
    - Computes an anomaly score per node from error rate & latency elevation.
    - Propagates blame upstream along call edges: if A calls B and B is anomalous (especially with `first_anomaly_ts(B) <= first_anomaly_ts(A)` or B accounts for >60% of A's slow span duration), A is downgraded as a downstream `victim` and B accumulates root-cause blame.
    - Emits ranked `suspect_roots` (Top-3) and deterministic `propagation_paths` via SSE `topology_analyzed`.

### 1.3 Least-Privilege Domain Multi-Agent Supervisor (`backend/app/graph/multi_agent.py`)
- Activated when `graph_mode="multi_agent"` (or per-request `graph_mode="multi_agent"`).
- Replaces monolithic planning/execution with a **Supervisor + 3 Real SRE Specialists**, each bound to a **strict least-privilege tool allowlist** (enforced programmatically, not just via prompts!):
  1. **`supervisor`**: Consumes golden snapshot + `TopologyAnalysis` + `recalled_memories` + `correlated_alerts` blast radius. Decides which specialist(s) to dispatch next (avoids wasting steps on irrelevant domains) and synthesizes evidence for `critic_verifier`.
  2. **`telemetry_agent`**: Allowlist = `{"query_prometheus", "query_otel_traces", "fetch_container_logs", "run_python_sandbox"}`. Specializes in metric correlation, Drain3 log clustering, and trace drill-down.
  3. **`data_infra_agent`**: Allowlist = `{"inspect_mysql_readonly", "query_prometheus", "fetch_container_logs"}`. Specializes in MySQL locks/EXPLAIN, Redis pool saturation, and RabbitMQ backlog/DLQ.
  4. **`code_fix_agent`**: Allowlist = `{"get_git_recent_diff", "fetch_container_logs"}`. Specializes in commit diff & symbol/method impact localization, and produces a **read-only unified `PatchProposal`** (`target_file`, `commit_sha`, `unified_diff`, `suggested_regression_test`) — NEVER mutates git/files automatically; passed into the existing HITL approval gate.
- **Shared Guardrails**:
  - All specialists share the exact same global `max_steps`, `token_budget`, `deadline_ts`, `call_hash` deduplication, Drain3 + ArtifactStore compaction, and `OpsTracer` span tracking (with `agent_name` recorded on spans).
  - Reuses the full V2 tail pipeline: `critic_verifier -> rca_report (anti-hallucination) -> remediation_approval (interrupt) -> post_fix_verify -> memory_commit`.

---

## 2. Updated V3 Architecture Flow

```text
[Alert Storm (12 alerts / 60s)]
          │
          ▼
  IncidentCorrelator (sliding window + topology component dedup -> 1 IncidentGroup, -91.7% storms)
          │
          ▼
       triage (3m snapshot + OTel TopologyGraph Upstream Blame + Episodic Memory recall)
          │
          ▼
     supervisor ──┬──► telemetry_agent (PromQL / OTel / Drain3 / Docker Sandbox)
          ▲       ├──► data_infra_agent (MySQL RO / Redis / MQ)
          │       └──► code_fix_agent (Git Diff -> Read-only PatchProposal diff)
          │                 │
          │                 ▼
          │             compactor (Drain3 + ArtifactStore + fast_model)
          │                 │
          │                 ▼
          └──── replan ◄─ critic_verifier ──► rca_report ──► remediation_approval (HITL)
                                                                      │
                                                                      ▼
                                                              post_fix_verify ──► memory_commit
```

---

## 3. V3 Data Contracts & SSE Extensions (Backward-Compatible)

### New Models in `backend/app/schemas/state.py`
```python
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
```

### New SSE Events (`backend/app/schemas/events.py`)
Append 3 backward-compatible event types:
- `topology_analyzed`: `TopologyAnalysis.model_dump()`
- `agent_delegated`: `{"specialist": "telemetry_agent" | "data_infra_agent" | "code_fix_agent", "reason": str, "allowed_tools": list[str]}`
- `patch_proposed`: `PatchProposal.model_dump()`

### New HTTP Routes
- `POST /api/v1/alerts/ingest` — accepts `{alerts: list[AlertPayload], scenario_id?: str}` and returns `{groups: list[IncidentGroup], raw_count: int, group_count: int, noise_reduction_ratio: float}`.
- `GET /api/v1/incidents/groups` — list recent correlated incident groups.
