# OpsGraph V1 Architecture & Technical Specification

> **Tagline**: An autonomous hypothesis-driven AIOps agent built with LangGraph, MCP, and Docker Sandbox for microservice root cause analysis (RCA) and human-in-the-loop remediation.

---

## 1. Repository Layout (Monorepo)

```text
OpsGraph/
├── AGENTS.md                          # Codex workspace rules & security guardrails
├── README.md                          # Architecture diagram, Demo GIF, Ablation Eval table
├── docker-compose.yml                 # Local orchestration for OpsGraph backend & frontend
├── .env.example                       # Environment variables template
├── docs/
│   ├── V1_SPEC.md                     # This specification
│   └── MILESTONES.md                  # Staged build & verification plan
│
├── sandbox_image/
│   └── Dockerfile                     # python:3.11-slim + pandas/numpy/scipy (non-root)
│
├── backend/
│   ├── pyproject.toml
│   ├── app/
│   │   ├── main.py                    # FastAPI app, CORS, lifespan (init checkpointer)
│   │   ├── config.py                  # Pydantic Settings (models, budgets, TARGET_MODE)
│   │   ├── api/
│   │   │   ├── incidents.py           # POST /api/v1/incidents/analyze (SSE), POST /approve, GET /artifacts/{id}
│   │   │   ├── chaos.py               # POST /api/v1/chaos/inject, POST /api/v1/chaos/reset
│   │   │   └── evals.py               # GET /api/v1/evals/latest
│   │   ├── schemas/
│   │   │   ├── state.py               # LangGraph AIOpsState & Pydantic v2 domain models
│   │   │   └── events.py              # Unified SSE event contract
│   │   ├── llm/
│   │   │   └── router.py              # Model router: fast_model vs reasoning_model (+ mock LLM for tests)
│   │   ├── mcp_server/
│   │   │   ├── server.py              # FastMCP server exposing 5 read-only diagnostic tools
│   │   │   ├── client.py              # Unified MCP/Adapter client (live | mock switch)
│   │   │   └── tools/
│   │   │       ├── prometheus.py      # PromQL query tool
│   │   │       ├── otel.py            # Slow/error trace & span inspection
│   │   │       ├── logs.py            # Docker SDK container log fetcher
│   │   │       ├── mysql_ro.py        # Whitelisted read-only MySQL diagnostics
│   │   │       └── git_diff.py        # Recent commits & code diff inspection
│   │   ├── context/
│   │   │   ├── drain_compressor.py    # Drain3 log template clustering
│   │   │   └── artifact_store.py      # Disk-backed raw output store indexed by artifact_id
│   │   ├── sandbox/
│   │   │   └── docker_runner.py       # Isolated Python sandbox + <=3 stderr self-repair loop
│   │   └── graph/
│   │       ├── prompts.py             # Structured prompts for Planner / Critic / RCA
│   │       ├── nodes.py               # 7 LangGraph nodes
│   │       ├── edges.py               # Conditional routing & circuit breakers
│   │       └── builder.py             # StateGraph compilation with checkpointer
│   └── tests/
│       ├── test_sql_guard.py
│       ├── test_drain_compressor.py
│       ├── test_sandbox_runner.py
│       ├── test_mcp_mock.py
│       └── test_graph_mock_e2e.py
│
├── chaos/
│   ├── scenarios/                     # L1/L2/L3 chaos fault YAML definitions (30+ scenarios)
│   ├── fixtures/                      # Recorded realistic mock fault data
│   ├── injector.py                    # Live fault injector & auto-reset for target microservice stack
│   └── eval_runner.py                 # Ablation runner: Single-LLM vs Naive-ReAct vs OpsGraph-V1
│
└── frontend/                          # React 18 + TS + Vite + Tailwind + shadcn/ui
    ├── package.json
    └── src/
        ├── types/sse.ts               # Mirrors backend/app/schemas/events.py
        ├── hooks/useIncidentStream.ts # SSE streaming + state reducer
        ├── components/
        │   ├── AlertSidebar.tsx       # Left: one-click chaos inject + alert list
        │   ├── TraceTimeline.tsx      # Center: live step cards, hypothesis badges, HITL approval card
        │   ├── EvidenceBoard.tsx      # Right: React Flow causal graph + cited evidences + RCA report
        │   └── EvalDashboard.tsx      # Top tab: Recharts ablation comparison & case table
        └── App.tsx
```

---

## 2. Core Data Contracts (`backend/app/schemas/state.py`)

```python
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


class RCAReport(BaseModel):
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

    critic_verdict: Literal["continue", "replan", "sufficient", "budget_exceeded"]
    critic_feedback: str
    hallucination_retries: int
    step_count: int
    max_steps: int
    token_used: int
    token_budget: int
    deadline_ts: float

    rca_report: RCAReport | None
    approval_decision: dict[str, Any] | None
```

---

## 3. LangGraph State Machine Topology

```text
START
  │
  ▼
triage (deterministic 3-min golden snapshot: metrics + container health + last 3 git commits)
  │
  ▼
planner (reasoning_model: generate/update ranked hypotheses & minimal verification tool calls)
  │
  ▼
executor (read-only MCP tools + isolated Docker Python sandbox with <=3 stderr self-repairs + dedup hash)
  │
  ▼
compactor (Drain3 log clustering + artifact disk persistence + fast_model evidence extraction)
  │
  ▼
critic_verifier (hard budget circuit breaker + causal closure check)
  ├── "continue" ──► executor
  ├── "replan"   ──► planner
  └── "finalize" ──► rca_report (structured RCA + programmatic cited_evidence_ids anti-hallucination check)
                       ├── "need_approval" ──► remediation_approval (LangGraph interrupt() HITL gate) ──► END
                       └── "done"          ──► END
```

---

## 4. Read-Only MCP Tool & Sandbox Contracts

| Tool Name | Purpose | Hard Constraints |
| :--- | :--- | :--- |
| `query_prometheus` | Query instant/range PromQL metrics | Max range window `60m`, timeout `5s` |
| `query_otel_traces` | Fetch slow/error traces & span tree by service/time | Max `20` traces per call |
| `fetch_container_logs` | Pull container stdout/stderr in time window | Max `10000` raw lines, immediately routed through Drain3 |
| `inspect_mysql_readonly` | Run diagnostic SQL (`EXPLAIN`, `SHOW PROCESSLIST`, etc.) | Regex whitelist + single-statement enforcement + read-only DB user |
| `get_git_recent_diff` | Inspect recent commits & file diffs | Read-only git operations, max `10` commits |
| `run_python_sandbox` | Run generated Python analysis over `artifact_id` files | `network_mode="none"`, `mem_limit="256m"`, `0.5 CPU`, `read_only=True`, `10s` kill timeout, `<=3` self-repair retries |

---

## 5. HTTP & SSE API Contract (`backend/app/schemas/events.py`)

### Endpoints
- `POST /api/v1/incidents/analyze` — accepts `AlertPayload` (optional `thread_id`), streams `text/event-stream`.
- `POST /api/v1/incidents/{thread_id}/approve` — accepts `{"approved": bool, "comment": str}`, resumes interrupted graph via `Command(resume=...)` and streams remaining SSE events.
- `GET /api/v1/artifacts/{artifact_id}` — returns raw persisted log/metric artifact for inspection in UI.
- `POST /api/v1/chaos/inject` & `POST /api/v1/chaos/reset` — triggers/resets target fault scenarios.
- `GET /api/v1/evals/latest` — returns latest ablation benchmark JSON for Eval Dashboard.

### SSE Event Envelope
```json
{
  "event": "node_start | snapshot_ready | hypotheses_updated | tool_call | evidence_added | interrupt_required | rca_completed | error",
  "thread_id": "inc-20261214-001",
  "step": 2,
  "ts": "2026-12-14T09:45:00Z",
  "payload": {}
}
```

---

## 6. Evaluation Benchmark Requirements (V1 Exit Criteria)
- **30+ reproducible scenarios** spanning `L1` (explicit error, ~20%), `L2` (performance degradation without 500s, ~40%), `L3` (cross-middleware cascading faults with log noise, ~40%).
- **3 ablation groups**:
  1. `Single-LLM Baseline` (alert + truncated raw logs)
  2. `Naive ReAct Baseline` (tools enabled, no Drain3 compression, no hypothesis planner)
  3. `OpsGraph V1` (full graph + Drain3 + sandbox + verifier)
- **Reported Metrics**: Root-cause Top-1 Accuracy, Avg Input Tokens, Avg Steps, Avg MTTR (seconds), Sandbox Self-Repair Rate, Write-Operation Interception Rate (must be 100%).
