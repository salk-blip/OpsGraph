# Milestone 13 — 基于 24 例真实 Qwen 盲测的根因剖析与通用架构修复

> **背景**：在 24 例独立富场景（`rich24`）的真实 `qwen3.8-flash` 四臂盲测（`chaos/eval_matrix_live24.json`、`chaos/eval_matrix_live24.sqlite`、`chaos/badcases.md`）中，暴露出真实生产级 Agent 架构问题：
> - `Single-Cold` Top-1 仅 `62.50%`（平均 6.92 步），大量 `cache_mq` / `db` 场景跑满 12 步预算熔断输出 `unknown`；
> - `Multi-Cold` Top-1 仅 `37.50%`（L3 仅 `22.22%`），`data_infra_agent` 被高频派单 73 次，多次因猜错指标名返回空数据陷入空转，且 L3 场景在风暴聚合后频繁将 `cascading` 误判为单点 `network_config`。

---

## 1. 任务目标（两阶段要求）

### 阶段一：基于真实落盘数据做独立根因分析
请先读取并分析以下真实盲测产物（严禁仅凭猜测）：
- `chaos/eval_matrix_live24.json`
- `chaos/eval_matrix_live24.md`
- `chaos/badcases.md`
- `chaos/eval_matrix_live24.sqlite`（查询 `traces` 与 `spans` 表中失败/超时/误判样本的节点调用链）
- `backend/app/graph/nodes.py`、`backend/app/graph/multi_agent.py`、`backend/app/graph/prompts.py`、`backend/app/graph/edges.py`

在最终汇报中，先输出一份**结构化的 Badcase 根因分类统计**（例如：有多少例属于“工具空返回/报错导致空转耗尽预算”、有多少例属于“专家缺少上下文瞎猜参数”、有多少例属于“报告节点缺少拓扑/风暴上下文导致级联误判”、是否还有其他共性根因）。

### 阶段二：实施严格通用的架构修复（严禁针对评测集硬编码或泄题）

围绕真实代码问题进行通用修复（如你在阶段一分析中发现额外通用架构缺陷，可一并纳入）：

1. **补齐 Specialist 缺失的上下文（`backend/app/graph/multi_agent.py`）**：
   - 当前 `_specialist()` 调用 `specialist` Prompt 时，Prompt 明确要求 `Use exact service/container names from snapshot/topology`，但代码实际**漏传了 `snapshot` 和 `topology`**，导致专家盲猜容器名与指标名。
   - 修复：将 `snapshot=state["initial_snapshot"]`、`topology=topology.model_dump() if topology else {}`（以及可用的紧凑观测线索，如已知服务列表、已出现指标名列表）传入 `_specialist()`；同时保持最小权限隔离（`ALLOWED_TOOLS`）和单步代码级拦截不变。
2. **补齐 Critic 与 RCA Report 缺失的拓扑与风暴上下文（`backend/app/graph/nodes.py`）**：
   - 当前 `rca_report_node` 与 `critic_verifier_node` 仅传入 `context(s)`，**未传入 `topology` 与 `correlated_alerts`**。
   - 在多 Agent L3 场景中，告警风暴聚合将 `alert` 切换为上游源头服务后，报告节点因看不到跨服务关联告警和 `suspect_root -> propagator -> victim` 传播链，容易将级联故障误判为源头单点故障（如 `network_config`）。
   - 修复：在 `critic_verifier_node` 与 `rca_report_node` 的模型输入中补充紧凑的 `topology`（节点角色、传播路径、`suspect_roots`）与 `correlated_alerts` 摘要（受影响服务列表与关联告警数）。
3. **消除“空工具返回 / 报错死循环”导致的无谓耗尽预算（`backend/app/graph/nodes.py` & `backend/app/mcp_server/client.py`）**：
   - 当前 `critic_verifier_node` 遇到任意 `!tool_history[-1].success`（如 `query_prometheus` 返回空列表 `[]` 被标为 `No observations`）就直接跳过 Critic 强制 `replan`，导致模型反复猜测不存在的 PromQL 指标或 SQL 直到 `max_steps=12` 耗尽，触发 `partial_degraded`（`unknown`）。
   - 修复思路（必须保持现有预算熔断契约与所有旧测试通过）：
     - 提供清晰、安全、通用的工具空返回/参数错误反馈（例如 `query_prometheus` 查无数据时提示改用 `{service="<svc>"}` 选择器或查看 `snapshot` 中已有指标；`inspect_mysql_readonly` 失败时提示白名单允许的只读查询格式如 `SHOW PROCESSLIST`、`SHOW ENGINE INNODB STATUS`、`EXPLAIN SELECT ...`，严禁泄露任何具体场景答案）。
     - 当已经积累有效 `evidence_board` 且出现连续工具空返回/失败（例如连续 ≥ 2 次失败/空返回）时，不再无脑跳过 Critic，而是交给 Critic 基于已有证据评估是否已 `sufficient` 收敛，避免无意义空转至预算耗尽。
     - 优化 `triage_node` 快照收集或通用 PromQL 支持：确保 `snapshot` 清晰展示已采集指标名及受拓扑关联的服务名，减少专家盲猜。
4. **优化通用 Prompt 清晰度（`backend/app/graph/prompts.py`）**：
   - 保持简洁、通用、无任何场景词硬编码：
     - `delegate` / `specialist` / `plan`：避免重复猜测不存在的自定义指标名；优先使用 `{service="..."}` 选择器、目标容器日志与 OTel 链路；若工具返回空结果不要换着花样反复查同类空指标。
     - `critic`：有直接证据闭环即果断返回 `sufficient`，防止过度排查拖垮步数与 Token。
     - `report`：明确区分单组件根因与 `cascading`（当故障经由多跳调用链/队列/连接池跨多个服务传播，或触发跨服务关联告警风暴导致下游网关 504/雪崩时，归类为 `cascading`，并在摘要中写明上游触发源与传播链）。

---

## 2. 红线与兼容性约束（强制）

1. **严禁过拟合与泄题**：不得在 `backend/app/` 中出现任何 `chaos/scenarios/*.yaml` 的场景 ID、预期答案映射、特定场景关键词补丁。
2. **保留预算熔断安全护栏**：`step_count >= max_steps`、`token_used >= token_budget`、`time.time() >= deadline_ts` 时，仍必须按原契约输出 `partial_degraded`，确保 `test_graph_mock_e2e.py` 与 `test_v3_multi_agent.py` 全部零修改通过。
3. **保留最小权限硬隔离与防幻觉校验**：`ALLOWED_TOOLS` 代码级拦截、MD5 工具去重、`cited_evidence_ids` 校验、`interrupt()` 人工审批门禁与三重记忆写入门禁不得削弱。
4. **零破坏范围**：禁止修改 `frontend/`、`chaos/scenarios/*.yaml`、`chaos/fixtures/*.json` 及已保存的基线报告 `chaos/eval_matrix_live24.json`（保留它作为优化前的 Before 对照基线！）。
5. **禁止发起真实付费 LLM API 调用**：Codex 开发与测试阶段 100% 离线验证；真实 `qwen3.8-flash` After 复测将在审查通过后单独运行。

---

## 3. 测试与验收标准

1. 新增 `backend/tests/test_m13_agent_reliability.py`，至少验证：
   - `_specialist()` 调用 LLM 时确实传入了 `snapshot` 与 `topology`；
   - `critic_verifier_node` 与 `rca_report_node` 确实传入了 `topology` 与 `correlated_alerts` 摘要；
   - 当已有有效证据且工具连续返回空结果/失败时，图能够交由 Critic 正常收敛出结论，而非无脑死循环直至 `max_steps` 熔断；
   - 真正耗尽步数/Token/时间预算时，依然严格降级为 `partial_degraded`；
   - 工具空返回反馈信息具备通用指导性且无答案泄露。
2. 执行强制验收命令并贴出完整原始输出：
   ```powershell
   cd backend
   .\.venv\Scripts\pytest.exe tests/ -v

   cd ..
   backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --suite rich24 --compare-matrix --output chaos/eval_matrix_mock24.json
   ```
3. 汇报内容必须包含：
   - 对 `chaos/eval_matrix_live24.*` 的真实 Badcase 根因拆解表；
   - 每一处架构修复的文件与原理说明；
   - 全量 pytest 结果（原有 126 项 + M13 新增全部通过，0 失败）与 24 例离线四臂验证结果。
