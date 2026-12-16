# Milestone 12 — 24 独立富故障场景库与四臂对照评测（单/多 Agent × 冷/热记忆）

> **目标**：将 OpsGraph 的独立富观测故障场景从 3 个扩展到 **24 个**（覆盖数据库连接池耗尽、慢查询锁表、下游超时、缓存异常、消息积压、配置/网络错误、代码/JVM 缺陷与跨层级联风暴），并升级 `chaos/eval_runner.py`，使其同时支持在 **离线 Mock** 与 **真实大模型回放（`llm-replay`）** 下统一对比：
> 1. `Single-LLM` vs `Naive ReAct` vs `OpsGraph` 三组消融
> 2. **单 Agent（V2）vs 多 Agent（V3）× 无记忆（Cold）vs 有记忆（Warm）** 的根因定位准确率、平均步数、耗时、Token 与估算成本。

---

## 0. 红线与向后兼容约束（强制）

1. **零回归**：原有 **121 项 pytest 必须全部保持通过**（`cd backend && pytest tests/ -v`），禁止破坏 `test_milestone5.py`、`test_v2_eval_runner.py`、`test_v3_eval_runner.py` 中的既有断言。
2. **禁止修改 `frontend/`**：前端保持原样；`EvalBenchmarkReport` 新增字段必须为可选且默认 `None`（`response_model_exclude_none=True`），保证 `GET /api/v1/evals/latest` 与 `frontend/src/types/sse.ts` 严格兼容。
3. **保留 36 个场景目录契约**：`chaos/scenarios/*.yaml` 继续维持 36 个场景（L1: 8, L2: 14, L3: 14）及现有 `Scenario` Schema（`extra="forbid"`），不得修改已有 YAML 的字段结构导致 `test_catalog` 失败。
4. **严格防数据泄露（盲测纪律）**：任何场景的日志、调用链、指标、MySQL 输出、Git Diff 与提示词中，**严禁出现** `scenario.id`、`expected_root_cause_category`、`expected_keywords`、`injection_spec` 或直接泄露分类标签的元字段。
5. **诚实计量，严禁伪造数据**：
   - 开发与测试阶段 **禁止发起真实付费 LLM HTTP 请求**，所有单元测试必须离线通过（Mock HTTP）。
   - `llm-replay` 模式下必须 100% 使用供应商返回的真实 `prompt_tokens` / `completion_tokens`；缺失用量必须立即 `ReplayStop` 终止。
   - 若 `.env` 未配置正向模型单价（`FAST_MODEL_COST_PER_1K` / `REASONING_MODEL_COST_PER_1K`），成本字段必须严格输出 `null`，不得估算或伪造为 0。

---

## 1. 扩展独立富故障场景库（3 → 24 例）

### 1.1 现状问题
目前 `chaos/fixtures/` 仅包含 3 个富夹具（`l1_order_npe.json`、`l2_mysql_slow_lock.json`、`l3_mq_cascade_noise.json`），其余 33 个场景运行评测时由 `chaos/replay.py` 的 `prepare()` 临时拼装（清空了 `commits` 与 `mysql`，仅保留 2 跳简单 span 和 1 行带 `signal` 的日志），无法真实检验多工具调用、MySQL 只读诊断、Git Diff 定位、多跳拓扑归因与热记忆泛化能力。

### 1.2 24 个独立富场景清单（`rich24` 套件）
保留原有 3 个富夹具不变，新建可复现的确定性生成器 `chaos/fixture_builder.py` 并生成其余 **21 个独立富夹具 JSON**，存入 `chaos/fixtures/<scenario_id>.json`（共 24 个独立文件）。

| 分级 | 数量 | 场景 ID（均对应现有 `chaos/scenarios/*.yaml`） | 覆盖的故障类型 |
|---|---:|---|---|
| **L1 显性报错** | 6 | `l1_order_npe` *(已有)*, `l1_json_decode`, `l1_db_refused`, `l1_cache_down`, `l1_mq_offline`, `l1_tls_cert` | 代码空指针/反序列化、DB 拒连、Redis 不可达、MQ 通道关闭、TLS 证书配置错误 |
| **L2 静默退化** | 9 | `l2_mysql_slow_lock` *(已有)*, `l2_pool_wait`, `l2_slow_read`, `l2_cache_expire`, `l2_redis_hot`, `l2_mq_lag`, `l2_dns_delay`, `l2_route_delay`, `l2_gc_pause` | **数据库连接池耗尽 (HikariPool)**、行锁/慢查、**缓存雪崩/热点 Key**、**消息消费积压**、**DNS/路由配置错误**、JVM GC 停顿 |
| **L3 跨层级联** | 9 | `l3_mq_cascade_noise` *(已有)*, `l3_cache_db`, `l3_gateway_pool`, `l3_pay_retry`, `l3_db_mq`, `l3_dns_mq`, `l3_order_pause`, `l3_cache_mq`, `l3_tls_retry` | **缓存击穿拖垮 DB 连接池**、**下游超时与重试风暴**、**网关 504 级联**、**锁等待/DNS 异常引发 MQ 积压**、**TLS 重试挤占线程池** |

> 覆盖校验：24 例涵盖全部 5 大根因分类：`code_jvm` (3)、`db` (4)、`cache_mq` (5)、`network_config` (3)、`cascading` (9)，完整覆盖 **数据库连接池耗尽、下游超时、缓存异常、消息积压、配置错误** 五类重点故障。

### 1.3 每个独立富夹具的最低数据质量标准
每个 `chaos/fixtures/<scenario_id>.json` 必须严格沿用既有 Schema：
`synthetic`, `service`, `end`, `logs`, `health`, `metrics`, `traces`, `commits`, `mysql`, `post_fix_metrics`, `unrecovered_metrics`。

1. **多服务真实噪音日志（`logs`）**：
   - 主入口服务日志 **≥ 600 行**（含大量正常背景 `INFO` 请求与故障窗口内的异常 `WARN`/`ERROR` 爆发，包含逼真时间戳、随机确定性种子生成的 `traceId`、UUID、IPv4、耗时、错误栈/状态码）。
   - L2/L3 场景必须同时包含**上游受影响组件或下游根因组件日志**（如 `mysql`、`redis`、`rabbitmq`、`payment`、`inventory`、`catalog`、`order`），让工具查不同容器日志时能看到前后呼应的因果链，而非单行关键词贴片。
2. **多跳 OTel 调用链（`traces`）**：
   - **≥ 20 条** Jaeger 格式 Trace；时间戳落在 `[end - 180, end]` 窗口内。
   - L1/L2 至少 2 跳（如 `order -> mysql/redis/inventory`）；L3 至少 **3 跳**（如 `gateway -> order -> rabbitmq/mysql/redis/payment`），并正确设置 `references: [{"refType": "CHILD_OF", ...}]`、服务名、耗时 `duration`（微秒）与 `error` 标签，确保 `fetch_topology()` 能确定性识别出正确的上游 `suspect_root`、`propagator` 与 `victim`。
3. **多维度 Prometheus 指标（`metrics`）**：
   - 至少包含 **3 条**时间序列：入口通用指标（`http_p99_ms`、`http_errors_total` 或 `http_504_total`）+ 故障专属指标（如 `hikaricp_connections_pending`、`mysql_row_lock_waits`、`redis_command_duration_ms`、`redis_cache_hit_ratio`、`rabbitmq_messages_ready`、`jvm_gc_pause_ms`、`dns_lookup_duration_ms`、`retry_queue_depth`、`tls_handshake_duration_ms`）。
4. **MySQL 与 Git 上下文（`mysql` & `commits`）**：
   - 所有涉及数据库的场景（`l1_db_refused`、`l2_pool_wait`、`l2_slow_read`、`l3_cache_db`、`l3_gateway_pool`、`l3_db_mq` 等）必须提供符合白名单语法的真实 `mysql` 字典记录（含 `show processlist`、`show full processlist`、`show engine innodb status`、`select * from performance_schema.data_lock_waits`、对应的 `explain select ...`）。
   - 代码与配置类场景（`l1_json_decode`、`l1_tls_cert`、`l2_dns_delay`、`l2_route_delay`、`l2_gc_pause` 等）提供对应近期 `commits` 变更补丁；其他场景提供 2~3 条**无关的正常业务提交作为干扰项**，防止 Agent 盲目归因代码变更。
5. **恢复复检指标（`post_fix_metrics` & `unrecovered_metrics`）**：
   - 每个夹具均提供合法的 `post_fix_metrics`（如 `{"http_p99_ms": 110, "error_rate": 0.002}`）和 `unrecovered_metrics`，保证 V2 审批后复检与情景记忆写入闭环在 24 个场景上均可真实跑通。

### 1.4 夹具加载优先级（兼容既有 36 场景）
- `chaos/eval_runner.py` 与 `chaos/replay.py` 加载场景时：
  - 若 `chaos/fixtures/<case.id>.json` 存在，直接将 `settings.mock_scenario` 设为 `case.id`，原样加载该独立富夹具，**跳过** `prepare()` 的薄模板覆写。
  - 若不存在（其余 12 个场景），保持原有 `BASE[item.level]` + `prepare()` 降级逻辑不变。
- `eval_runner.py` 排序顺序保持：`BASE`（原有 3 例）置顶 → 其余 21 个独立富夹具紧随其后 → 其余 12 个薄模板场景置尾。
  - 因此 `--limit 3` 行为与所有旧测试 **100% 一致**；
  - `--suite rich24`（新增参数，可选 `all` / `rich24`，默认 `all`）或 `--limit 24` 均可精确选中全部 24 个独立富场景。

---

## 2. 升级 `chaos/eval_runner.py`：单/多 Agent × 冷/热记忆四臂对照

### 2.1 新增 CLI 参数（向后兼容旧参数）
在保留原有 `--mode`、`--limit`、`--compare-memory`、`--compare-v3`、`--graph-mode`、`--max-total-tokens`、`--max-cost-usd`、`--output` 全部行为不变的前提下，新增：

- `--suite {all,rich24}`（默认 `all`）：选择全部 36 场景或 24 个独立富场景。
- `--compare-matrix`：开启 **四臂对照评测**（在 `--mode mock` 与 `--mode llm-replay` 下**均可用**），同时对比：
  1. `single_cold`：单 Agent（`graph_mode="single"`），无历史记忆
  2. `single_warm`：单 Agent（`graph_mode="single"`），有历史记忆
  3. `multi_cold`：多 Agent（`graph_mode="multi_agent"` + OTel 拓扑 + L3 风暴聚合），无历史记忆
  4. `multi_warm`：多 Agent（`graph_mode="multi_agent"`），有历史记忆
- `--skip-baselines`（布尔开关，默认 `False`）：在 `--compare-matrix` 下允许跳过 `Single-LLM` / `Naive ReAct` 基线以节省真实模型 Token（不加该开关时正常输出完整 3 组消融 + 四臂矩阵；若开启则 `groups` 仍保持兼容结构或明确标注）。
  > 注意：为确保 `EvalBenchmarkReport` 严格通过 `backend/app/api/evals.py` 校验（`groups` 固定 3 项），默认不跳过基线；若加 `--skip-baselines`，请仅在单独矩阵输出文件中使用，或依然保留 3 项合法基线指标。推荐最简洁做法：**默认总是产出符合 `EvalBenchmarkReport` 校验的完整报告**。
- `--resume`（布尔开关，默认 `False`）：断点续跑。每完成 1 个场景，将结果原子追加到 `<output>.progress.jsonl`；中断后带上 `--resume` 重新执行，自动跳过已完成场景并汇总最终 JSON/MD 报告，避免长跑真实模型时因网络抖动白费 Token。

### 2.2 真实大模型下 Warm Memory 的合法构造方式（防作弊、保隔离）
- 在评测沙箱中（仅限 `eval_runner.py` 使用独立临时目录 `local / "memory_single.db"` 与 `local / "memory_multi.db"`，**绝不污染项目默认 `opsgraph_memory.sqlite`**）：
  - **单 Agent 记忆库与多 Agent 记忆库相互隔离**，各自只用自己的 Cold Start 诊断结果做评测期模拟审批（`Command(resume={"approved": True, "comment": "benchmark offline simulation"})`），经真实 `post_fix_verify_node` 复检通过后，通过代码原生三重门禁写入情景记忆。
  - 若 Cold Start 未能 `confirmed`（或复检未通过），则该场景**不得写入记忆**，Warm Arm 在空记忆状态下如实运行并计为未命中记忆（`recalled == 0`），绝不人工强行塞入标准答案！
  - Warm Arm 运行时，依然必须执行真实的只读工具验证与模型推理（由现有 V2 图逻辑保证），真实计量步数、耗时、供应商 Token 与成本。
- 对应调整 `eval_runner.py` 中 `run_graph(..., seed=True)` 的断言：允许在评测工具 `eval_runner.py` 中以 `target_mode="mock"`（离线夹具）配合 `BlindRouter` 执行 benchmark 模拟审批以测试热记忆，但生产 FastAPI 接口 `/api/v1/incidents/*` 与 `backend/app/` 仍严格保留人工 `interrupt()` 审批门禁，绝不自动放行。

### 2.3 统计口径与输出结构
1. **`backend/app/api/evals.py`**：
   - 在 `EvalBenchmarkReport` 中新增可选字段：`matrix_comparison: dict | None = None`。
   - 保持 `response_model_exclude_none=True`，不运行 `--compare-matrix` 时输出 JSON 与旧版完全一致。
2. **`matrix_comparison` 结构**（必须包含以下字段）：
   - `arms`：`single_cold`、`single_warm`、`multi_cold`、`multi_warm` 四个键，每个键包含：
     - `name`: 人类可读名称
     - `top1_accuracy`: 整体根因分类 Top-1 准确率（0~100）
     - `by_level`: `{"L1": ..., "L2": ..., "L3": ...}` 各难度准确率
     - `by_category`: `{"db": ..., "cache_mq": ..., "network_config": ..., "code_jvm": ..., "cascading": ...}` 各故障类准确率
     - `avg_steps`: 平均图内工具执行步数
     - `avg_elapsed_sec`: 平均定位耗时（秒）
     - `avg_prompt_tokens`: 平均输入 Token（`llm-replay` 为真实供应商用量，`mock` 为估算值）
     - `avg_completion_tokens`: 平均输出 Token（`mock` 为 0）
     - `avg_total_tokens`: 平均总 Token
     - `total_cost_usd`: 总估算费用（未配置正向单价或 `mock` 模式时为 `null`）
     - `avg_cost_usd`: 单例平均估算费用（未配置正向单价或 `mock` 模式时为 `null`）
     - `memory_recall_rate`: 记忆召回命中率（0~100，cold arms 为 `0.0`）
   - `deltas`：
     - `single_warm_vs_cold`: 步数/耗时/Token/成本降幅百分比
     - `multi_warm_vs_cold`: 步数/耗时/Token/成本降幅百分比
     - `multi_vs_single_cold`: 多 Agent 相对单 Agent 的准确率差值（百分点）与 Token/耗时开销增幅
   - `specialist_dispatch`: `multi_cold` 与 `multi_warm` 的专家派单分布
   - `storm`: L3 告警风暴聚合统计
   - `cases`: 每个场景在 4 个 arm 下的逐例明细（含 `prediction`、`expected`、`correct`、`steps`、`elapsed_sec`、`prompt_tokens`、`completion_tokens`、`total_tokens`、`cost_usd`、`recalled`、`trace_id`）。
3. **Markdown 报告（`<output>.md`）**：
   - 自动渲染：
     1. 三组基线消融表（Single-LLM / Naive ReAct / OpsGraph）
     2. **四臂对照总表**（Single-Cold / Single-Warm / Multi-Cold / Multi-Warm 的准确率、L3 准确率、平均步数、平均耗时、平均总 Token、平均成本、记忆命中率）
     3. **按故障类型分组准确率表**（`db` / `cache_mq` / `network_config` / `code_jvm` / `cascading`）
     4. 专家派单分布与 L3 风暴降噪统计
     5. 数据边界声明（明确区分离线规则模型 vs 真实 LLM 供应商用量）。

---

## 3. 代码与测试交付清单

### 新增文件
1. `chaos/fixture_builder.py` — 确定性（固定随机种子）富夹具生成器，生成 21 个新富夹具，并支持一键校验无标签泄露与结构完整性。
2. `chaos/fixtures/*.json` — 新增 21 个独立富夹具（连同原有 3 个，共 **24 个** JSON 文件）。
3. `backend/tests/test_m12_rich_eval_matrix.py` — Milestone 12 专项验收测试，覆盖：
   - 24 个富夹具文件均存在、通过 Schema 校验、主服务日志 ≥ 600 行、Trace ≥ 20 条、指标 ≥ 3 条、无 `scenario_id`/`expected_root_cause_category` 泄露、L3 拓扑归因非空且有上游嫌疑节点。
   - `eval_runner.py --mode mock --suite rich24 --compare-matrix` 全量 24 例跑通，验证 4 臂指标完整、记忆命中率 > 0、Warm 步数与 Token 显著低于 Cold、`EvalBenchmarkReport` 校验通过且 `GET /api/v1/evals/latest` 返回 200。
   - `eval_runner.py --mode llm-replay --limit 3 --compare-matrix`（使用 Mocked HTTP，严禁真实联网）验证 4 臂均走真实 HTTP Metering、Warm Arm 在 Cold 确认后真正走 `interrupt -> resume -> post_fix_verify -> memory write` 并在复测中命中记忆、费用按单价准确汇总、无泄露。
   - `--resume` 断点续跑测试：模拟第 1 例完成后中断，再以 `--resume` 继续执行第 2~3 例，不重复发起第 1 例的 HTTP 请求，最终汇总结果与一次性跑完一致。
   - 成本单价缺失时 `total_cost_usd` / `avg_cost_usd` 严格为 `None`；预算不足时在发起超额 HTTP 前 `ReplayStop` 拦截。

### 修改文件
- `chaos/replay.py`（若存在独立富夹具则跳过薄模板覆写，并补充对应指标/故障信号识别规则以支撑离线规则基线对比）
- `chaos/eval_runner.py`（支持 `--suite rich24`、`--compare-matrix`、`--resume`、四臂矩阵统计与 Markdown 表格渲染）
- `backend/app/api/evals.py`（`EvalBenchmarkReport` 新增可选 `matrix_comparison: dict | None = None`）
- `README.md`（补充 24 场景覆盖矩阵与四臂评测运行命令说明；不要覆盖或捏造尚未运行的真实 Qwen 24 例数据）

---

## 4. 强制验收命令（必须全部执行并贴出原始输出）

```powershell
# 1. 全量单元测试回归（原有 121 项 + M12 新增测试全部通过，0 失败）
cd backend
.\.venv\Scripts\pytest.exe tests/ -v

# 2. 运行 24 独立富场景离线四臂矩阵评测（输出到独立文件，不覆盖现有 eval_report.json）
cd ..
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --suite rich24 --compare-matrix --output chaos/eval_matrix_mock24.json
```

**完成标准**：
- 上述两条命令退出码均为 `0`。
- 贴出完整 pytest 通过数、24 场景离线四臂对照 Markdown 表格、新增/修改文件清单以及验证边界说明。
- **停止开发，不要自行调用真实付费大模型 API**（真实 `qwen3.8-flash` 24 例盲测将在代码验收通过后由用户确认单独触发）。
