# Milestone 14 — 精准诊断底座（双维度 RCA + 只读能力发现 + 语义去重 + 零成本证据一致性校验）

> **定位**：这是 OpsGraph 4 步封神路线（M14 → M17）的第一步，聚焦解决 24 例真实 Qwen 盲测暴露出的三大底座缺陷：
> 1. **五分类语义重叠**：来源维度（`db`/`cache_mq`/`code_jvm`/`network_config`）与传播维度（`cascading`）混为一谈，导致模型把普通的 2 跳直接依赖报错（如 `catalog → redis`、`order → mysql`）误判为 `cascading`；
> 2. **工具盲猜与近似重复调用**：Agent 不知道真实存在哪些容器、服务、Prometheus 指标与 MySQL 可用性，导致空转与略改参数的重复探测；
> 3. **防幻觉仅校验 ID 存在性**：只检查 `cited_evidence_ids ⊆ valid_ids`，未校验所指认的 `root_service`、双维度分类与传播断言是否真有证据支撑。

---

## 0. 红线与兼容性约束（强制）

1. **零回归**：原有 **134 项 pytest 必须 100% 通过**（`cd backend && .\.venv\Scripts\pytest.exe tests/ -v`）。
2. **严格向后兼容前端与旧测试**：
   - 禁止修改 `frontend/`、`chaos/scenarios/*.yaml`、`chaos/fixtures/*.json` 及历史真测基线 `chaos/eval_matrix_live24.json`、`chaos/eval_matrix_live24_after.json`。
   - `RCAReport` 新增字段必须全部带安全默认值（`None` / `default_factory=list`），旧 Mock 响应仅传既有字段时必须无痛校验通过；`root_cause_category` 继续保留且与双维度字段严格一致。
3. **严禁过拟合与泄题**：不得在 `backend/app/` 中硬编码任何场景 ID、预期类别映射或特定测试集关键词规则；所有能力发现、语义去重、证据校验必须对任意未知微服务环境通用。
4. **开发与测试阶段严禁发起真实付费 LLM HTTP 请求**（所有测试离线 Mock HTTP 通过）。

---

## 1. 双维度结构化 RCA（`backend/app/schemas/state.py`）

### 1.1 新增结构化模型与可选字段
在 `backend/app/schemas/state.py` 中新增：

```python
class EvidenceClaim(BaseModel):
    claim: str
    supporting_evidence: list[str] = Field(default_factory=list)
```

在 `RCAReport` 中新增**可选字段**（全部带默认值，不破坏旧契约）：

```python
    root_cause_domain: Literal[
        "db", "cache_mq", "code_jvm", "network_config", "unknown"
    ] | None = None
    impact_type: Literal["isolated", "cascading", "unknown"] | None = None
    root_service: str | None = None
    failure_mechanism: str | None = None
    evidence_claims: list[EvidenceClaim] = Field(default_factory=list)
```

### 1.2 双维度与 `root_cause_category` 的一致性同步
- 当模型同时提供 `root_cause_domain` 与 `impact_type` 且 `status == "confirmed"` 时：
  - 若 `impact_type == "cascading"`，则 `root_cause_category` 必须为 `"cascading"`；
  - 若 `impact_type == "isolated"` 且 `root_cause_domain in ("db", "cache_mq", "code_jvm", "network_config")`，则 `root_cause_category` 必须等于 `root_cause_domain`。
- 当旧测试或简化模型未填 `root_cause_domain` / `impact_type`（为 `None`）时，保持原有 `root_cause_category` 不变，确保旧测试 100% 兼容。
- `prompts.py` 的 `report` 提示词必须明确区分：
  - **`root_cause_domain`**：故障源头所属技术域（`db` / `cache_mq` / `code_jvm` / `network_config`）。
  - **`impact_type`**：
    - `isolated`：单组件故障或其直接调用报错（例如 `order → mysql` 拒连/慢查/行锁、`catalog → redis` 超时/断连、`order → payment` 反序列化失败、`gateway` 证书/DNS/路由配置异常）。**普通的 2 跳客户端调依赖报错属于 `isolated`，不是 `cascading`！**
    - `cascading`：故障引发**跨多层次生衰竭/雪崩传播**（例如上游故障导致中间服务线程池/连接池/重试队列/消息队列积压耗尽或熔断，进而拖垮第 3 层上游网关产生 504 或跨服务关联告警风暴）。
  - 要求填写 `root_service`、`failure_mechanism` 以及至少 1 条绑定到 `cited_evidence_ids` 的 `evidence_claims`。

---

## 2. 只读可观测能力发现（`backend/app/mcp_server/client.py` & `nodes.py`）

### 2.1 在 `MCPClient` 新增 `discover_capabilities(service: str, known_services: list[str] | None = None) -> dict`
严格只读，返回紧凑、有上限的字典（防上下文膨胀）：

```python
{
    "available_services": [...],      # 最多 32 个
    "available_containers": [...],    # 最多 32 个（可查日志的容器名）
    "metric_names": [...],            # 最多 32 个（跨已知服务的真实可用指标名）
    "metrics_by_service": {...},      # 每个服务下实际采集到的指标名列表（每个服务最多 12 个）
    "trace_services": [...],          # 最多 32 个（OTel 链路中实际出现的服务名）
    "mysql_available": bool,          # 当前环境是否配置/存在可诊断 MySQL 观测
    "git_available": bool,            # 是否存在可查 Git 提交记录
}
```

- **Mock 模式（`self.fixture` 存在）**：从当前夹具的 `logs` 键、`metrics` 的 `__name__` 与 `service`、`traces` 的 `processes`、`bool(self.fixture["mysql"])`、`bool(self.fixture["commits"])` 确定性提取。**严禁泄露场景 ID、标签或预期答案！**
- **Live 模式（`self.fixture is None`）**：
  - 尽力查询 Prometheus `/api/v1/label/__name__/values`（或 `series`）获取指标名，查询 Jaeger `/api/services` 获取链路服务名，检查 Docker 容器名及 MySQL/Git 配置是否就绪；任何单源不可达时安全降级为空列表/`False`，绝不抛异常中断 Triage。
- **`triage_node` 集成**：
  - 调用 `discover_capabilities`，将结果写入 `initial_snapshot["capabilities"]`（并同步刷新 `initial_snapshot["metric_names"]` 与 `initial_snapshot["known_services"]`），保证 `planner`、`supervisor` 与 `_specialist` 开局即可看到真实可用的容器、服务、各服务指标名及 MySQL/Git 可用状态，不再盲猜！
  - `tool_guidance()` 同步利用 `capabilities` 给出精确的通用提示（例如 `mysql_available=False` 时提示当前无 MySQL 观测源、立即切换其他工具；`query_prometheus` 提示 `metrics_by_service`）。

---

## 3. 语义级去重与无效探测抑制（`backend/app/graph/nodes.py`）

保留现有精确 MD5 去重（`call_hash`），并在 `executor_node` 中新增轻量 **语义指纹（`semantic_key`）去重**：

1. 规范化规则（纯通用）：
   - `query_prometheus`：忽略时间窗微调（`start`/`end`/`step`），对 `query` 去除多余空格并归一化 `{service="..."}` 与裸指标名；若同一归一化查询已执行过（无论成功或空返回），拦截为语义重复（`status="duplicate"`）。
   - `fetch_container_logs`：同一 `container` 仅 `limit` 不同且此前已成功或已返回空，拦截为语义重复。
   - `query_otel_traces`：同一 `service`（及相同 `errors_only`）仅 `limit`/`start`/`end` 略变且此前已执行过，拦截为语义重复。
   - `inspect_mysql_readonly`：SQL 去除多余空白并转小写归一化；且若某次因不可用/无观测失败后再次用同类已失败 SQL 探测，或当 `capabilities.mysql_available is False` 时反复调 MySQL，直接拦截并提示切换其他观测源。
   - `get_git_recent_diff`：此前已获取过 `limit >= 本次 limit` 的提交历史时，拦截为语义重复。
2. 语义重复拦截时：
   - 必须同样记录 `ToolCallRecord`（`success=False`, `error="Semantic duplicate call blocked..."`）与 `span("tool_call", name)`（`status="duplicate"`），并计入 `failure_streak`，避免死循环。
   - 注意不要破坏原有 MD5 去重单元测试（对精确相同的调用仍保留 `"Duplicate call blocked"` 文案）。

---

## 4. 零额外 LLM 成本的确定性证据一致性校验（新增 `backend/app/graph/verifier.py`）

不增加额外 LLM-as-a-Judge 调用（零额外 Token 与延迟），在 `rca_report_node` 中引入纯 Python 确定性校验器 `verify_rca_report(report: RCAReport, state: AIOpsState) -> list[str]`，返回发现的冲突列表（空列表表示通过）：

1. **ID 真实性校验**（继承原有硬约束）：
   - `cited_evidence_ids` 非空且全部属于 `{e.id for e in evidence_board}`。
   - 若 `evidence_claims` 非空，每条 claim 的 `supporting_evidence` 必须非空且全部属于 `cited_evidence_ids`。
2. **双维度自洽校验**（当 `status == "confirmed"`）：
   - 若同时填写了 `root_cause_domain` 与 `impact_type`：
     - `impact_type == "cascading"` 时 `root_cause_category` 必须为 `"cascading"`；
     - `impact_type == "isolated"` 且 `root_cause_domain != "unknown"` 时 `root_cause_category` 必须等于 `root_cause_domain`。
3. **根因服务可证性校验**（当 `status == "confirmed"` 且填写了 `root_service`）：
   - `root_service`（不区分大小写）必须真实出现在以下已观测集合之一：
     - `initial_snapshot["known_services"]` / `capabilities["available_services"]` / `capabilities["available_containers"]`
     - `topology.nodes` 中的服务名
     - `alert.service` 或 `correlated_alerts` 中的服务名
     - 所引用证据（`cited_evidence_ids` 对应 `EvidenceItem.summary` / `key_metrics`）原文中。
   - 防止模型凭空编造未出现过的服务名。
4. **级联断言证据门槛校验**（当 `status == "confirmed"` 且 `impact_type == "cascading"` 或 `root_cause_category == "cascading"`）：
   - 防止模型把简单的 2 跳直接依赖故障误标为 `cascading`！判定为级联必须至少满足以下**通用结构化证据之一**：
     - 拓扑或关联告警涉及 **≥ 3 个不同服务**（如 `gateway → order → redis/mysql/rabbitmq/payment`）且存在跨层异常/传播证据；**或**
     - `correlated_alerts` 数量 ≥ 2（多服务告警风暴）；**或**
     - 被引用的证据摘要中明确包含次生衰竭/雪崩传播机制（例如：下游网关 `504` / `breaker open` / `proxy timeout` / `retry` 队列打满 / `backlog` 引发回调或消费池耗尽 / `pool` 饱和跨层阻塞）。
   - 若仅有 2 个服务、无关联告警风暴且引用证据仅为单一组件直接错误（如连接拒绝、单跳慢查、单点反序列化异常），则判为不一致，返回明确的纠正提示交由 `rca_report_node` 原有的最多 3 次重试机制自动重生成！
5. **降级安全底线**：
   - 若 3 次重试后仍未通过校验（或预算耗尽），按既有安全规则降级为 `status="partial_degraded"`、`remediation=None`（绝不放行未验证通过的 `confirmed` 结论）。

---

## 5. 评测脚本增强（兼容既有报告结构）

在 `chaos/eval_runner.py` 中对 `matrix_comparison` 增加**双维度细分统计**（向后兼容所有旧字段，不删改旧键）：
- 在每个 arm 的统计中补充可选指标：
  - `unknown_rate`: 预测为 `unknown` 的比例（%）
  - `root_service_accuracy`: 针对 `rich24`（每个场景已知目标/根因服务）中模型填写了 `root_service` 时的根因服务定位匹配率（若未填写按未命中统计，并明确口径）
  - `domain_accuracy`: 当 `root_cause_domain` 非空时的根因技术域准确率
  - `false_confirmation_rate`: 做出 `confirmed` 结论但最终判定错误的比例（%）
- Markdown 报告中同步展示 `Unknown 率` 与 `误确认率`，方便后续 M14/M15/M16 清晰追踪。

---

## 6. 新增专项测试与强制验收命令

### 新增文件
- `backend/app/graph/verifier.py` — 零成本确定性证据一致性与双维度校验器
- `backend/tests/test_m14_core_reliability.py` — 专项单元测试，至少覆盖：
  1. 双维度 `RCAReport` 兼容性（旧字段缺省兼容 + 新字段完整解析 + 矛盾组合被校验拦截）；
  2. `discover_capabilities` 在 Mock 模式（涵盖 `rich24` 典型场景，含 `metrics_by_service`、`mysql_available`）与 Live 模式异常降级测试，且无标签泄露；
  3. 语义去重测试（Prometheus 换时间窗/等价选择器、Logs 换 limit、Traces 换 limit、MySQL 空白差异与不可用源均被拦截并计入 `duplicate` Span，同时保留精确 MD5 去重旧文案）；
  4. `verify_rca_report` 确定性校验测试：
     - 编造未观测 `root_service` 被拦截；
     - `evidence_claims` 引用非法 Evidence ID 被拦截；
     - 2 跳直接依赖故障（如 `catalog → redis` 连接拒绝、无风暴无次生衰竭）误标 `cascading` 被拦截并可在重试中纠正为 `isolated` + `cache_mq`；
     - 真实 3 跳级联故障（含拓扑传播或风暴或 504 次生耗尽）标为 `cascading` 正常通过；
     - 3 次校验均不通过时安全降级为 `partial_degraded` 且 `remediation=None`。

### 强制验收命令（必须全部执行并贴出原始输出）

```powershell
# 1. 全量 pytest 回归（原有 134 项 + M14 新增专项测试全部通过，0 失败）
cd backend
.\.venv\Scripts\pytest.exe tests/ -v

# 2. 24 例离线四臂矩阵回归（验证新双维度与扩展指标输出正常，不覆盖 live Before/After 文件）
cd ..
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --suite rich24 --compare-matrix --output chaos/eval_matrix_mock24.json
```

**完成后停止开发并汇报，不要自行调用真实付费 LLM API。**
