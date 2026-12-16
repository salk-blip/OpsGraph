# Milestone 15 — 自适应路由（Single / Multi / Adaptive）与长期记忆污染治理

> **定位**：4 步封神路线（M14 → M17）的第二步，解决真实 24 例盲测暴露出的另外两个面试必问核心问题：
> 1. **什么时候该用单 Agent、什么时候该用多 Agent？** — 引入零额外 LLM 成本的确定性 `adaptive` 路由，单点故障走 Single-Agent（省 Token、低延迟），跨服务多跳传播/告警风暴自动切 Multi-Agent（专攻级联），支持 `Single vs Multi vs Adaptive` 三方公平对照。
> 2. **如何防止错误诊断进入情景记忆并不断自我强化（Memory Negative Transfer）？** — 基于真实盲测发现的“冷启动 6 例误判入库后，热启动 6/6 继续犯错”问题，建立记忆可信度评分、写入质量门槛、冲突自动降权、召回期新鲜证据一致性比对以及负反馈撤销 API，并量化输出 **记忆负迁移率与错误强化率**。

---

## 0. 红线与兼容性约束（强制）

1. **零回归**：原有 **162 项 pytest 必须 100% 通过**（`cd backend && .\.venv\Scripts\pytest.exe tests/ -v`）。
2. **严格向后兼容**：
   - 禁止修改 `frontend/`、`chaos/scenarios/*.yaml`、`chaos/fixtures/*.json` 及历史真测报告 `chaos/eval_matrix_live24.json`、`chaos/eval_matrix_live24_after.json`。
   - `GRAPH_MODE` 默认值保持 `"single"`；现有 `GET /api/v1/memories`、`DELETE /api/v1/memories/{case_id}`、`POST /api/v1/incidents/analyze` 行为严格向后兼容。
   - 保持 `eval_runner.py` 默认 `--compare-matrix`（未传 `--include-adaptive` 时）的 `ARMS` 仍为 `("single_cold", "single_warm", "multi_cold", "multi_warm")`，确保 `test_m12_rich_eval_matrix.py` 零修改通过。
3. **严禁作弊与泄题**：记忆写入、降权与冲突检测严禁读取任何评测标准答案（`expected_root_cause_category` / YAML 真值）；一切决策仅基于系统真实观测数据与验证结果。
4. **开发与测试阶段严禁发起真实付费 LLM HTTP 请求**。

---

## 1. 自适应 Agent 路由（`graph_mode="adaptive"`）

### 1.1 配置与契约扩展
- `backend/app/config.py`：`graph_mode: Literal["single", "multi_agent", "adaptive"] = "single"`（默认仍为 `"single"`）。
- `backend/app/schemas/state.py`：
  - `AIOpsState.graph_mode: Literal["single", "multi_agent", "adaptive"]`
  - 新增状态字段：`resolved_graph_mode: Literal["single", "multi_agent"]`、`routing_reason: str`（记录自适应分流的确定性理由）。
- `backend/app/api/incidents.py`：`Analyze.graph_mode` 扩展为 `Literal["single", "multi_agent", "adaptive"] | None = None`。

### 1.2 确定性复杂度评估路由器（零额外 LLM 成本）
在 `backend/app/graph/nodes.py`（或 `backend/app/graph/routing.py`）实现纯函数 `select_execution_route(state: AIOpsState) -> tuple[Literal["single", "multi_agent"], str]`：

- 若 `state["graph_mode"] in ("single", "multi_agent")`，直接返回对应模式，不改变既有行为。
- 若 `state["graph_mode"] == "adaptive"`，在 `triage_node` 完成快照、能力发现与 OTel 拓扑分析后，基于以下**真实观测信号**做确定性路由：
  1. **跨服务告警风暴**：`len(correlated_alerts) >= 2` 且涉及 ≥ 2 个不同服务 → 路由至 `"multi_agent"`；
  2. **多跳故障传播链**：`topology` 存在长度 ≥ 3 个不同服务的 `propagation_paths`，或 `topology.nodes` 含 ≥ 3 个服务且同时出现 `suspect_root`、`propagator`、`victim` → 路由至 `"multi_agent"`；
  3. **其他单点 / 2 跳直接依赖故障**（无风暴且无 ≥ 3 跳传播）→ 路由至 `"single"`（省去 Supervisor 调度开销）。
- 将 `resolved_graph_mode` 与 `routing_reason` 写入状态，并在 `initial_snapshot` 中以紧凑只读字段（`routing_mode`、`routing_reason`）附带在既有 `snapshot_ready` SSE 事件中（不新增未定义的前端 SSE 事件类型，保持 `frontend/src/types/sse.ts` 兼容）。

### 1.3 统一自适应图构建（`backend/app/graph/builder.py`）
- 当 `settings.graph_mode == "adaptive"` 时，编译同时包含单 Agent 分支（`planner → executor`）与多 Agent 分支（`supervisor → telemetry_agent/data_infra_agent/code_fix_agent`）的统一 LangGraph `StateGraph`：
  - `START → triage`
  - `triage` 条件边：按 `state["resolved_graph_mode"]` 分流至 `"supervisor"` 或 `"planner"`；
  - 单 Agent 分支：`planner → executor → compactor → critic_verifier`；
  - 多 Agent 分支：`supervisor → (specialist | critic_verifier)`，`specialist → compactor → critic_verifier`；
  - `critic_verifier` 条件边：
    - `sufficient` / `stalled` / `budget_exceeded` → `"rca_report"`
    - `replan` → `"supervisor"`（当 `resolved_graph_mode == "multi_agent"`）否则 `"planner"`
    - `continue` → `"supervisor"`（当 `resolved_graph_mode == "multi_agent"`）否则 `"executor"`
  - `post_fix_verify` 条件边：复检失败重入时按 `resolved_graph_mode` 回到 `"supervisor"` 或 `"planner"`。
- **权限与追踪隔离保证**：
  - `executor_node` 仅在以 specialist 身份调用（`agent is not None`）时执行 `ALLOWED_TOOLS` 角色隔离；单 Agent 分支（`agent is None`）保持原有完整只读工具权限，二者互不干扰。
  - `OpsTracer` 的 `agent_name` 在自适应图走到多 Agent 分支时准确记录对应专家名，走到单 Agent 分支时为 `None`。
  - 服务重启后通过 SQLite Checkpointer 恢复审批（`/approve`）必须与单/多模式一样完整支持 `adaptive` 模式！

---

## 2. 长期记忆污染治理与负迁移防护

### 2.1 `IncidentFingerprint` 可信度与生命周期扩展（`backend/app/schemas/state.py`）
全部为**可选/带默认值字段**，严格兼容历史 SQLite 记忆反序列化：

```python
    root_cause_domain: Literal["db", "cache_mq", "code_jvm", "network_config", "unknown"] | None = None
    impact_type: Literal["isolated", "cascading", "unknown"] | None = None
    root_service: str | None = None
    trust_score: float = Field(default=1.0, ge=0.0, le=1.0)
    status: Literal["active", "demoted", "revoked"] = "active"
    negative_feedback_count: int = Field(default=0, ge=0)
    evidence_count: int = Field(default=0, ge=0)
```

### 2.2 写入门槛升级与冲突降权（`nodes.py` + `episodic_store.py`）
在 `backend/app/config.py` 新增可选配置（带安全默认值）：
- `memory_min_confidence: float = Field(default=0.65, ge=0.0, le=1.0)`
- `memory_min_trust: float = Field(default=0.4, ge=0.0, le=1.0)`

在 `memory_commit_node` 保留原有三重门禁（`confirmed` + `approved` + `recovered`）基础上，新增**两道质量门禁**：
1. **确定性一致性门禁**：`verify_rca_report(report, state)` 必须返回空列表（不允许未通过 M14 一致性校验的报告入库）。
2. **置信度与证据底线**：`report.confidence >= settings.memory_min_confidence` 且 `len(report.cited_evidence_ids) >= 1`。
3. **写入期初始可信度与历史冲突降权**：
   - 新入库记忆 `trust_score = min(1.0, max(0.5, float(report.confidence)))`，`evidence_count = len(report.cited_evidence_ids)`，并记录 `root_cause_domain`、`impact_type`、`root_service`。
   - `EpisodicMemoryStore.save()` 写入前检测同 `mode` + 同 `service` 下高相似度（cosine ≥ 0.75）且 `root_cause_category` 不同的已有 `active` 记忆：自动对旧冲突记忆降权（`trust_score = round(old.trust_score * 0.5, 4)`，若 `< 0.6` 标记 `status = "demoted"`），防止互相矛盾的历史结论长期共存。

### 2.3 召回期信任过滤与“新鲜证据一致性防负迁移检查”
1. **`EpisodicMemoryStore.search()` 升级**：
   - 自动过滤 `status == "revoked"` 或 `trust_score < min_trust` 的记忆；
   - 排序分由 `effective_score = cosine_score * trust_score` 决定（`similarity_score` 仍记录原始相似度或有效分，保证阈值清晰；被降权记忆自然排后或被过滤）。
2. **召回期新鲜证据冲突检测（零额外 LLM 成本）**：
   - 在 `backend/app/graph/verifier.py` 新增纯函数 `check_memory_conflicts(memories: list[IncidentFingerprint], state: AIOpsState) -> list[str]`：
     - 当 `recalled_memories` 非空且当前已收集新鲜观测（`evidence_board`、`topology`、`capabilities`）时，检查历史记忆是否与当前现场明显矛盾：
       - **级联冲突**：历史记忆标记 `root_cause_category == "cascading"`（或 `impact_type == "cascading"`），但当前现场仅为 2 跳直接依赖、无跨服务风暴且新鲜证据中无次生衰竭特征；
       - **根因服务冲突**：历史记忆指定了 `root_service`，但当前拓扑与观测能力及新鲜证据中完全未出现该服务；
       - **低可信/已降权警示**：记忆 `status == "demoted"` 或 `trust_score < 0.7`，提醒模型仅作低权重参考。
     - 当检测到任何冲突时：
       - 在 `critic_verifier_node`、`planner_node` / `supervisor_node` 与 `rca_report_node` 的输入中附带 `memory_conflict_warnings: list[str]`，明确指示模型：**忽略冲突的历史记忆，完全以当前新鲜工具证据为准！**
       - 在 `prompts.py` 同步增加一句清晰通用指令：`If memory_conflict_warnings is non-empty, discard the conflicting historical memory and diagnose solely from fresh evidence.`

### 2.4 负反馈与撤销接口（`backend/app/api/memories.py` + `episodic_store.py`）
新增人工/运维反馈接口，支持线上发现误诊后立即治理记忆：

```http
POST /api/v1/memories/{case_id}/feedback
Content-Type: application/json
{"useful": false, "reason": "误将 Redis 单点故障归类为级联"}
```

- 在 `EpisodicMemoryStore` 新增 `record_feedback(case_id: str, useful: bool, reason: str = "") -> IncidentFingerprint | None`：
  - `useful=False`：`negative_feedback_count += 1`，`trust_score = max(0.0, round(trust_score - 0.35, 4))`；若 `trust_score < 0.3` 或 `negative_feedback_count >= 2` 则 `status = "revoked"`，否则若 `trust_score < 0.6` 则 `status = "demoted"`。
  - `useful=True`：若状态不为 `revoked`，则 `trust_score = min(1.0, round(trust_score + 0.1, 4))`，若恢复至 `>= 0.6` 可回到 `status = "active"`；已 `revoked` 记忆不可被正向反馈复活。
- 找不到 `case_id` 返回 `404`。

---

## 3. 评测脚本扩展（`chaos/eval_runner.py`）

严格向后兼容旧参数与旧单测：
1. `--graph-mode` 选项扩展为 `["single", "multi_agent", "adaptive"]`。
2. 新增可选参数 `--include-adaptive`（配合 `--compare-matrix` 使用）：
   - 不传 `--include-adaptive` 时：`ARMS` 保持 4 臂（`single_cold`, `single_warm`, `multi_cold`, `multi_warm`），所有旧测试 100% 不变。
   - 传入 `--include-adaptive` 时：扩展为 **6 臂矩阵**（额外增加 `adaptive_cold`、`adaptive_warm`，使用独立隔离的 `memory_adaptive.db`），并在 `matrix_comparison` 中记录 `adaptive_routing` 统计（`routed_single` 次数、`routed_multi` 次数及按 L1/L2/L3 的分流明细）。
3. 在 `matrix_comparison` 中新增 **`memory_governance` 统计**（对 `single`、`multi` 以及开启时的 `adaptive` 分别计算）：
   - `cold_right_warm_wrong`（真实负迁移数）
   - `cold_wrong_warm_recalled_still_wrong`（错误记忆强化数）
   - `cold_wrong_warm_corrected`（热启动纠偏数）
   - `negative_transfer_rate`（`cold_right_warm_wrong / total * 100`）
   - `error_reinforcement_rate`（`cold_wrong_warm_recalled_still_wrong / max(1, cold_wrong_and_recalled) * 100`，无该类样本时为 `0.0`）
   - Markdown 报告自动渲染“记忆负迁移与错误强化统计表”与“自适应路由分流表”（当开启 `--include-adaptive` 时）。

---

## 4. 专项测试与强制验收命令

### 新增测试文件
- `backend/tests/test_m15_adaptive_and_memory_governance.py`，至少覆盖：
  1. 自适应路由确定性分流：L1/L2 单点/2 跳场景路由至 `single`（不调用 Supervisor/Specialist），L3 多跳/风暴场景路由至 `multi_agent`（调用专家并保持 `ALLOWED_TOOLS` 硬隔离）；
  2. 自适应模式跨重启 HITL 审批恢复（`interrupt → Command(resume)`）与 `OpsTracer` 追踪验证；
  3. 记忆写入质量门禁：低置信度（`< memory_min_confidence`）或未通过 `verify_rca_report` 的确认报告禁止写入 SQLite；
  4. 写入冲突降权：同服务高相似但不同类别的新记忆写入后，旧冲突记忆自动降权；
  5. 负反馈 API (`POST /api/v1/memories/{case_id}/feedback`)：1 次负反馈降权（`demoted`），2 次负反馈撤销（`revoked`），撤销后 `search()` 不再召回且正向反馈无法复活；
  6. 召回期新鲜证据冲突检测（`check_memory_conflicts`）：构造一个错误的 `cascading` 污染记忆进入 2 跳单点场景，验证冲突警告被注入并抑制盲从；
  7. `eval_runner.py --mode mock --suite rich24 --compare-matrix --include-adaptive` 跑通 6 臂矩阵，验证 `adaptive_routing`（L1/L2 走 single、L3 走 multi_agent）与 `memory_governance` 字段完整，且不传 `--include-adaptive` 时严格保持 4 臂向后兼容。

### 强制验收命令（必须全部执行并贴出原始输出）

```powershell
# 1. 全量 pytest 回归（原有 162 项 + M15 新增专项测试全部通过，0 失败）
cd backend
.\.venv\Scripts\pytest.exe tests/ -v

# 2. 24 例离线 6 臂矩阵回归（含 Single / Multi / Adaptive × Cold / Warm）
cd ..
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --suite rich24 --compare-matrix --include-adaptive --output chaos/eval_matrix_mock24_adaptive.json
```

**完成后停止开发并汇报，不要自行调用真实付费 LLM API。**
