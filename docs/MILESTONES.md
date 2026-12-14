# OpsGraph V1 — Staged Milestones for Codex

Execute **one Milestone at a time**. Do not start the next Milestone until all acceptance criteria of the current Milestone pass.

---

## Milestone 1: Backend Foundation, Context Engine & Safety Guardrails
**Scope**:
- Initialize `backend/pyproject.toml`, `.env.example`, and `sandbox_image/Dockerfile`.
- Implement:
  - `backend/app/config.py` (Settings for `TARGET_MODE`, model routing, budgets, DB/Prometheus/Docker config)
  - `backend/app/schemas/state.py` & `backend/app/schemas/events.py` (strictly matching `docs/V1_SPEC.md`)
  - `backend/app/context/drain_compressor.py` (Drain3 template clustering + compression stats)
  - `backend/app/context/artifact_store.py` (disk persistence & retrieval by `artifact_id`)
  - `backend/app/mcp_server/tools/mysql_ro.py` (regex whitelist validator + read-only executor)
  - `backend/app/sandbox/docker_runner.py` (Docker SDK isolated runner with strict limits + graceful mock fallback when Docker daemon is unavailable in unit tests, plus explicit container-config assertions)
- Implement unit tests:
  - `backend/tests/test_sql_guard.py` (must block `DROP`, `DELETE`, `UPDATE`, `INSERT`, `KILL`, multi-statement `;`, and allow `EXPLAIN`, `SHOW PROCESSLIST`)
  - `backend/tests/test_drain_compressor.py` (must compress 5,000 synthetic log lines into <=25 templates with >80% char reduction)
  - `backend/tests/test_sandbox_runner.py` (verify security flags, timeout handling, and self-repair retry cap <=3)

**Acceptance Command**:
```bash
cd backend && pytest tests/test_sql_guard.py tests/test_drain_compressor.py tests/test_sandbox_runner.py -v
```

---

## Milestone 2: Read-Only MCP Server & Realistic Mock Fault Fixtures
**Scope**:
- Implement the remaining 4 read-only tools under `backend/app/mcp_server/tools/`:
  - `prometheus.py`, `otel.py`, `logs.py`, `git_diff.py`
- Implement `backend/app/mcp_server/server.py` (FastMCP) and `backend/app/mcp_server/client.py` supporting `TARGET_MODE=live | mock`.
- Create 3 rich, realistic mock fault fixtures in `chaos/fixtures/`:
  1. `l1_order_npe.json` (code commit introduced NPE in `OrderService`)
  2. `l2_mysql_slow_lock.json` (HTTP P99 spike without 500s; OTel DB span slow -> MySQL lock/missing index)
  3. `l3_mq_cascade_noise.json` (RabbitMQ backlog -> callback thread pool exhaustion -> gateway 504, mixed with irrelevant WARN log noise)
- Implement `backend/tests/test_mcp_mock.py` verifying all 5 tools in `TARGET_MODE=mock` across all 3 fixtures.

**Acceptance Command**:
```bash
cd backend && pytest tests/test_mcp_mock.py -v
```

---

## Milestone 3: LangGraph State Machine, FastAPI SSE & HITL Approval
**Scope**:
- Implement `backend/app/llm/router.py` (fast_model vs reasoning_model + deterministic scripted mock LLM for offline E2E testing).
- Implement `backend/app/graph/prompts.py`, `nodes.py`, `edges.py`, `builder.py` with `AsyncSqliteSaver`.
- Enforce:
  - Deterministic `triage_node` golden snapshot
  - `call_hash` duplicate-call prevention in `executor_node`
  - Drain3 + `artifact_store` in `compactor_node`
  - Hard budget circuit breaker (`max_steps`, `token_budget`, `deadline_ts`) -> `partial_degraded`
  - Programmatic `cited_evidence_ids` anti-hallucination verification in `rca_report_node`
  - Native `interrupt()` + `Command(resume=...)` in `remediation_approval_node`
- Implement FastAPI routes in `backend/app/main.py`, `api/incidents.py`, `api/chaos.py`, `api/evals.py`.
- Implement `backend/tests/test_graph_mock_e2e.py` covering:
  1. Full L3 cascading fault RCA flow
  2. Budget exceeded -> `partial_degraded` graceful fallback
  3. Anti-hallucination retry/filtering when fabricated evidence ID is produced
  4. `interrupt()` pause + `/api/v1/incidents/{thread_id}/approve` resume flow

**Acceptance Command**:
```bash
cd backend && pytest tests/ -v
```

---

## Milestone 4: Single-Page SRE Console Frontend (Completed by Antigravity ✅)
**Note for Codex**: `frontend/` has already been built with a Neo-Bento cartoon SRE console (`OpsBot` mascot, 3-column layout, React Flow causal graph, Recharts P99 curve, HITL approval card, Artifact drawer, and Eval Dashboard). Do NOT regenerate or overwrite `frontend/`. Only align backend SSE/API responses with `frontend/src/types/sse.ts`.

---

## Milestone 5: Live Target Integration, 30+ Chaos Scenarios & Ablation Benchmark
**Scope**:
- Implement `chaos/injector.py` and 30+ YAML fault scenarios under `chaos/scenarios/` covering DB, Cache/MQ, Code/JVM, Network/Config, and Cascading faults (L1/L2/L3) against the live Docker Compose microservice stack.
- Implement `chaos/eval_runner.py` to execute the 3 ablation baselines (`Single-LLM`, `Naive-ReAct`, `OpsGraph-V1`), output `eval_report.json` (served by `/api/v1/evals/latest`), and generate a Markdown summary table for `README.md`.
- Write root `README.md` with architecture diagram, quickstart, ablation table, and Badcase analysis template.

**Acceptance Command**:
```bash
cd backend && pytest tests/ -v
python chaos/eval_runner.py --mode mock --limit 3
```
