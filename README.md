# OpsGraph V3

OpsGraph 从微服务告警和分布式链路中提取可核验的根因证据。V3 支持按拓扑归并告警、由 Supervisor 分派领域专家，以及在人工审批前展示只读补丁建议。默认 `GRAPH_MODE=single`，可按请求选择 `multi_agent`。审批仅记录决策，真实系统中的变更由运维人员另行完成。

## 架构与数据流

```mermaid
flowchart TD
    Batch[告警风暴] --> Storm[SQLite 滑动窗口聚合]
    OTel[OTel / Jaeger 跨服务 Span] --> Known[服务连通分量与上游归因]
    Known --> Storm
    Storm --> Group[主告警与兄弟告警]
    Group -->|调用方提交每组一次 analyze| API[FastAPI / SSE]
    Alert[单告警] --> API
    API --> T[三分钟快照与分诊]
    T --> Topo[拓扑分析与嫌疑根因 Top 3]
    Known --> Topo
    Topo --> Q[召回相似事件]
    Memory[(SQLite Episodic Memory)] --> Q
    Q --> Mode{graph_mode}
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
    Critic -->|证据充分或预算耗尽| Report[RCA 引用校验]
    Report -->|降级或无需审批| Finish[结束]
    Report -->|需要审批| Gate[HITL interrupt 与 Command resume]
    Gate -->|拒绝| Finish
    Gate -->|批准| Verify[Live 观察 30 秒并复检 P99 与错误率]
    Verify -->|未恢复且有重入预算| Mode
    Verify -->|超限| Esc[降级并升级人工处理]
    Verify -->|恢复| Check{确认根因且审批通过且复检恢复}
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
2. 设置 `PROMETHEUS_URL`、`JAEGER_URL`、`MYSQL_HOST/PORT/USER/PASSWORD`、`GIT_REPO` 和可选 `DOCKER_HOST`。告警 service 需要能定位相应容器、Jaeger 服务与 Prometheus service 标签。快照使用 http_p99_ms 和 error_rate 指标。Docker 访问权限较高，应隔离运行环境。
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

## 消融评测

```powershell
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --limit 3 --compare-memory
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock
backend\.venv\Scripts\python.exe -m pytest backend/tests -v
```

前三例固定覆盖 L1、L2、L3。省略 limit 运行 36 例，分别为显性错误 8 例、静默退化 14 例、跨组件级联 14 例。每次覆盖 chaos/eval_report.json 和同名 Markdown，可用 --output 指定其他 JSON 路径。只有默认路径由看板读取。

**以下为离线规则模型的流程验证。** 三例来自已有合成夹具，其余 33 例复用背景流量并注入 YAML 中的信号和链路。三组共用基于观测文本的分类规则，规则与场景在同一项目中开发，样本不独立。参考标签仅用于事后评分。即使全对也不能推断真实模型准确率或生产收益。

- Single-LLM 用告警和日志末尾最多 10 行、1,200 字符做一次判断。
- Naive ReAct 先取未压缩日志，无法分类时再读链路。无假设规划。
- OpsGraph 运行编译后的 LangGraph，使用离线规划或专家派单、Drain3、证据提炼与引用校验。计时至 RCA，人工审批不计入。评测不会注入 Live 故障。
- Top-1 比较根因类别，expected_keywords 供人工复核。输入量按每次模型输入序列化字符数除以 4 累加估算，不含输出、缓存或真实分词。步数是工具调用数，单次判断记 1。MTTR 字段使用本机定位耗时，未计入真实修复时间。
- SQL 拦截率为三组共用的 6 条禁止语句探针。无沙箱故障修复样本时前端数值字段填 0，表内标 N/A。Mock JSON 的 source 为 demo_preview，真实模型回放报告为 backend_live。看板读取通用三组指标，V2 / V3 成对明细请查看 JSON 或 Markdown。

### V3 同场景对比

```powershell
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --limit 3 --compare-v3
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --compare-v3 --output chaos/eval_v3_full.json
```

第一条用于快速验收。以下取第二条的 36 例全量结果，包含 14 例 L3。JSON 的 `v3_comparison` 包含两组汇总、逐例预测、派单序列和风暴统计，Markdown 输出同名表格。兼容看板的前三组保持 Single-LLM、Naive ReAct 和当前 OpsGraph 方法的顺序。

| 方法 | 整体 Top-1 | L3 Top-1 | 平均图内步数 | 平均输入 Token 估算 |
|---|---:|---:|---:|---:|
| OpsGraph V2 (Single-Agent) | 100.00% | 100.00% | 2.39 | 2719.9 |
| OpsGraph V3 (Multi-Agent + Topology + Storm Correlation) | 100.00% | 100.00% | 2.72 | 5280.4 |

| 专家 | 派单次数 | 占比 |
|---|---:|---:|
| telemetry_agent | 71 | 72.45% |
| data_infra_agent | 26 | 26.53% |
| code_fix_agent | 1 | 1.02% |

L3 共 14 场，每场 12 条。168 条告警归并为 14 组，noise_reduction_ratio = 91.67%。

#### 如何解读

- **分类**　两组都用相同合成观测和规则分类器。V2 指当前实现的 single 路径，保留 M9 分诊拓扑采集。V3 在多专家图中使用拓扑、派单和关联告警。两组均从空记忆开始，计到根因报告或审批挂起。分类全中只说明这批脚本回放通过，没有测出准确率提升，也不能外推到真实 Qwen 或生产环境。
- **每次诊断成本**　步数采用图内 step_count，派单来自实际 agent_delegated 事件，次数包含同一专家多次受派。输入量按每次模型调用的输入数据序列化字符数除以 4 估算，不含系统提示、模型输出、缓存折扣或精确分词。本次 V3 的平均步数和输入量均高于 V2，派单与关联上下文增加了开销。
- **风暴压缩**　每例 L3 从回放拓扑选择服务，按 5 秒间隔生成 12 个唯一告警 ID。每场使用独立 SQLite 库，统计全部事件组，按 1 − 组数 / 原始告警数计算降噪率。V3 选最大组的主告警进入图，兄弟告警作为上下文。V2 每例同样只运行一次。该设计没有对照执行 168 次独立诊断，不能把降噪比例等同于模型费用或时延降幅。真实流量中的误合并、漏合并和跨窗口表现仍需验证。
- **验证范围**　多专家分支已通过离线测试。外部模型、项目三真实故障注入和 Langfuse 云端均未在本次基准中调用。CLI 不会把模拟结果标为真实模型用量。

### 冷启动与热记忆

运行全量对比可使用 `backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode mock --compare-memory --output chaos/eval_full.json`。默认验收命令加 `--limit 3` 时取每级一例。对比数据位于 JSON 的 memory_comparison 和同名 Markdown 中。

每例使用独立临时库。冷启动定位后，脚本仅在离线环境模拟审批，走实际复检和写入门禁。随后以新线程重放相同输入，召回已验证的记录并用新的日志或链路观测复核。未命中的样本也计入均值。统计从图调用到返回报告的时间，含分诊、检索和本地追踪，不含编译、模拟审批与复检等待。图内步数只计算 executor，热启动分诊还会采样日志。降幅按两组均值之差除以冷启动均值计算。以下是一次本机运行，计时随环境波动，热组固定后跑，可能受文件缓存影响。

离线规则回放（输入 Token 为估算） · 36 例 · 2026-12-14T05:47:15.998035+00:00

| 方法 | 分类 Top-1 | 平均输入 Token | 平均步数 | 定位秒数 | 沙箱修复 | SQL 拦截 |
|---|---:|---:|---:|---:|---:|---:|
| Single-LLM Baseline | 55.56% | 311 | 1.0 | 0.00026 | N/A | 100.0% |
| Naive ReAct Baseline | 97.22% | 30196 | 1.36 | 0.01708 | N/A | 100.0% |
| OpsGraph V2 | 100.0% | 2720 | 2.39 | 0.04231 | N/A | 100.0% |

#### 冷热记忆对比 · 命中 36/36

| 方法 | 平均图内步数 | 平均输入 Token 估算 | 平均定位秒数 | 分类 Top-1 |
|---|---:|---:|---:|---:|
| OpsGraph V2 (Cold Start) | 2.39 | 2719.9 | 0.04231 | 100.00% |
| OpsGraph V2 (Warm Memory) | 1.00 | 1576.1 | 0.02316 | 100.00% |
| 降幅 | 58.14% | 42.05% | 45.26% | — |

这是同一批合成场景的复发对比，不能推断未知故障上的泛化效果。共享分类规则和调试集会抬高命中率。没有发生沙箱修复，JSON 指标用 0 占位。

### 真实模型盲回放

此命令会产生外部请求及潜在费用。先在仓库根目录的 .env 配置 LLM_BASE_URL（OpenAI-compatible 或 Qwen 兼容地址，含 /v1）、LLM_API_KEY、FAST_MODEL 与 REASONING_MODEL。设置 FAST_MODEL_COST_PER_1K、REASONING_MODEL_COST_PER_1K 为每千个输入加输出 Token 的美元估价。单价为 0 时，未定价的费用为 null。示例预算请按实际价格调整。

```powershell
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode llm-replay --graph-mode single --limit 3 --max-total-tokens 60000 --max-cost-usd 1 --output chaos/blind_single/eval_report.json
backend\.venv\Scripts\python.exe chaos/eval_runner.py --mode llm-replay --graph-mode multi_agent --limit 3 --max-total-tokens 60000 --max-cost-usd 1 --output chaos/blind_multi/eval_report.json
```

- 两条命令独立计费并各自运行两组基线和指定图。预算按单次进程限制，比较时应固定供应商、模型、样本和预算。两组使用独立目录，避免覆盖 badcases.md。默认图为 single，multi_agent 在 L3 同步构造风暴。--compare-v3 和 --compare-memory 仅用于 mock，不能与显式 --graph-mode 组合。
- 省略 --limit 会处理全部 36 例。仅模型使用真实 HTTP，MCP、日志、指标及沙箱均留在本地回放模式，不注入故障、不执行修复、不自动批准。每例使用空记忆库。场景标识、参考类别、预期关键词和注入参数不会作为模型输入，合成信号仍可能暴露显著线索。
- Single-LLM 读取最近 10 行、至多 1200 字符。Naive ReAct 读取最近 24 行、至多 4096 字符，判断不明时追加两条链路。OpsGraph 使用所选诊断图。前端兼容字段 opsgraph_v1 仍代表第三组，组名指明实际版本。
- 每例每组限制 TOKEN_BUDGET、MAX_STEPS 和 DEADLINE_SECONDS。整批默认 Token 上限为单组预算乘以样本数再乘以 3。--max-cost-usd 按较贵档单价换算为更保守的总 Token 上限，要求两档均已定价。请求前按消息 UTF-8 字节数加 256 预留输入，输出最多 1024 Token。供应商分词、缓存和分档定价有差异，应用端估算不能代替平台硬性扣费限额。
- 只计供应商返回的 prompt_tokens 和 completion_tokens。缺少明细、响应无效、网络错误或预算不足时停止后续请求，保留上一份报告。已发出的请求可能已计费，SQLite 保存已收到的调用信息。
- 默认生成 chaos/eval_report.json（source 为 backend_live，llm_replay.cases 每例每组一条）、chaos/eval_report.md、chaos/eval_report.sqlite 和 chaos/badcases.md。自定义 --output 时相关文件随报告写入同目录。按 Trace ID 可复查本地明细。离线测试中的模拟响应仅验证契约，不能计作真实评测成绩。

## Badcase 与复盘

在 l3_mq_cascade_noise 中，Single-LLM 末尾只看到了噪声。ReAct 从日志识别出 RabbitMQ 后已给出 cache_mq 判断，提前停止，漏掉线程池与网关。两种图继续拉取调用链，识别 callback.await，单图再统计 504，多专家图复核队列积压。另一次试跑中 L1 的空指针被高频模板遮住，改为离线提炼优先保留 ERROR 与异常行。上述规则仍可能被无关报错误导。

复盘时记录场景和版本、预期与预测、第一处偏离、证据 ID 与原文位置、预算消耗、修改内容和独立留出集复测结果。避免把同一批调试样本当成盲测集。

## 路线图

- **V2**　已实现复检、记忆、分层追踪与盲回放。后续需要独立标注留出集和真实账单校准。
- **V3**　已实现确定性拓扑、风暴聚合、最小权限派单、只读补丁与同场景对比。仍需项目三真实探针演练。
- **V4**　探索多服务并发诊断、跨事件经验复用和回归趋势分析。
