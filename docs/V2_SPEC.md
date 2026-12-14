# OpsGraph V2 Architecture & Technical Specification

> **V2 Theme**: From read-only diagnosis to **self-verifying closed-loop operations, self-improving episodic memory, and production LLM observability**.

---

## 1. V2 Incremental Scope (Built on V1)

V2 keeps 100% backward compatibility with V1 APIs and tests, adding four production-grade capabilities:

1. **Post-Fix Automated Health Verification (`post_fix_verify_node`)**
   - After human approval (`approved=True`), the graph verifies whether the target service actually recovered rather than closing blindly.
   - Waits a configurable observation window (`post_fix_wait_seconds`, default `30` in live mode, `0` in mock/test mode), then re-queries Prometheus `http_p99_ms` and `error_rate` against pre-fix peaks.
   - **Branch A (`recovered`)**: P99 drops by >=50% (or <=200ms) AND `error_rate < 1%` -> proceeds to `memory_commit_node` -> `END`.
   - **Branch B (`unrecovered`)**: If `reverify_reentries < max_reverify_reentries` (default `1`), injects the failed verification evidence into `critic_feedback`, increments `reverify_reentries`, and loops back to `planner_node` for a second deeper investigation pass! If already retried, emits `partial_degraded` escalation notice and ends safely.

2. **Episodic Incident Fingerprint Memory (`backend/app/memory/episodic_store.py`)**
   - SQLite-backed lightweight episodic memory (zero heavy vector DB dependency; uses TF-IDF / token + Drain3 template cosine similarity so unit tests and offline runs are 100% deterministic).
   - **Schema (`IncidentFingerprint`)**:
     - `case_id`, `service`, `alert_title`, `root_cause_category`, `root_cause_summary`, `top_log_templates: list[str]`, `effective_tools: list[str]`, `verified_runbook: str`, `created_at: str`.
   - **Anti-Pollution Write Guard**:
     - ONLY commits a fingerprint in `memory_commit_node` when ALL conditions hold:
       1. `rca_report.status == "confirmed"`
       2. `approval_decision["approved"] is True`
       3. `post_fix_verification.status == "recovered"`
     - Unverified, rejected, or degraded runs NEVER pollute memory.
   - **Recall & Prior Injection**:
     - At the end of `triage_node`, query `EpisodicMemoryStore.search(service, alert_title, log_templates, top_k=2, min_score=0.45)`.
     - Recalled fingerprints are stored in `state["recalled_memories"]` and emitted via SSE `memory_recalled`.
     - `planner_node` uses recalled memories as high-priority prior hypotheses, **but MUST still verify them via read-only tools** (never skip verification).

3. **LLM Observability & Cost Tracing (`backend/app/observability/tracer.py`)**
   - Unified `OpsTracer` recording per-incident trace spans (`node`, `llm_generation`, `tool_call`):
     - Tracks `model_tier` (`fast` vs `reasoning`), `model_name`, `prompt_tokens`, `completion_tokens`, `latency_ms`, and `estimated_cost_usd`.
   - **Pluggable Langfuse Exporter**:
     - If `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are configured (supports cloud or self-hosted `LANGFUSE_HOST`), exports real Langfuse traces/generations tagged with `thread_id` and `scenario_id`, returning `trace_url`.
     - Otherwise gracefully records traces into local SQLite (`traces` table) without failing or requiring network access.
   - Emits SSE `trace_summary` at completion with token breakdown by tier, total cost, and optional `trace_url`.

4. **V2 Evaluation Upgrades (`chaos/eval_runner.py`)**
   - **Cold vs Warm Memory Benchmark**: Measures step reduction, token reduction, and latency speedup when episodic memory recalls prior verified fingerprints.
   - **Real LLM Blind Replay Mode (`--mode llm-replay`)**: Replays the 36 recorded scenarios against real OpenAI-compatible / Qwen endpoints configured in `.env` (supports `--limit N` for low-cost smoke tests), outputting genuine model Top-1 accuracy, real token usage, estimated cost, and Badcase details (`source="backend_live"`).

---

## 2. Updated LangGraph V2 Topology

```text
START
  │
  ▼
triage (golden 3m snapshot + EpisodicMemoryStore.search -> emit memory_recalled)
  │
  ▼
planner (uses recalled_memories as verified-required priors -> hypotheses + tool calls)
  │
  ▼
executor ──► compactor ──► critic_verifier
  ▲  ▲                          │
  │  └────── "continue" ────────┤
  └───────── "replan" ──────────┤
                                └── "finalize" ──► rca_report
                                                      ├── "done" ──────────► END
                                                      └── "need_approval" ─► remediation_approval (interrupt)
                                                                                ├── rejected ──► END
                                                                                └── approved ──► post_fix_verify (wait + re-query metrics)
                                                                                                   ├── recovered ──────────────────► memory_commit ──► END
                                                                                                   ├── unrecovered & retries < 1 ──► planner (auto re-investigate!)
                                                                                                   └── unrecovered & exhausted ────► END (escalated)
```

---

## 3. State & SSE Contract Extensions (Backward-Compatible)

### Additional Fields in `AIOpsState` (`backend/app/schemas/state.py`)
```python
class IncidentFingerprint(BaseModel):
    case_id: str
    service: str
    alert_title: str
    root_cause_category: Literal["db", "cache_mq", "code_jvm", "network_config", "cascading"]
    root_cause_summary: str
    top_log_templates: list[str] = Field(default_factory=list)
    effective_tools: list[str] = Field(default_factory=list)
    verified_runbook: str = ""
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
```
New optional/defaulted keys on `AIOpsState`:
- `recalled_memories: list[IncidentFingerprint]`
- `post_fix_verification: PostFixVerification | None`
- `reverify_reentries: int` (default `0`)
- `trace_id: str`
- `trace_url: str | None`
- `cost_usd: float` (default `0.0`)

### New SSE Events (`backend/app/schemas/events.py`)
Append 3 event types to `SSEEvent.event` Literal (all existing 8 V1 events remain unchanged):
- `memory_recalled`: `{"matches": [IncidentFingerprint...], "count": int}`
- `post_fix_verified`: `PostFixVerification.model_dump()`
- `trace_summary`: `{"trace_id": str, "trace_url": str | None, "fast_tokens": int, "reasoning_tokens": int, "total_cost_usd": float, "langfuse_enabled": bool}`

### New HTTP Routes
- `GET /api/v1/memories` — list stored verified `IncidentFingerprint` entries (limit 50).
- `DELETE /api/v1/memories/{case_id}` — remove a stored memory entry (for demo reset / hygiene).
- `GET /api/v1/traces/{thread_id}` — return local trace span timeline & model tier cost breakdown.
