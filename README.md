# OpsGraph · 微服务故障诊断与证据复核（M1–M17）

OpsGraph 从微服务告警和分布式链路中提取可核验的根因证据。支持按拓扑归并告警、由 Supervisor 分派领域专家，以及在人工审批前展示只读补丁建议。默认 `GRAPH_MODE=single`，可按请求选择 `multi_agent` 或 `adaptive`。审批仅记录决策，真实系统中的变更由运维人员另行完成。

## 架构与数据流

```mermaid
flowchart TD
    Batch[告警风暴] --> Storm[SQLite 滑动窗口聚合]
    OTel[OTel / Jaeger 跨服务 Span] --> Known[服务连通分量与上游归因]
    Known --> Storm
    Storm --> Group[主告警与兄弟告警]
    Group -->|调用方提交每组一次 analyze| API[FastAPI / SSE]
    Alert[单告警] --> API
    API --> T[只读能力发现与三分钟快照]
    T --> Topo[拓扑分析与嫌疑根因 Top 3]
    Known --> Topo
    Topo --> Q[召回相似事件]
    Memory[(SQLite Episodic Memory)] --> Q
    Q --> Mode{graph_mode}
    Mode -->|adaptive| Route{拓扑传播与跨服务告警}
    Route -->|单点或直接依赖| Plan
    Route -->|多跳或风暴| Sup
    Mode -->|single| Plan[Planner]
    Plan --> Exec[单图执行器]
    Mode -->|multi_agent| Sup[Supervisor]
    Sup --> Tel[telemetry_agent]
    Sup --> Infra[data_infra_agent]
    Sup --> Code[code_fix_agent]
    Tel --> ACL[专家工具白名单]
    Infra --> ACL
    Code --> ACL
    ACL -->|授权| Guard[全局预算、去重与只读约束]
    ACL -->|拒绝并记录| Critic
    Exec --> Guard
    Guard --> Tools[只读 MCP 与隔离 Docker 沙箱]
    Tools --> Compact[Drain3 与结构化证据]
    Tools -->|代码专家的匹配提交| Patch[只读 PatchProposal]
    Patch --> Compact
    Compact --> Artifact[(原文 Artifact)]
    Compact --> Critic{Critic 验证}
    Critic -->|继续或重规划| Mode
    Critic -->|证据充分或预算耗尽| Report[双维度 RCA 与确定性证据校验]
    Report -->|降级或无需审批| Finish[结束]
    Report -->|需要审批| Gate[HITL interrupt 与 Command resume]
    Gate -->|拒绝| Finish
    Gate -->|批准| Verify[Live 观察 30 秒并复检 P99 与错误率]
    Verify -->|未恢复且有重入预算| Mode
    Verify -->|超限| Esc[降级并升级人工处理]
    Verify -->|恢复| Check{确认与审批通过且恢复且质量达标}
    Check -->|是| Memory
    Check -->|否| Finish
    API <--> DB[(SQLite 检查点)]
    API -. 节点、工具与模型调用 .-> Trace[OpsTracer]
    Trace --> Local[(本地 Trace 与专家归属)]
    Trace -. 可选导出 .-> LF[Langfuse]
```

### 告警归并与专家权限

`POST /api/v1/alerts/ingest` 接收单条告警或带 `alerts` 数组的批次。默认按 60 秒滑动窗口、同服务或拓扑连通性分组，按 target_mode 隔离，重复 alert_id 幂等。通过 `GET /api/v1/incidents/groups` 查询最近事件组。归并接口不自动启动分析。调用方将每组 primary_alert 展开放入 `POST /api/v1/incidents/analyze`，附带 correlated_alerts、scenario_id 和 graph_mode。审批恢复使用原线程的图模式。

依赖边按调用方到被调用方记录，故障传播路径反向展示。上游归因综合错误率、延迟、异常出现顺序和耗时占比。链路缺失时可以继续诊断，排序属于排查线索，需要工具验证。

| 专家 | 允许的工具 |
|---|---|
| telemetry_agent | query_prometheus、query_otel_traces、fetch_container_logs、run_python_sandbox |
| data_infra_agent | inspect_mysql_readonly、query_prometheus、fetch_container_logs |
| code_fix_agent | get_git_recent_diff、fetch_container_logs |

每次派单发送 `agent_delegated`。共享执行器在调用前检查权限，越权尝试写入错误记录和追踪。代码专家仅对能与故障证据匹配的单行替换提出逆向差异建议，通过 `patch_proposed` 展示。审批不会自动应用补丁、提交 Git 或修改目标服务。

- **假设与证据**　两种 LangGraph 路径共享证据与复核流程。规划与复核使用推理模型，证据提炼用快速模型。规范化参数后按 MD5 去重，步数、Token 或时间预算耗尽时输出 `partial_degraded`。
- **只读工具**　Prometheus 查询窗口上限 60 分钟，Jaeger 最多 20 条链路，容器日志最多 10,000 行，Git 最多 10 次提交。MySQL 使用白名单和只读事务，部署时另配最小权限账号。
- **上下文管理**　Drain3 对 UUID、IP 和 TraceID 脱敏归类。证据只引用摘要和 artifact_id，原文保留在本机。摘要掩码不保护原文件，验证环境请限制访问。
- **分析与审批**　Live 沙箱使用非 root、无网络、只读根目录、256 MB 内存、0.5 CPU、64 PID 和 10 秒超时，最多修复三次。Mock 仅执行固定计数。检查点支持重启后继续审批。

- **复检与记忆**　Live 默认等待 30 秒，Mock 等待 0 秒。P99 至少下降一半或降至 200 ms 以内，且错误率低于 1%，才判定恢复。失败反馈回规划器或 Supervisor，默认最多重入一次。仅确认根因、批准且复检恢复的记录能写入记忆。召回只提供先验，仍须读取本次证据。
- **可观测性**　GET /api/v1/traces/{thread_id} 返回本地调用时间线与模型分层用量。可选安装 backend[tracing]，配置 LANGFUSE_PUBLIC_KEY、LANGFUSE_SECRET_KEY 和 LANGFUSE_HOST 启用 API 会话导出。CLI 评测只使用本地追踪。

### 从观测到可信记忆

1. 分诊探测容器、指标、链路、MySQL 和 Git 可用性。Prometheus 按 service、job 正则、全局指标名依次回退，全局名称只作线索。Adaptive 根据拓扑传播和跨服务告警确定性分流，不增加模型调用。
2. 执行器保留精确 MD5 去重，另做语义去重、不可用源拦截和空结果反馈，避免反复探测。报告分开记录技术域 `root_cause_domain` 与影响类型 `impact_type`，另附根因服务、故障机制和证据声明。[确定性校验器](backend/app/graph/verifier.py) 检查引用、声明和维度一致性，校验本身不消耗模型 Token。报告重试仍可能计费，无法确认时安全降级。
3. 长期记忆写入还要求通过证据校验与置信度门槛。矛盾记录降权，低信任或已撤销记录不召回，新证据冲突时抑制旧先验。`POST /api/v1/memories/{case_id}/feedback` 接收 `{"useful":false,"reason":"与新证据冲突"}`，信任分低于 0.3 或负反馈累计两次时撤销。

## 快速启动

在仓库根目录使用 PowerShell。需要 Python 3.11+ 和支持项目 Vite 版本的 Node.js。Mock 不需要模型密钥和 Docker。

```powershell
python -m venv backend/.venv
backend\.venv\Scripts\python.exe -m pip install -e "./backend[test]"
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在另一个终端从仓库根目录启动已有前端。

```powershell
cd frontend
npm install
npm run dev
```

打开 http://localhost:5173 ，切到 **FastAPI SSE**。选择 L3 告警，查看工具摘要、证据原文和审批卡。Vite 将 /api 转发到 127.0.0.1:8000。消融看板从 `GET /api/v1/evals/latest` 读取最近报告，缺失时返回 404，前端回退到演示数据。当前应用面向本地受信任网络，不要将审批或原文接口暴露到公网。

## 接入项目三的 Docker Compose 实验栈

项目三的 Compose 文件由目标系统维护。请先核对实际服务名、容器名、指标标签和故障控制接口。本仓库不启动目标栈。

1. 将根目录 `.env.example` 复制为 `.env`，设置 `TARGET_MODE=live`、`LLM_BASE_URL`、`LLM_API_KEY`、`FAST_MODEL` 与 `REASONING_MODEL`。使用支持 JSON 输出的 OpenAI 兼容地址，例如 Qwen 的兼容 API 基址。密钥只放在本机。
2. 设置 `PROMETHEUS_URL`、`JAEGER_URL`、`MYSQL_HOST/PORT/USER/PASSWORD`、`GIT_REPO` 和可选 `DOCKER_HOST`。按实际环境配置服务名，Jaeger 可缺省。快照使用 http_p99_ms 和 error_rate 指标。Docker 访问权限较高，应隔离运行环境。
3. 执行 `docker build -t opsgraph-sandbox:1 sandbox_image`，核对 `SANDBOX_IMAGE`。重启后端。Live 模型调用可能计费，确认数据可发送给模型服务。
4. 故障实验通过独立 CLI 操作。HTTP chaos 接口只切换 Mock 回放。先查看 YAML，确认测试数据可恢复，再做预演。

```powershell
backend\.venv\Scripts\python.exe chaos/injector.py --mode mock --scenario l1_order_npe
backend\.venv\Scripts\python.exe chaos/injector.py --mode live --project project3-lab --scenario l2_mysql_slow_lock --dry-run
```

真实注入需去掉 `--dry-run`，仅限授权的本机隔离环境。Compose 项目名必须以 `-lab` 结尾，服务名匹配 YAML 的 target_service，且只有一个运行中的容器带有 `opsgraph.chaos=enabled`。不匹配时停止。每次仅运行一个实验。

| 动作 | 目标要求和清理 |
|---|---|
| pause | Docker 暂停容器，finally 恢复。不要暂停原本已停止的容器。 |
| lock | MySQL 3306 仅映射到 127.0.0.1，独立账号 chaos_lab 使用环境变量 CHAOS_LAB_PASSWORD。预建 opsgraph_lab.probes 表及对应 id，使用行锁，finally 回滚。 |
| slow | 同一实验库执行有界 SLEEP。慢查询和行锁只作用于实验会话或探针行，业务影响需要目标侧探针流量配合。 |
| delay / config | 目标镜像需提供 /opt/opsgraph/faultctl，接受 apply TOKEN ACTION VALUE TTL_SECONDS 和 reset TOKEN。VALUE 为毫秒或配置模板名。目标端应保存原配置、按租约自动过期并支持幂等 reset。缺少适配器时不能执行。 |

实验持续 1–30 秒。正常结束、Python 异常和可处理的中断走清理路径。强制杀进程或 Docker 失联可能阻止恢复，尤其是 pause。遇到异常先检查容器状态，必要时对本次实验暂停的服务使用 `docker compose -p project3-lab unpause <service>`，核验配置、数据库会话和服务健康。

## M12 · rich24 四臂回放

| 难度 | db | cache_mq | network_config | code_jvm | cascading | 总数 |
|---|---:|---:|---:|---:|---:|---:|
| L1 | 1 | 2 | 1 | 2 | 0 | 6 |
| L2 | 3 | 3 | 2 | 1 | 0 | 9 |
| L3 | 0 | 0 | 0 | 0 | 9 | 9 |

覆盖连接池耗尽、慢查与行锁、下游超时、缓存失效与热点、消费积压、DNS/路由/TLS、反序列化和 GC。每例都有独立日志、链路和指标。原始三份 JSON 保持不变。旧订单 NPE 文件仅有两条指标，回放时按日志时间戳补算每 15 秒请求数。省略 `--check` 可按固定种子重建新增 21 份文件。

```powershell
backend\.venv\Scripts\python.exe chaos/fixture_builder.py --check
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --suite rich24 --compare-matrix --output chaos/blind_local/rich24.json
```

默认跑两条基线和四个图实验，三组消融中的 OpsGraph 复用 single_cold。四臂按同一场景依次跑 single_cold、single_warm、multi_cold、multi_warm。多 Agent 的 L3 臂共享同一批 12 条告警的聚合结果。单、多图每例各有独立临时记忆库。仅在离线夹具上对已确认且挂起的冷臂模拟审批，复检通过才写入。热臂仍需新工具证据。未写入时按未命中统计。复测相同输入只能验证复发路径，不能衡量跨故障泛化。Mock 输入按字符估算，输出按 0 计，费用为空。

真实模型回放会产生费用。以下仅示范命令，历史结果见下表。先配置模型地址、密钥和两档正单价，另在供应商侧设置限额。

```powershell
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode llm-replay --suite rich24 --compare-matrix --max-total-tokens 300000 --max-cost-usd 2 --output chaos/blind_matrix/report.json
```

- 增加 `--resume` 读取同一路径的 `<output>.progress.jsonl`。每完成一例原子替换进度文件，扣除已完成用量，跳过已完成场景。中断时未完成的一例会重跑，其未入进度的请求可能已计费，续跑前应核对账单并相应调低预算。更改模型、夹具或规则后请换输出目录。
- `--skip-baselines` 只生成独立矩阵文件，默认写入 `chaos/eval_matrix_only.json`，不用于看板。完整报告包含 `matrix_comparison`，默认整批预算按每例 6 组计算，跳过基线时为 4 组。缺少任一正单价时费用为 null，不能设置美元上限。缺少供应商输入或输出用量时停止。
- 每个图臂的耗时从调用图到返回诊断，排除模拟审批和复检。计费汇总按实际调用计入基线与各臂，不重复计算第三组。生产审批接口保持人工确认。

## 真实模型盲回放

三次报告的快慢模型均为 `qwen3.8-flash`。按实验记录使用 `LLM_ENABLE_THINKING=false`，报告 JSON 未单独保存该开关。模型真实调用，工具返回合成观测，`backend_live` 在此表示供应商计量。单价未配置，费用未知。表中的总 Token 包含输入与输出，未单列缓存输入。每套数据为一次有限样本回放，无重复试验或置信区间。相同故障热启动、模拟审批和夹具复检不能证明线上泛化或修复能力。

### rich24 · M13 前后

[Before](chaos/eval_matrix_live24.md) · [逐例 JSON](chaos/eval_matrix_live24.json) → [After](chaos/eval_matrix_live24_after.md) · [逐例 JSON](chaos/eval_matrix_live24_after.json)。同一组 24 例，其中 9 例 L3。M13 补齐专家、复核和报告上下文，调整空返回与失败重规划。多项变更一起评估，无法拆分单项贡献。

| 方法 | Top-1 前 → 后 | L3 前 → 后 | 平均步数前 → 后 | 平均定位秒前 → 后 |
|---|---:|---:|---:|---:|
| Single-LLM | 75.00% → 75.00% | — | 1 → 1 | 2.25 → 1.53 |
| Naive ReAct | 91.67% → 91.67% | — | 1.04 → 1.04 | 1.69 → 1.70 |
| Single-Cold | 62.50% → 58.33% | 88.89% → 88.89% | 6.92 → 4.71 | 39.73 → 27.31 |
| Single-Warm | 75.00% → 62.50% | 77.78% → 88.89% | 5.62 → 3.79 | 34.08 → 23.90 |
| Multi-Cold | 37.50% → 58.33% | 22.22% → 77.78% | 4.96 → 2.58 | 37.97 → 23.06 |
| Multi-Warm | 62.50% → 66.67% | 66.67% → 88.89% | 2.75 → 1.92 | 23.84 → 17.08 |

逐例统计 `matrix_comparison.cases` 下两个冷臂的 `prediction == "unknown"`，从 19/48（39.58%）降至 8/48（16.67%）。含基线的整批供应商总 Token 从 2,095,408 降至 1,492,239，减少 28.8%。Multi-Cold 的 L3 命中从 2/9 增至 7/9，但两个 Single 臂整体准确率下降，Naive ReAct 仍领先。入口日志尾部和链路动作名可能直接暴露故障线索，因此另建 hard12。

### hard12 · 去捷径六臂评测

[原始表格](chaos/eval_matrix_hard12_live.md) · [逐例与用量](chaos/eval_matrix_hard12_live.json) · [生成与防泄题检查](chaos/hard_suite.py)。4 例深埋故障、4 例级联、2 例证据不足、2 例错误记忆陷阱。入口末尾至少 30 行正常 INFO，采用中性告警与真实操作名，保留干扰提交。Single-LLM 读取告警和截断日志，Naive ReAct 可读入口日志与链路，图路径还可按权限检查其他来源。输入和工具预算不同，不能把差异全部归因于编排。两套场景和评分口径不同，不能串成版本提升曲线。

| 方法 | Top-1 | L3 | 步数 | 平均 / P95 秒 | 平均输入 Token | 平均总 Token | 记忆命中 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Single-LLM | 16.67% | — | 1 | 1.53 / — | 1,039 | — | — |
| Naive ReAct | 66.67% | — | 2 | 3.75 / — | 6,901 | — | — |
| Single-Cold | 75.00% | 25% | 4.50 | 28.24 / 45.68 | 11,835 | 14,398.4 | 0% |
| Single-Warm | 91.67% | 75% | 3.83 | 25.29 / 47.13 | — | 14,238.8 | 66.67% |
| Multi-Cold | 75.00% | 25% | 2.50 | 23.74 / 55.25 | — | 16,373.7 | 0% |
| Multi-Warm | 58.33% | 25% | 2.50 | 24.13 / 62.35 | — | 19,177.6 | 83.33% |
| Adaptive-Cold | 66.67% | 25% | 3.50 | 26.95 / 50.24 | — | 15,323.1 | 0% |
| Adaptive-Warm | 66.67% | 25% | 3.00 | 24.72 / 47.62 | — | 15,581.0 | 75% |

整批 1,240,014 Token。破折号表示原摘要未列或不适用。Top-1 包括正确拒答。技术域、根因服务、影响类型与 Unknown 只看 10 个真故障，缺失计错。误确认率是已确认报告中的错误比例，拒答率只看 2 个负样本。每次正确成本按整臂总 Token 除以正确数。

| 臂 | 技术域 | 根因服务 | 影响类型 | Unknown | 误确认 | 正确拒答 | Token / 正确 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Single-Cold | 80% | 80% | 70% | 20% | 12.50% | 100% | 19,197.9 |
| Single-Warm | 80% | 90% | 90% | 10% | 0% | 100% | 15,533.3 |
| Multi-Cold | 100% | 100% | 70% | 0% | 30% | 100% | 21,831.6 |
| Multi-Warm | 80% | 80% | 60% | 20% | 33.33% | 50% | 32,875.9 |
| Adaptive-Cold | 90% | 90% | 60% | 10% | 33.33% | 100% | 22,984.6 |
| Adaptive-Warm | 90% | 90% | 70% | 10% | 30% | 50% | 23,371.5 |

- **记忆**　Single-Warm 命中 11/12，冷对热错 0/12，陷阱抵抗 2/2，但唯一冷错且召回的案例仍错。Multi 与 Adaptive 的负迁移分别为 3/12 和 1/12，陷阱抵抗分别为 1/2 和 2/2。高召回率不保证更准确。
- **归因**　Multi-Cold 技术域、根因服务均为 10/10，影响类型只有 7/10，区分直接依赖故障与跨服务传播仍是难点。
- **路由**　冷臂 2 个 L1、6 个 L2 走 Single，4 个 L3 走 Multi，与预期分组一致率 12/12（100%）。相比 Multi-Cold，专家派单从 30 次降至 11 次（减少 63.3%），Top-1 从 75% 降至 66.67%。48 条级联告警归并为 4 组，降噪 91.67%。

```powershell
backend\.venv\Scripts\python.exe chaos/hard_suite.py --check
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --suite hard12 --compare-matrix --include-adaptive --output chaos/blind_local/hard12.json
```

离线命令仅验证流程。复现实验需另配模型、预算和授权，将模式改为 `llm-replay` 并更换输出路径，避免覆盖历史数据。

## Qiwuji Java 商城 · Live 联调记录

[本机靶场与 PowerShell 操作](labs/qiwuji/README.md) · [演练脚本](labs/qiwuji/live_drill.py) · [只读授权](labs/qiwuji/init_readonly_user.sql)。独立 Compose 覆盖层仅增加隔离标签与 MySQL 回环映射。先用 `--check-only` 验连通性，不调用模型。故障演练限授权的本机测试数据，使用独立锁连接或短暂停容器，finally 清理并设 60 秒看门狗。审批不会执行模型生成的命令。

现场联调记录确认 Docker 容器、127.0.0.1:19090 的 Spring Boot Actuator / HikariCP 指标、MySQL 8.4 的 opsgraph_ro 只读访问。当前 [容器解析](backend/app/mcp_server/tools/logs.py) 优先精确名，Compose 标签有多个结果时仅接受唯一运行或暂停实例，否则拒绝歧义。[PromQL 客户端](backend/app/mcp_server/client.py) 将 step="60s" 规范为 60 秒。无 Jaeger 时返回空拓扑，缺少有效 P99 或错误率时不确认恢复。

本机三份脱敏归档中，两次 MySQL 行锁各见 1 条锁等待、14 个进程，一次 Redis 暂停时目录接口 HTTP 200、健康检查 HTTP 503。面对现场并发异常，三次均返回 `partial_degraded / unknown`，无复检恢复记录。观测到症状不足以证实唯一根因。没有据此宣称 RabbitMQ 演练、Git 历史读取或自动修复成功。原始现场归档不公开，以上摘要与合成盲回放分开统计。
