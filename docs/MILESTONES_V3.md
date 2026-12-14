# OpsGraph V3 — Staged Milestones for Codex

Execute **one Milestone at a time**. All existing 89 V1+V2 tests MUST remain 100% passing at every stage. Do NOT modify `frontend/`.

---

## Milestone 9: Deterministic OTel Service Topology & Alert Storm Correlation
**Scope**:
- Extend `backend/app/schemas/state.py` (`ServiceNode`, `ServiceEdge`, `TopologyAnalysis`, `PatchProposal`, `IncidentGroup`, plus V3 optional fields on `AIOpsState`) and `backend/app/schemas/events.py` (append `topology_analyzed`, `agent_delegated`, `patch_proposed`).
- Extend `backend/app/config.py` and `.env.example` with:
  - `graph_mode: Literal["single", "multi_agent"] = "single"` (default keeps V1/V2 behavior intact; opt-in per config or request)
  - `correlation_window_seconds: int = 60`
  - `correlation_db: Path = Path("opsgraph_correlation.sqlite")`
- Implement `backend/app/topology/service_graph.py`:
  - Build directed `ServiceNode` + `ServiceEdge` graph from Jaeger/OTel span trees (`parentSpanID` / `references` + service/peer/db/mq tags).
  - Implement deterministic upstream blame scoring algorithm that downgrades downstream victims and ranks `suspect_roots`.
  - Expose helper `analyze_topology(traces, metrics=None) -> TopologyAnalysis`.
- Implement `backend/app/correlation/storm_correlator.py`:
  - SQLite-backed sliding-window correlator (`mode`-isolated).
  - Deduplicate & merge alerts within `correlation_window_seconds` sharing a service or connected topology component into one `IncidentGroup`.
  - Elect the deepest upstream (or earliest-fired) service as `primary_alert` and compute `noise_reduction_ratio`.
- Implement `backend/app/api/alerts.py` (`POST /api/v1/alerts/ingest`, `GET /api/v1/incidents/groups`) and register in `main.py`.
- Wire `triage_node` to optionally run `analyze_topology(...)` when traces are available and emit `topology_analyzed`.
- Write `backend/tests/test_v3_topology_and_storm.py` covering:
  1. Multi-hop OTel trace (gateway -> order-service -> rabbitmq) correctly marks `rabbitmq` / upstream root highest blame and `gateway` as `victim`.
  2. 12-alert cascading storm within 60s collapses into 1 `IncidentGroup` (`noise_reduction_ratio >= 0.90`) with correct upstream primary alert election; unrelated service outside topology forms a separate group; expired window starts a new group.
  3. `POST /api/v1/alerts/ingest` and `GET /api/v1/incidents/groups` API contract tests.

**Acceptance Command**:
```bash
cd backend && pytest tests/ -v
```

---

## Milestone 10: Least-Privilege Domain Multi-Agent Supervisor & Patch Proposals
**Scope**:
- Implement `backend/app/graph/multi_agent.py`:
  - Define strict programmatic tool allowlists per specialist:
    - `telemetry_agent`: `{"query_prometheus", "query_otel_traces", "fetch_container_logs", "run_python_sandbox"}`
    - `data_infra_agent`: `{"inspect_mysql_readonly", "query_prometheus", "fetch_container_logs"}`
    - `code_fix_agent`: `{"get_git_recent_diff", "fetch_container_logs"}`
  - Enforce hard permission guard: any attempt by a specialist to call a tool outside its allowlist MUST be blocked programmatically with a clear error record (and covered by a dedicated security unit test!).
  - Implement `supervisor_node`, specialist dispatch execution, and `code_fix_agent` read-only `PatchProposal` generation (extracting target file/commit + unified diff + suggested regression test without mutating files/git).
  - Emit `agent_delegated` on every specialist dispatch and `patch_proposed` when `code_fix_agent` emits a patch proposal.
  - Record specialist `agent_name` metadata into `OpsTracer` spans for per-agent cost/latency attribution.
  - Compile multi-agent graph reusing existing `triage`, `compactor`, `critic_verifier`, `rca_report`, `remediation_approval` (HITL), `post_fix_verify`, and `memory_commit` nodes so all V2 closed-loop guarantees remain intact.
- Update `backend/app/api/incidents.py`: allow optional `graph_mode: Literal["single", "multi_agent"] | None = None` and optional `correlated_alerts: list[AlertPayload] = []` on `POST /api/v1/incidents/analyze`.
- Write `backend/tests/test_v3_multi_agent.py` covering:
  1. L3 cascading fault in `graph_mode="multi_agent"` dispatches `telemetry_agent` + `data_infra_agent`, emits `topology_analyzed` & `agent_delegated`, reaches confirmed RCA, and preserves HITL + Post-fix + Memory loop.
  2. L1 code NPE in `graph_mode="multi_agent"` dispatches `code_fix_agent` and emits read-only `patch_proposed` (`unified_diff` non-empty, zero filesystem/git mutation).
  3. Least-privilege security test: `code_fix_agent` attempting `inspect_mysql_readonly` or `data_infra_agent` attempting `get_git_recent_diff` is programmatically blocked.
  4. Global budget circuit breaker works across multi-agent turns (`partial_degraded`).

**Acceptance Command**:
```bash
cd backend && pytest tests/ -v
```

---

## Milestone 11: V3 Benchmark Comparison & README V3 Finalization
**Scope**:
- Upgrade `chaos/eval_runner.py`:
  - Add `--compare-v3` flag to benchmark `OpsGraph V2 (Single-Agent)` vs `OpsGraph V3 (Multi-Agent + Topology + Storm Correlation)` on the 36 scenarios, reporting:
    - Top-1 Accuracy (overall and L3 cascading subset)
    - Avg Steps, Avg Input Tokens, Per-Specialist Dispatch Distribution
    - Alert Storm Noise Reduction benchmark (simulating 12-alert storms across L3 scenarios)
  - Ensure `--mode llm-replay` also supports `--graph-mode multi_agent`.
- Write `backend/tests/test_v3_eval_runner.py` verifying `--compare-v3 --limit 3` and storm compression metrics.
- Update root `README.md` to **OpsGraph V3** with updated Mermaid diagram (Alert Storm Correlator + OTel Topology Graph + Supervisor/3 Specialists + V2 Closed Loop), V3 benchmark results, and clear honesty boundaries.

**Acceptance Command**:
```bash
cd backend && pytest tests/ -v
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --limit 3 --compare-v3
```
