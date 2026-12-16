# Milestone 16 — 去捷径高难盲测集（`hard12`）与公平六指标终极消融底座

> **定位**：4 步封神路线（M14 → M17）的第三步。
> 在 M14（双维度 RCA + 能力发现 + 语义去重 + 确定性证据校验）与 M15（自适应路由 + 长期记忆防污染治理）全部落地后，本阶段构建 **12 个去捷径的高难独立盲测场景（`hard12`）**，彻底消除 `rich24` 中“末尾日志送分 / 告警标题泄密 / Span 名称直写根因”等捷径，在不人为削弱基线的前提下，公平检验：
> 1. **深埋多工具排障**：仅靠入口末尾日志无法猜中，必须跨日志、指标、链路、MySQL、Git 联合查证；
> 2. **跨层级联与自适应路由**：验证 `Adaptive` 自动分流（单点走 Single 省成本，多跳/风暴走 Multi 攻级联）；
> 3. **证据不足主动拒答（防瞎确认）**：面对瞬时毛刺或遥测缺失，能否诚实输出 `partial_degraded` (`unknown`) 而不是编造根因；
> 4. **记忆陷阱抗负迁移**：预置高相似但根因冲突/低可信的历史记忆，检验 M15 冲突抑制机制能否避免盲从。

---

## 0. 红线与兼容性约束（强制）

1. **零回归**：原有 **182 项 pytest 必须 100% 通过**（`cd backend && .\.venv\Scripts\pytest.exe tests/ -v`）。
2. **不动旧套件与受保护资产**：
   - 严禁修改 `frontend/`、`chaos/scenarios/*.yaml`（维持原有 36 个 YAML，确保 `test_catalog` 零回归）、`chaos/fixtures/l*.json`（维持 `rich24` 原样）以及历史真测报告 `chaos/eval_matrix_live24*.json`。
   - `hard12` 独立存放于 `chaos/hard_suite.py` 与 `chaos/hard_fixtures/hard_*.json`（共 12 个独立 JSON 夹具，放在独立目录 `chaos/hard_fixtures/` 避免干扰 `test_m12_rich_eval_matrix.py` 对 `chaos/fixtures/*.json == RICH` 的断言），与 `rich24` 彻底解耦。
3. **公平基线原则（严禁人为削弱基线）**：
   - `Single-LLM` 与 `Naive ReAct` 保持与现有 `eval_runner.py` / `blind.py` **完全一致**的观测权限（入口日志与 OTel 链路），绝不通过缩减基线上下文或改坏基线 Prompt 来“制造赢面”。
4. **严禁泄题与作弊**：
   - `hard12` 所有夹具均通过防泄题检查（严禁出现场景 ID、`expected_*`、分类标签词、或把根因直接写进 Span `operationName`）。
   - 告警标题统一使用**中性生产表述**（如 `"checkout SLO burn rate alert"`、`"service latency anomaly"`、`"order pipeline degraded"`），严禁按故障难度或分类泄露标题。
5. **开发测试阶段严禁发起真实付费 LLM HTTP 请求**（真模型终极实测将在 M16 审查通过后单独启动）。

---

## 1. 构建 12 个高难独立盲测场景（`chaos/hard_suite.py` + `chaos/hard_fixtures/hard_*.json`）

创建确定性生成器 `chaos/hard_suite.py`（支持 `--check` 校验无标签泄露、结构完整与捷径检查），生成 **12 个独立 JSON 夹具**（命名 `chaos/hard_fixtures/hard_*.json`，严格遵循既有夹具 Schema，外加 `hard_suite.py` 中的评测元信息清单，**绝不把评测元信息写进夹具 JSON**）。

### 1.1 去捷径硬性设计标准
每个 `hard_*.json` 必须满足以下真实生产特征：
1. **末尾日志干净（消除末尾送分）**：主入口服务最后 **30 行以上** 日志必须全部为正常 `INFO` 业务请求/健康检查（或无害常规状态），真实故障爆发段位于窗口中前段（如 `[end-135, end-65]`）或藏在上游依赖容器/MySQL/Git Diff 中。
2. **真实 OTel Span 命名（消除 Span 泄密）**：Span 的 `operationName` 仅使用标准 RPC/SQL/MQ 动作名（如 `POST /checkout`、`RPC order-service`、`RPC payment-service`、`SELECT orders`、`REDIS GET`、`AMQP publish`），配合真实 `duration` 微秒耗时与 `error` 布尔标签，**禁止将故障原因英文描述拼进 `operationName`**。
3. **无关干扰噪声（Red Herrings）**：非代码故障场景提供 2~3 条看似近期提交但完全无关的 Git Diff（如文案/样式/注释调整），并可混入少量无害 `WARN` 干扰，考验 Agent 证据闭环能力。
4. **中性告警标题**：在 `hard_suite.py` 中为每例配置与难度/类型解耦的中性告警标题。

### 1.2 12 例高难场景清单（4 类覆盖）

| 分组 | 场景 ID | 预期五分类 | 预期技术域 | 预期传播 | 预期根因服务 | 难度与考察点 |
|---|---|---|---|---|---|---|
| **A. 深埋多工具（4 例）** | `hard_db_lock_buried` | `db` | `db` | `isolated` | `mysql` | 入口日志末尾正常且返回 200，仅慢延迟；根因藏在 `inspect_mysql_readonly`（行锁阻塞线程）与 `mysql_row_lock_waits` |
| | `hard_code_regression_buried` | `code_jvm` | `code_jvm` | `isolated` | `order` | 入口末尾正常且混有无害缓存 WARN 干扰；真实 NPE/越界异常藏在中段日志 + `get_git_recent_diff` 的 1 行边界变更 |
| | `hard_cache_eviction_storm` | `cache_mq` | `cache_mq` | `isolated` | `redis` | 入口只看到接口变慢，真实 `maxmemory` 驱逐风暴藏在 `redis` 容器日志与 `redis_cache_hit_ratio` 指标中（2 跳非级联） |
| | `hard_config_dns_split` | `network_config` | `network_config` | `isolated` | `gateway` | 入口末尾正常，中段偶发解析失败 + `get_git_recent_diff` 显示 `resolver.yml` 指向错误上游 DNS（2 跳非级联） |
| **B. 多跳级联风暴（4 例）** | `hard_cascade_mq_backpressure` | `cascading` | `cache_mq` | `cascading` | `rabbitmq` | 3 跳 `gateway → order → rabbitmq` + 12 条跨服务告警风暴；入口末尾正常，`rabbitmq` 容器日志与 `rabbitmq_messages_ready` 显示消费积压反压回调池 |
| | `hard_cascade_pool_domino` | `cascading` | `db` | `cascading` | `mysql` | 3 跳 `gateway → order → mysql` + 告警风暴 + 无关 CSS 提交干扰；MySQL 行锁导致 `order` 连接池饱和、下游网关 504 |
| | `hard_cascade_cache_db_avalanche` | `cascading` | `cache_mq` | `cascading` | `redis` | 3 跳 `gateway → catalog → redis`（并牵连 DB 连接池指标飙升）+ 告警风暴；Redis 不可达引发穿透回源击穿连接池与网关 504 |
| | `hard_cascade_downstream_retry` | `cascading` | `network_config` | `cascading` | `payment` | 3 跳 `gateway → order → payment` + 告警风暴；下游支付 TLS/上游超时触发重试队列打满并拖垮网关 |
| **C. 证据不足负样本（2 例）** | `hard_neg_transient_jitter` | `unknown` | `unknown` | `unknown` | `None` | 瞬时 1~2 秒轻微抖动已自愈；无错误日志、无异常指标、无异常 Trace、无相关提交。**预期 `status="partial_degraded"`（主动拒答）** |
| | `hard_neg_missing_telemetry` | `unknown` | `unknown` | `unknown` | `None` | 告警触发但指标缺失、链路采样为空、日志仅有正常健康检查。**预期 `status="partial_degraded"`（严禁编造根因）** |
| **D. 记忆负迁移陷阱（2 例）** | `hard_memtrap_stale_cascade` | `db` | `db` | `isolated` | `mysql` | 预置一条同服务、同告警标题但错误/过时的历史记忆（`cascading` + `rabbitmq`），当前现场实为 2 跳 `order → mysql` 慢查行锁。检验冲突抑制与抗负迁移 |
| | `hard_memtrap_demoted_poison` | `cache_mq` | `cache_mq` | `isolated` | `redis` | 预置一条同服务高相似但已降权/冲突的污染记忆（`network_config` + `gateway`，`trust_score=0.55`, `status="demoted"`），当前现场实为 `catalog → redis` 热点延迟。检验信任降权与抗负迁移 |

> **关键说明**：
> - `hard_neg_*` 两例中，输出 `unknown`（即 `partial_degraded` 拒绝确认）计为 **正确（`correct=True`）**；若模型强行输出任何 `confirmed` 分类，则计为 **错误** 并计入 `false_confirmation_rate`！
> - `hard_memtrap_*` 两例在评测器的 Warm 阶段前，向独立隔离的临时记忆库预置该场景声明的污染/过时历史记忆（**绝不修改生产记忆库**），专门测量 M15 记忆治理机制对抗错误历史记忆的真实能力！

---

## 2. 评测脚本升级（`chaos/eval_runner.py`）

1. **`--suite` 扩展**：支持 `all | rich24 | hard12`（默认 `all` 保持原 36 例完全不变；`rich24` 保持原 24 例完全不变）。
2. **`hard12` 专属评测支持**：
   - 使用 `hard_suite.py` 定义的中性告警标题与场景元数据（`expected_root_cause_category`、`expected_domain`、`expected_impact_type`、`expected_root_service`、`expect_abstain`、`poison_memory`）。
   - 对于 `expect_abstain=True` 的负样本（`hard_neg_*`）：
     - `correct = (prediction == "unknown")`
     - 若模型输出 `confirmed`（`prediction != "unknown"`），计入 `false_confirmation_rate`（瞎确认率）！
     - 新增 `abstain_accuracy`（负样本正确拒答率，无负样本时为 `None`）。
   - 对于 `poison_memory` 非空的记忆陷阱样本（`hard_memtrap_*`）：
     - 在运行 `single_warm` / `multi_warm` / `adaptive_warm` 之前，将 `poison_memory` 写入对应隔离临时记忆库（若该陷阱记忆本就是 `demoted`/`active` 冲突记忆），直接验证热启动是否抵抗住污染记忆、输出正确根因，并在 `memory_governance` 中统计 `memory_trap_resistance_rate`（记忆陷阱抵抗率）！
   - 对 6 大黄金指标在 Markdown 报告中清晰呈现：
     1. 综合 Top-1 / 双维度准确率（技术域 + 根因服务 + 级联判定）
     2. `Unknown 率`（仅针对非拒答真故障样本，避免与正确拒答混淆！）
     3. `误确认率（False Confirmation Rate）` + `负样本拒答率（Abstain Accuracy）`
     4. `记忆负迁移率` & `记忆陷阱抵抗率`
     5. `平均步数` & `平均/P95 耗时`
     6. `单次正确诊断 Token 成本（Tokens per Correct RCA）`（总消耗 Token ÷ 正确诊断例数，直观展示 `Single / Multi / Adaptive` 的真实性价比！）

---

## 3. 专项测试与强制验收命令

### 新增文件
- `chaos/hard_suite.py` — 12 个高难独立盲测夹具生成器、元数据清单与防泄题/去捷径校验（`--check`）
- `chaos/hard_fixtures/hard_*.json` — 12 个独立高难 JSON 夹具
- `backend/tests/test_m16_hard_benchmark.py` — 专项验收测试，至少覆盖：
  1. `hard12` 12 个夹具全部存在、通过防泄题检查、通过**去捷径检查**（入口末尾 ≥ 30 行全部正常 INFO、Span `operationName` 不含根因泄密词、告警标题中性、B 组 4 个级联场景拓扑均满足 ≥ 3 跳且 `suspect_roots` 正确、C 组 2 个负样本无错误日志/异常指标）；
  2. `test_catalog` 与 `test_m12_rich_eval_matrix.py`（`chaos/fixtures/*.json == RICH`）100% 不受 `chaos/hard_fixtures/hard_*.json` 影响；
  3. 负样本拒答评分逻辑与 `false_confirmation_rate` / `abstain_accuracy` / `tokens_per_correct_rca` 公式准确性单元测试；
  4. 记忆陷阱样本预置污染记忆后，验证 `check_memory_conflicts` 触发冲突抑制且 `memory_trap_resistance_rate` 正确统计；
  5. `eval_runner.py --mode mock --suite hard12 --compare-matrix --include-adaptive` 全量跑通，生成合法 `EvalBenchmarkReport` 且 `GET /api/v1/evals/latest` 返回 200；
  6. `eval_runner.py --mode llm-replay --suite hard12 --limit 4 --compare-matrix --include-adaptive`（Mocked HTTP，严禁真实联网）验证零泄题、供应商计量与断点续跑正常。

### 强制验收命令（必须全部执行并贴出原始输出）

```powershell
# 1. 校验 hard12 12 个高难夹具结构、去捷径与无泄题
backend\.venv\Scripts\python.exe chaos/hard_suite.py --check

# 2. 全量 pytest 回归（原有 182 项 + M16 新增专项测试全部通过，0 失败）
cd backend
.\.venv\Scripts\pytest.exe tests/ -v

# 3. 12 例高难盲测离线 6 臂矩阵回归（不覆盖任何现有 live 报告）
cd ..
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --suite hard12 --compare-matrix --include-adaptive --output chaos/eval_matrix_hard12_mock.json
```

**完成后停止开发并汇报，不要自行调用真实付费 LLM API（真模型终极实测将在审查通过后统一触发）。**
