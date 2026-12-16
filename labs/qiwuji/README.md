# Qiwuji 本机演练

仅用于可丢弃的本机商城测试数据。所有命令从 OpsGraph 根目录运行，使用 PowerShell 7、Docker Desktop Linux 容器和已有 backend 虚拟环境。不要在生产环境操作。同名项目会复用已有卷，启动前先确认数据可用于测试。不要打开 PowerShell 转录或把密码写进仓库。

## 1. 启动

启动 Docker Desktop，等待 docker info 成功。确认 Docker CLI 与脚本使用同一本机引擎，商城已有 .env 中的 Compose 变量齐全。覆盖文件只加标签与回环端口。

```powershell
docker info
$project = 'D:\Qiwuji\project'
$compose = @('compose','--env-file',"$project\.env",'-f',"$project\ops\docker-compose.yml",'-f',"$PWD\labs\qiwuji\docker-compose.override.yml")
$py = '.\backend\.venv\Scripts\python.exe'
$lab = 'labs/qiwuji/live_drill.py'
docker @compose up -d --build
docker @compose ps
docker @compose port mysql 3306
```

预期 127.0.0.1:13306。自定义端口请在启动前设置 $env:OPSGRAPH_LAB_MYSQL_PORT。商城保持 18091、Prometheus 保持 19090。不要打印展开后的 Compose 配置。

## 2. 初始化专用只读用户

仅对独立靶场运行。确认没有同名业务账号、附加角色或同名不同 Host 的账号。脚本会重置该专用账号的直接权限。首次运行 MySQL 8.4 随机生成密码并显示一次，保存至本机密码管理器。再次运行保持密码。information_schema 按已有权限自动可见。核对 SHOW GRANTS，除 USAGE 外只能有 PROCESS 与指定库 SELECT。

```powershell
Get-Content -Raw labs/qiwuji/init_readonly_user.sql | docker @compose exec -T mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot'
$env:OPSGRAPH_LAB_RO_PASSWORD = Read-Host 'opsgraph_ro password' -MaskInput
```

## 3. 只读预检

```powershell
git -C $project rev-parse --show-toplevel
# 若项目是源码导出目录，可指定同版本、含真实历史的已有本地 Git 副本
# $env:OPSGRAPH_LAB_GIT_REPO = 'C:\repos\mall'
& $py $lab --check-only
```

检查引擎、五个容器的项目与隔离标签、MySQL 回环映射和只读查询、Prometheus 抓取和 Git 历史。只打印能力清单，不注入故障，不调用模型。缺少 Git 时预检返回非零，演练仍可降级使用其余来源。无 Jaeger 时 trace_services 为空。排查连接问题时先检查容器状态、端口与授权。

## 4. 人工启动演练

仅在允许付费和允许将脱敏测试环境的日志、指标、SQL 诊断信息、Git 差异发送给所选模型后运行。先在 OpsGraph 本机 .env 配置 LLM_BASE_URL、LLM_API_KEY、FAST_MODEL 和 REASONING_MODEL。每次只选一条，等待结束再运行下一条。

```powershell
& $py $lab --drill redis_pause
& $py $lab --drill rabbitmq_pause
```

通过 GET /api/catalog 和 /actuator/health 触发业务与依赖探测。RabbitMQ 健康检查需开启 messaging 配置。请求未产生异常时不要推定故障已定位。

行锁演练需预先准备专用、非 root 的隔离锁连接账号，具有测试库 product 表的 SELECT 和 MySQL FOR UPDATE 所需权限。不要给 opsgraph_ro 增权。选择确实存在且可独占的测试商品 ID。两个连接仅执行锁定读取，等待者最多等待 55 秒，只读 MCP 检查 data_lock_waits 与 PROCESSLIST，最终回滚，不提交。

```powershell
$env:OPSGRAPH_LAB_LOCK_USER = Read-Host 'Lab lock user'
$env:OPSGRAPH_LAB_LOCK_PASSWORD = Read-Host 'Lab lock password' -MaskInput
$id = [long](Read-Host 'Disposable product.id')
& $py $lab --drill mysql_row_lock --product-id $id
```

脚本在进程内运行 Live LangGraph。出现审批时检查建议，输入 y 才恢复图并等待 30 秒复检。拒绝、无建议、异常和 Ctrl+C 均清理注入。60 秒看门狗独立清理，模型或审批等待可能超过故障期。任何模型命令均不会执行。没有 P99 直录或 Micrometer 直方图、有效请求或错误率时，复检无法证明恢复。报告位于 labs/qiwuji/reports/，仅保留结构化诊断、复检和 Trace 元数据，不存原始日志和模型自由文本。

## 5. 核对清理

强杀进程、断电或 Docker 守护进程异常时无法保证 finally 执行。检查 docker compose ps，确认属于本次演练且仍暂停时才手工恢复对应服务。数据库断连自动回滚，另有会话超时保护。结束后清除当前会话凭证。仅在本次专用靶场不再使用时停止服务，保留数据卷。

```powershell
docker @compose ps
# docker @compose unpause redis
# docker @compose unpause rabbitmq
Remove-Item Env:OPSGRAPH_LAB_RO_PASSWORD,Env:OPSGRAPH_LAB_LOCK_PASSWORD -ErrorAction SilentlyContinue
# docker @compose down
```
