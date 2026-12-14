# OpsGraph V2 — Staged Milestones for Codex

Execute **one Milestone at a time**. All existing V1 tests (61 tests) MUST continue passing at every stage. Do NOT modify `frontend/`.

---

## Milestone 6: Episodic Memory & Post-Fix 30s Health Verification Loop
**Scope**:
- Extend `backend/app/schemas/state.py` (`IncidentFingerprint`, `PostFixVerification`, new V2 fields on `AIOpsState` initialized cleanly in `initial_state`) and `backend/app/schemas/events.py` (add `memory_recalled`, `post_fix_verified`, `trace_summary`).
- Extend `backend/app/config.py` and `.env.example` with:
  - `memory_db: Path = Path("opsgraph_memory.sqlite")`
  - `post_fix_wait_seconds: int = 30` (override to `0` in mock/tests)
  - `max_reverify_reentries: int = 1`
  - `memory_min_score: float = 0.45`
- Implement `backend/app/memory/episodic_store.py`:
  - SQLite persistence for `IncidentFingerprint`.
  - Deterministic TF-IDF / token + log-template cosine similarity search (`search(...)`) with `min_score` cutoff and `top_k`.
  - CRUD helpers (`save`, `list_recent`, `delete`).
- Update `backend/app/graph/nodes.py`, `edges.py`, `builder.py`:
  - `triage_node`: recall matching fingerprints from `EpisodicMemoryStore` and emit `memory_recalled` when non-empty.
  - `planner_node` & `prompts.py`: inject `recalled_memories` as prior hypotheses that MUST still be verified by tools; update scripted mock router so warm-memory runs take fewer steps than cold-start runs while still running verification tools.
  - Add `post_fix_verify_node`: after approved remediation, wait `post_fix_wait_seconds` (in live mode) and re-query metrics via `MCPClient` (support mock `post_fix_metrics` in fixtures, including a simulated unrecovered failure case for testing). Emit `post_fix_verified`.
  - Add `memory_commit_node`: commit fingerprint ONLY when `rca_report.status == "confirmed"` AND `approval_decision["approved"] is True` AND `post_fix_verification.status == "recovered"`.
  - Update edges: `remediation_approval` -> (`post_fix_verify` if approved else `END`); `post_fix_verify` -> (`memory_commit` if recovered, `planner` if unrecovered and `reverify_reentries < max_reverify_reentries`, else `END`).
- Implement `backend/app/api/memories.py` (`GET /api/v1/memories`, `DELETE /api/v1/memories/{case_id}`) and register in `main.py`.
- Implement `backend/tests/test_v2_memory_and_postfix.py` covering:
  1. Approved + recovered -> `post_fix_verified(recovered)` -> fingerprint persisted in SQLite.
  2. Rejected OR degraded OR unrecovered -> anti-pollution guard blocks writing to memory.
  3. Unrecovered first check -> loops back to `planner` (`reverify_reentries == 1`), second unrecovered escalates cleanly without infinite loop.
  4. Warm memory recall on repeat incident emits `memory_recalled` and converges in fewer steps than cold start while still executing verification tools.

**Acceptance Command**:
```bash
cd backend && pytest tests/ -v
```

---

## Milestone 7: Langfuse Trace Integration & Local Cost Observability
**Scope**:
- Extend `backend/app/config.py` and `.env.example` with optional Langfuse settings (`langfuse_public_key`, `langfuse_secret_key`, `langfuse_host`, `fast_model_cost_per_1k`, `reasoning_model_cost_per_1k`).
- Implement `backend/app/observability/tracer.py`:
  - `OpsTracer` supporting dual backend:
    1. Optional Langfuse SDK export when keys are configured (graceful no-op fallback if SDK/network unavailable; never crashes diagnosis).
    2. Always-on local SQLite trace/span store (`trace_id`, `thread_id`, spans for nodes / LLM generations / tool calls, split `fast_tokens` vs `reasoning_tokens`, `total_cost_usd`, `trace_url`).
- Wire `OpsTracer` into `backend/app/llm/router.py`, `backend/app/graph/builder.py`, and `backend/app/api/incidents.py`:
  - Record every node execution, LLM generation (with tier/tokens/latency/cost), and tool call.
  - Emit `trace_summary` SSE event at run completion.
- Implement `GET /api/v1/traces/{thread_id}` in `backend/app/api/traces.py` and register in `main.py`.
- Implement `backend/tests/test_v2_tracing.py` covering:
  1. Local trace persistence and `/api/v1/traces/{thread_id}` response with split fast/reasoning token & cost totals.
  2. Mocked Langfuse exporter receives trace + generation spans and returns `trace_url`.
  3. Langfuse export failure gracefully degrades without breaking incident diagnosis.

**Acceptance Command**:
```bash
cd backend && pytest tests/ -v
```

---

## Milestone 8: Real LLM Blind Replay Eval & Cold-vs-Warm Memory Benchmark
**Scope**:
- Upgrade `chaos/eval_runner.py`:
  1. Add `--compare-memory` flag in mock mode to benchmark `OpsGraph V2 (Cold)` vs `OpsGraph V2 (Warm Memory)` and report step/token reduction in Markdown + JSON.
  2. Add `--mode llm-replay` supporting real OpenAI-compatible / Qwen API execution over the 36 scenarios (with `--limit N`, strict budget guard, per-case cost & real token tracking, `source="backend_live"`, and Badcase export to `chaos/badcases.md`).
- Update `backend/tests/test_v2_eval_runner.py` to test `--compare-memory` and mocked HTTP `--mode llm-replay --limit 3`.
- Update root `README.md` with V2 architecture diagram (Post-fix loop + Episodic Memory + Langfuse), Cold-vs-Warm benchmark section, and `--mode llm-replay` usage guide.

**Acceptance Command**:
```bash
cd backend && pytest tests/ -v
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --limit 3 --compare-memory
```
