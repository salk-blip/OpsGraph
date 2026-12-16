# AGENTS.md — OpsGraph Engineering Guidelines

You are implementing **OpsGraph**, an autonomous hypothesis-driven AIOps agent for microservice Root Cause Analysis (RCA) and human-in-the-loop remediation.

## 1. Source of Truth
Before writing any code, always read:
- `docs/V1_SPEC.md`, `docs/V2_SPEC.md`, & `docs/V3_SPEC.md` — architecture, directory layout, Pydantic/LangGraph state contracts, MCP tool specs, SSE protocol, episodic memory, post-fix verification, Langfuse tracing, OTel topology graph, alert storm correlation, least-privilege multi-agent orchestration, and security guardrails.
- `docs/MILESTONES.md`, `docs/MILESTONES_V2.md`, `docs/MILESTONES_V3.md`, `docs/MILESTONE_12_EVAL.md`, `docs/MILESTONE_13_BUGFIX.md`, `docs/MILESTONE_14_CORE.md`, `docs/MILESTONE_15_ADAPTIVE_MEMORY.md`, `docs/MILESTONE_16_HARD_BENCHMARK.md`, & `docs/MILESTONE_17_LIVE_QIWUJI.md` — staged execution plan, benchmark matrix, reliability fixes, dual-dimension RCA/capabilities/verifier, adaptive routing & memory governance, hard12 shortcut-free benchmark, live Qiwuji Java mall integration spec, and mandatory verification commands.

Only work on the Milestone explicitly requested by the user. Do not jump ahead into later Milestones.
Do NOT overwrite `frontend/` — the frontend has already been built and maintained separately; backend SSE events (`backend/app/schemas/events.py`) and HTTP routes must stay strictly compatible with `frontend/src/types/sse.ts`.

## 2. Locked Tech Stack (V1)
- **Backend**: Python 3.11+, FastAPI, LangGraph (`StateGraph`, `interrupt`, `Command`, `AsyncSqliteSaver`), `langchain-core`, Pydantic v2, `mcp` (FastMCP), `drain3`, `docker` SDK, `httpx`, `pytest` + `pytest-asyncio`.
- **Frontend**: React 18, TypeScript, Vite, Tailwind CSS, shadcn/ui, Recharts, React Flow (single-page 3-column SRE console + 1 Eval tab).
- **Sandbox Image**: `python:3.11-slim` with `pandas`, `numpy`, `scipy`, running as a non-root user.
- **Strictly Forbidden in V1**: Do NOT introduce Kubernetes, Kafka, Flink, ClickHouse, GraphRAG, login/RBAC systems, or multi-page admin dashboards.

## 3. Non-Negotiable Security & Reliability Guardrails
1. **Read-Only MySQL Guard (`mysql_ro.py`)**:
   - Must enforce regex whitelist before any DB execution.
   - ONLY allow single-statement `EXPLAIN ...`, `SHOW PROCESSLIST`, `SHOW FULL PROCESSLIST`, `SHOW ENGINE INNODB STATUS`, and read-only `SELECT ... FROM performance_schema...` / `information_schema...`.
   - Reject semicolons (`;`) with multiple statements and reject ALL DML/DDL/admin verbs (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `CREATE`, `GRANT`, `REVOKE`, `KILL`, `SET`).
2. **Docker Analysis Sandbox (`docker_runner.py`)**:
   - Every container run MUST enforce: `network_mode="none"`, `mem_limit="256m"`, `nano_cpus=500_000_000`, `read_only=True`, `pids_limit=64`, non-root user, and hard execution timeout (`10s`) with forced container kill + cleanup.
   - Mount only the requested `artifact_id` file as read-only (`ro`).
3. **Context Protection (`drain_compressor.py` + `artifact_store.py`)**:
   - Never inject raw multi-thousand-line logs or large trace JSON directly into `AIOpsState` or LLM message history.
   - Always compress logs via Drain3 templates and store raw payloads on disk referenced by `artifact_id`.
4. **Anti-Hallucination & Budget Circuit Breaker**:
   - `rca_report_node` MUST programmatically verify `set(report.cited_evidence_ids).issubset({e.id for e in evidence_board})`.
   - `executor_node` MUST deduplicate calls using `call_hash = md5(tool_name + canonical_json(args))`.
   - `critic_verifier_node` MUST enforce `step_count >= max_steps`, `token_used >= token_budget`, and `time.time() >= deadline_ts`, producing a graceful `partial_degraded` report rather than crashing.
5. **Human-in-the-Loop Remediation**:
   - Never auto-execute destructive or state-changing remediation commands. Always pause via LangGraph `interrupt()` and wait for explicit approval via `/api/v1/incidents/{thread_id}/approve`.

## 4. Dual-Mode Architecture (`TARGET_MODE`)
- Support `TARGET_MODE=mock` and `TARGET_MODE=live`.
- `mock` mode must run 100% offline against recorded realistic fixtures in `chaos/fixtures/` so all unit tests, E2E graph tests, and frontend demos work deterministically without external services.
- `live` mode connects to the target microservice stack (Prometheus, OpenTelemetry/Jaeger, Docker logs, read-only MySQL, Git repo).

## 5. Verification Discipline
- Never declare a Milestone complete without running its verification commands in `docs/MILESTONES.md` and reporting exact pass/fail output.
- Keep code modular, typed, and concise. Avoid speculative abstractions.
