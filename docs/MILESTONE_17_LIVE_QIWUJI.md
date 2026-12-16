# Milestone 17 — 真实 Java 微服务商城（Qiwuji）端到端联调与项目封版

> **定位**：4 步封神路线（M14 → M17）的最终压轴阶段。
> 将 OpsGraph（`TARGET_MODE=live`）真正接入本机已有的 **Qiwuji 多商家 Java 商城（`D:\Qiwuji\project`）** Docker Compose 微服务栈（MySQL 8.4 + Redis 7 + RabbitMQ 3.13 + Spring Boot `mall` + `channel` 支付回调 + Prometheus `127.0.0.1:19090`），跑通**真实容器日志、真实 Prometheus 指标、真实只读 MySQL 诊断、真实 Git 历史与真实故障演练（人工审批 + 恢复复检）**，让 OpsGraph 彻底超越纯合成数据 Demo。

---

## 0. 红线与安全边界（强制）

1. **绝不修改 `D:\Qiwuji` 业务源码与原有 Compose 文件**：所有联调配置、只读初始化脚本与演练编排全部放在 OpsGraph 仓库下的独立目录 `labs/qiwuji/`，通过 `docker compose -f D:\Qiwuji\project\ops\docker-compose.yml -f labs/qiwuji/docker-compose.override.yml` 以叠加方式启动。
2. **严格只读最小权限**：
   - MySQL 仅暴露本机回环端口 `127.0.0.1:13306:3306`（绝不监听 `0.0.0.0`），并创建专用只读账号 `opsgraph_ro`（仅授予 `PROCESS` 与 `SELECT` on `performance_schema.*` / `information_schema.*` / `qiwuji.*`，严禁任何 `INSERT/UPDATE/DELETE/DROP/ALTER/SUPER/SHUTDOWN` 权限）。
   - OpsGraph 所有 MCP 工具保持 100% 只读，审批后仍绝不自动执行生产写操作或重启容器。
3. **零回归**：原有 **201 项 pytest 必须 100% 通过**；严禁修改 `frontend/`、`chaos/scenarios/*.yaml`、`chaos/fixtures/*.json`、`chaos/hard_fixtures/*.json` 及历史评测报告。
4. **开发测试阶段严禁发起真实付费 LLM 调用**（单元测试全部离线 Mock；真实联调演示由脚本一键执行并在用户启动 Docker Desktop 后验收）。

---

## 1. 适配真实 Prometheus / Docker 容器命名（Live 模式实用化升级）

通过检查 `D:\Qiwuji\project\ops\prometheus-compose.yml` 与 `docker-compose.yml`，发现真实微服务栈与合成夹具存在 3 个典型工程差异，需要在 `backend/app/mcp_server/` 做通用适配（严禁硬编码 `qiwuji` 名称）：

1. **Prometheus 标签通用回退（`backend/app/mcp_server/client.py` & `tools/prometheus.py`）**：
   - Spring Boot Actuator + Prometheus 默认导出 `job="tech-mall"`、`application=...` 等标准标签，未必带有 `service="<name>"`。
   - 适配：`discover_capabilities()` 与 `gather_golden_snapshot()` 在 Live 模式下：
     - 先查 `{service="<svc>"}`；若返回空，则自动回退查询 `{job=~".*<svc>.*"}` 或 `/api/v1/label/__name__/values`（过滤并截取前 32 个核心业务/JVM/HTTP/DB 指标名，如 `http_server_requests_*`、`hikaricp_*`、`jvm_gc_*`、`mall_*`、`up`），让 Agent 在任意标准 Prometheus 实例上都能真正看到真实指标！
   - `post_fix_metrics()` 在 Live 模式下：若未查到 `http_p99_ms` / `error_rate`，支持从标准 Micrometer/Prometheus 指标安全推导（或查询 `up` + `http_server_requests_seconds_count`），并在缺失时如实返回空字典（绝不伪造恢复！）。
2. **Docker 容器名灵活匹配（`backend/app/mcp_server/tools/logs.py`）**：
   - Docker Compose 实际容器名通常为 `<project>-<service>-1`（例如 `qiwuji-mall-1`、`qiwuji-redis-1`、`qiwuji-mysql-1`、`qiwuji-rabbitmq-1`）。
   - 适配：`fetch_container_logs(container)` 与 `container_health(container)` 优先精确匹配 `container`，若找不到则按 Compose 标签 `com.docker.compose.service=<container>` 或 `*-<container>-1` 唯一匹配（若命中多个则报错拒绝歧义，绝不乱读其他项目容器）。
3. **Jaeger 缺失优雅降级（`backend/app/topology/service_graph.py` & `client.py`）**：
   - 若目标本地栈暂未部署 Jaeger（如当前 Qiwuji Compose 仅开 Prometheus + Grafana），`query_otel_traces` 与 `fetch_topology` 在 Live 模式下遇到连接不可达时优雅返回空列表 / 空拓扑（并在 `capabilities` 中标明 `trace_services: []`），不阻塞日志 + Prometheus + MySQL + Git 的端到端诊断！

---

## 2. Qiwuji 真实靶场联调套件（`labs/qiwuji/`）

在 OpsGraph 仓库新增独立目录 `labs/qiwuji/`，包含：

1. **`labs/qiwuji/docker-compose.override.yml`**：
   - 叠加到 `D:\Qiwuji\project\ops\docker-compose.yml` 上，仅做 2 件事：
     - 将 `mysql` 映射至本机回环 `127.0.0.1:${OPSGRAPH_LAB_MYSQL_PORT:-13306}:3306`；
     - 为 `mall`、`redis`、`rabbitmq`、`mysql`、`channel` 打上隔离标签 `opsgraph.chaos=enabled`（方便安全校验只操作本机靶场容器）。
2. **`labs/qiwuji/init_readonly_user.sql`**：
   - 幂等创建 MySQL 只读账号 `opsgraph_ro`（仅 `PROCESS` 与只读 `SELECT` 权限），并在 README 说明一键初始化命令。
3. **`labs/qiwuji/live_drill.py`（端到端真实故障联调与证据归档脚本）**：
   - 支持 `--check-only`（只检查 Docker、Prometheus `127.0.0.1:19090`、MySQL `127.0.0.1:13306`、Git 仓库 `D:\Qiwuji\project` 连通性并打印真实能力发现结果，不注入故障、不调用 LLM）；
   - 支持 3 个安全可逆的真实故障演练（`try ... finally` 严格保证无论是否异常都立即恢复容器/回滚事务！）：
     1. **`redis_pause`**：短暂暂停 `qiwuji-redis-1` → 请求 `http://127.0.0.1:18091` 触发真实报错日志与指标 → 调用 OpsGraph `TARGET_MODE=live` 完成真实根因定位（`cache_mq`）→ 人工确认审批 → 恢复容器 → 真实等待并执行 Post-Fix 健康复检！
     2. **`mysql_row_lock`**：在隔离事务中对 `qiwuji` 某测试行加短暂行锁（带超时保护与强制 `ROLLBACK`）→ 触发真实 `SHOW PROCESSLIST` / `performance_schema.data_lock_waits` 现场 → OpsGraph 通过真实只读 MySQL MCP 工具抓出阻塞线程！
     3. **`rabbitmq_pause`**（或 `channel_pause`）：短暂暂停 `qiwuji-rabbitmq-1` / `qiwuji-channel-1` → 触发真实异步/回调故障日志 → OpsGraph 联合容器日志与 Prometheus 指标定位上游故障并走完审批复检闭环！
   - 每次演练自动归档脱敏后的真实诊断报告与 Trace JSON 到 `labs/qiwuji/reports/`（绝不落盘密码或 API Key）。
4. **`labs/qiwuji/README.md`**：
   - 一步步给出 Windows PowerShell 启动命令（启动 Docker Desktop → 启动 Qiwuji Lab → 创建 `opsgraph_ro` → `--check-only` 验连通 → 跑真实故障演练）。

---

## 3. 专项测试与强制验收命令

### 新增测试文件
- `backend/tests/test_m17_live_adapter.py`（全离线 Mock，覆盖真实环境适配逻辑）：
  1. Prometheus Live 能力发现：`{service=...}` 为空时自动回退到 `{job=~...}` 与 `/api/v1/label/__name__/values` 并截取合理指标；
  2. Docker 容器名解析：精确匹配失败时，通过 Compose 标签 `com.docker.compose.service` 唯一匹配 `<project>-<service>-1`，多匹配时安全拒绝；
  3. Jaeger 不可达时 `discover_capabilities`、`fetch_topology` 与整条图诊断（日志 + Prometheus + MySQL + Git）依然正常跑通并出报告；
  4. `labs/qiwuji/docker-compose.override.yml` 与 `init_readonly_user.sql` 静态安全校验（确认 MySQL 仅绑 `127.0.0.1`、无任何写权限 `GRANT`、无硬编码密钥）；
  5. `labs/qiwuji/live_drill.py` 演练异常恢复测试（模拟中断时 `finally` 必然 `unpause` 容器并 `rollback` 数据库事务）。

### 强制验收命令（必须全部执行并贴出原始输出）

```powershell
# 1. 全量 pytest 回归（原有 201 项 + M17 新增专项测试全部通过，0 失败）
cd backend
.\.venv\Scripts\pytest.exe tests/ -v

# 2. 检查 live_drill.py CLI 参数解析正常（无需 Docker 运行）
cd ..
backend\.venv\Scripts\python.exe labs/qiwuji/live_drill.py --help
```

**完成后停止开发并汇报，不要修改 `D:\Qiwuji` 内的任何文件，也不要发起真实付费 LLM 调用。**
