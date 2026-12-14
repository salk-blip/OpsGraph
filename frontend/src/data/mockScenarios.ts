import {
  AlertPayload,
  EvalBenchmarkReport,
  MetricPoint,
  SSEEvent,
} from '@/types/sse'

export interface DemoScenario {
  id: string
  level: 'L1' | 'L2' | 'L3'
  badgeColor: string
  emoji: string
  shortName: string
  tagline: string
  alert: AlertPayload
  artifacts: Record<string, { title: string; content: string }>
  preFixMetrics: MetricPoint[]
  postFixMetrics: MetricPoint[]
  events: Array<{ delayMs: number; event: Omit<SSEEvent, 'thread_id' | 'ts'> }>
  postApprovalEvents: Array<{ delayMs: number; event: Omit<SSEEvent, 'thread_id' | 'ts'> }>
}

export const DEMO_SCENARIOS: DemoScenario[] = [
  {
    id: 'l3_mq_cascade_noise',
    level: 'L3',
    badgeColor: 'bg-coral text-white',
    emoji: '🌪️',
    shortName: 'MQ 堆积级联 + 噪声风暴',
    tagline: '网关 504 飙升 + 万行 WARN 干扰，跨 3 层剥离表象直击 RabbitMQ 死信源头',
    alert: {
      alert_id: 'ALT-2026-9031',
      title: 'mall-gateway HTTP 504 超时率飙升至 18.6%',
      service: 'order-service',
      severity: 'P0',
      fired_at: '2026-12-14T09:42:10+08:00',
      labels: { env: 'prod', cluster: 'mall-compose', tier: 'L3-cascading' },
      description: '结算接口 /api/orders/checkout 504 报错与 P99 延迟突破 4.2s，同时伴随大量库存告警噪声。',
    },
    artifacts: {
      'a1b2c3d4e5f600010002000300040001': {
        title: 'order-service 容器原始日志 (8,420 行 → Drain3 聚类)',
        content: `[Drain3 Compressed Summary: 8,420 lines -> 14 templates, 94.6% reduction]
4,812x WARN [inventory-cache] soft-refresh jitter=<NUM>ms trace=<HEX> (噪声干扰项)
2,190x ERROR [http-nio-8080-exec-<NUM>] RejectedExecutionException: callback-pool queue full (active=200/200) trace=<HEX>
  984x WARN [rabbit-listener-<NUM>] Consumer ack timeout 30000ms on queue=order.stock.sync deliveryTag=<NUM>
  310x ERROR [gateway] upstream timed out (110: Connection timed out) uri=/api/orders/checkout
  124x INFO [actuator] health check ok

--- Raw Tail Sample ---
2026-12-14 09:41:58.112 ERROR [http-nio-8080-exec-194] trace=4bf92f3577b34da6 RejectedExecutionException: Task CallbackWaiter rejected from ThreadPoolExecutor[Running, pool size = 200, active threads = 200, queued tasks = 500]
2026-12-14 09:41:58.409 WARN  [rabbit-listener-04] trace=91ac7d110e8a2f0c Consumer ack timeout on order.stock.sync; redelivered=true`,
      },
      'a1b2c3d4e5f600010002000300040002': {
        title: 'Docker 沙箱时间窗相关性分析脚本与输出',
        content: `# Auto-repaired Attempt #2 (Exit Code 0, 142ms, network=none, mem<=256m)
import json, numpy as np

with open('/data/input') as f:
    series = json.load(f)

r_mq_pool = np.corrcoef(series['mq_ready_msgs'], series['tomcat_active_threads'])[0, 1]
r_warn_p99 = np.corrcoef(series['cache_warn_rate'], series['gateway_p99_ms'])[0, 1]
lag_sec = series['pool_spike_ts'] - series['mq_backlog_start_ts']

print(json.dumps({
    'corr_mq_to_threadpool': round(float(r_mq_pool), 4),
    'corr_cache_warn_to_p99': round(float(r_warn_p99), 4),
    'propagation_lag_seconds': lag_sec,
    'verdict': 'MQ backlog leads thread-pool saturation by 42s; cache WARN is uncorrelated noise.'
}, indent=2))

--- STDOUT ---
{
  "corr_mq_to_threadpool": 0.9642,
  "corr_cache_warn_to_p99": 0.1128,
  "propagation_lag_seconds": 42,
  "verdict": "MQ backlog leads thread-pool saturation by 42s; cache WARN is uncorrelated noise."
}`,
      },
    },
    preFixMetrics: [
      { time: '09:38', p99_ms: 48, error_rate: 0.1, phase: 'normal' },
      { time: '09:39', p99_ms: 52, error_rate: 0.1, phase: 'normal' },
      { time: '09:40', p99_ms: 420, error_rate: 1.4, phase: 'incident' },
      { time: '09:41', p99_ms: 2180, error_rate: 9.8, phase: 'incident' },
      { time: '09:42', p99_ms: 4260, error_rate: 18.6, phase: 'incident' },
    ],
    postFixMetrics: [
      { time: '09:38', p99_ms: 48, error_rate: 0.1, phase: 'normal' },
      { time: '09:39', p99_ms: 52, error_rate: 0.1, phase: 'normal' },
      { time: '09:40', p99_ms: 420, error_rate: 1.4, phase: 'incident' },
      { time: '09:41', p99_ms: 2180, error_rate: 9.8, phase: 'incident' },
      { time: '09:42', p99_ms: 4260, error_rate: 18.6, phase: 'incident' },
      { time: '09:43', p99_ms: 680, error_rate: 2.1, phase: 'recovered' },
      { time: '09:44', p99_ms: 61, error_rate: 0.1, phase: 'recovered' },
    ],
    events: [
      {
        delayMs: 350,
        event: {
          event: 'node_start',
          step: 0,
          payload: { node: 'triage', label: '拉取黄金 3 分钟观测快照（确定性入口）' },
        },
      },
      {
        delayMs: 750,
        event: {
          event: 'snapshot_ready',
          step: 0,
          payload: {
            service: 'order-service',
            p99_ms: 4260,
            error_rate: '18.6%',
            qps: 142,
            mq_backlog: 14820,
            recent_commits: [
              'a91c3e2 feat(stock): adjust inventory cache refresh jitter (2h ago)',
              'f04b81d fix(mq): enable manual ack on order.stock.sync (18m ago)',
            ],
            token_used: 0,
          },
        },
      },
      {
        delayMs: 650,
        event: {
          event: 'node_start',
          step: 1,
          payload: { node: 'planner', label: '假设规划器生成 3 条优先级根因假设' },
        },
      },
      {
        delayMs: 800,
        event: {
          event: 'hypotheses_updated',
          step: 1,
          payload: {
            token_used: 1850,
            hypotheses: [
              {
                id: 'H1',
                title: 'Redis 库存缓存异常引发网关级联超时',
                category: 'cache_mq',
                priority: 1,
                status: 'investigating',
                verification_plan: '拉取 order-service 日志并做 Drain3 聚类，对比 Redis 延迟指标',
                supporting_evidence_ids: [],
              },
              {
                id: 'H2',
                title: 'RabbitMQ 消费阻塞堆积导致回调线程池打满（L3 级联）',
                category: 'cascading',
                priority: 2,
                status: 'pending',
                verification_plan: '核对 order.stock.sync 队列堆积曲线与最近 MQ 手动 ACK 提交 f04b81d',
                supporting_evidence_ids: [],
              },
              {
                id: 'H3',
                title: 'MySQL 主库锁等待拖垮结算接口',
                category: 'db',
                priority: 3,
                status: 'pending',
                verification_plan: '检查 OTel Trace 数据库 Span 耗时占比',
                supporting_evidence_ids: [],
              },
            ],
          },
        },
      },
      {
        delayMs: 650,
        event: {
          event: 'node_start',
          step: 2,
          payload: { node: 'executor', label: '并行调用只读 MCP 工具取证' },
        },
      },
      {
        delayMs: 800,
        event: {
          event: 'tool_call',
          step: 2,
          payload: {
            tool_name: 'fetch_container_logs',
            args: { container: 'mall-order-service', window: '5m', max_lines: 10000 },
            latency_ms: 214,
            success: true,
            summary: '拉取 8,420 行日志并经 Drain3 聚类为 14 条模板（字符压缩率 94.6%）',
            drain_stats: { line_count: 8420, template_count: 14, reduction: 0.946 },
            artifact_id: 'a1b2c3d4e5f600010002000300040001',
          },
        },
      },
      {
        delayMs: 650,
        event: {
          event: 'node_start',
          step: 2,
          payload: { node: 'compactor', label: 'Drain3 压缩 + 轻量模型沉淀结构化证据' },
        },
      },
      {
        delayMs: 700,
        event: {
          event: 'evidence_added',
          step: 2,
          payload: {
            token_used: 3120,
            evidence: {
              id: 'E1',
              source_tool: 'fetch_container_logs + Drain3',
              summary:
                '8,420 行日志中 4,812 条为缓存软刷新 WARN；核心报错为 2,190 次 callback-pool 线程池满（200/200）及 984 次 order.stock.sync 消费 ACK 超时。',
              key_metrics: { raw_lines: 8420, templates: 14, reduction: '94.6%', pool_active: '200/200' },
              artifact_id: 'a1b2c3d4e5f600010002000300040001',
              timestamp: '09:42:14',
            },
          },
        },
      },
      {
        delayMs: 650,
        event: {
          event: 'node_start',
          step: 3,
          payload: { node: 'critic_verifier', label: '反思校验：缓存噪声与 MQ 堆积需用时序相关性甄别 → 触发 Replan' },
        },
      },
      {
        delayMs: 750,
        event: {
          event: 'hypotheses_updated',
          step: 3,
          payload: {
            token_used: 4480,
            hypotheses: [
              {
                id: 'H1',
                title: 'Redis 库存缓存异常引发网关级联超时',
                category: 'cache_mq',
                priority: 1,
                status: 'refuted',
                verification_plan: 'Prometheus 显示 Redis P99 稳定在 1.8ms，缓存 WARN 与 504 无关',
                supporting_evidence_ids: ['E1'],
                refutation_reason: 'Redis 延迟正常（1.8ms），WARN 为无关抖动噪声',
              },
              {
                id: 'H2',
                title: 'RabbitMQ 消费阻塞堆积导致回调线程池打满（L3 级联）',
                category: 'cascading',
                priority: 1,
                status: 'investigating',
                verification_plan: '在隔离 Docker 沙箱计算 MQ 堆积与线程池打满的时间窗相关性，并检查提交 f04b81d Diff',
                supporting_evidence_ids: ['E1'],
              },
              {
                id: 'H3',
                title: 'MySQL 主库锁等待拖垮结算接口',
                category: 'db',
                priority: 3,
                status: 'refuted',
                verification_plan: 'OTel Trace 显示 DB Span 平均耗时 6.4ms，无锁表',
                supporting_evidence_ids: [],
                refutation_reason: 'DB Span 耗时正常（6.4ms）',
              },
            ],
          },
        },
      },
      {
        delayMs: 700,
        event: {
          event: 'node_start',
          step: 4,
          payload: { node: 'executor', label: '启动无网 Docker 沙箱做时序相关性计算 + 查 Git Diff' },
        },
      },
      {
        delayMs: 950,
        event: {
          event: 'tool_call',
          step: 4,
          payload: {
            tool_name: 'run_python_sandbox',
            args: { artifact_id: 'a1b2c3d4e5f600010002000300040002', network_mode: 'none', mem_limit: '256m' },
            latency_ms: 486,
            success: true,
            sandbox_attempts: 2,
            sandbox_repaired: true,
            sandbox_stderr: 'Attempt #1 KeyError: "mq_backlog" -> 自动修正键名为 "mq_ready_msgs" 后第 2 次通过',
            summary: 'Pearson 相关系数 r=0.9642（MQ 堆积领先线程池打满 42s），缓存 WARN 相关性仅 0.1128（证伪噪声）',
            artifact_id: 'a1b2c3d4e5f600010002000300040002',
          },
        },
      },
      {
        delayMs: 650,
        event: {
          event: 'tool_call',
          step: 4,
          payload: {
            tool_name: 'get_git_recent_diff',
            args: { commit: 'f04b81d', service: 'order-service' },
            latency_ms: 88,
            success: true,
            summary: '定位 StockSyncConsumer.java:74 异常分支漏写 channel.basicNack()，导致 Unacked 消息锁死消费者线程',
          },
        },
      },
      {
        delayMs: 700,
        event: {
          event: 'evidence_added',
          step: 4,
          payload: {
            token_used: 6240,
            evidence: {
              id: 'E2',
              source_tool: 'run_python_sandbox',
              summary: '沙箱时序相关性 r=0.9642，证实 MQ 队列堆积领先线程池耗尽 42 秒；缓存 WARN 相关性仅 0.1128。',
              key_metrics: { pearson_r: 0.9642, lead_time_sec: 42, attempts: '2 (自修复成功)' },
              artifact_id: 'a1b2c3d4e5f600010002000300040002',
              timestamp: '09:42:22',
            },
          },
        },
      },
      {
        delayMs: 550,
        event: {
          event: 'evidence_added',
          step: 4,
          payload: {
            token_used: 6910,
            evidence: {
              id: 'E3',
              source_tool: 'get_git_recent_diff',
              summary: '18 分钟前提交 f04b81d 在 StockSyncConsumer.java:74 开启手动 ACK 但 catch 分支遗漏 basicNack，造成消费者悬挂。',
              key_metrics: { commit: 'f04b81d', file: 'StockSyncConsumer.java:74' },
              timestamp: '09:42:24',
            },
          },
        },
      },
      {
        delayMs: 650,
        event: {
          event: 'node_start',
          step: 5,
          payload: { node: 'rca_report', label: '证据链闭环校验通过（E1/E2/E3 100% 核验无幻觉）→ 生成 RCA 报告' },
        },
      },
      {
        delayMs: 750,
        event: {
          event: 'hypotheses_updated',
          step: 5,
          payload: {
            token_used: 7640,
            hypotheses: [
              {
                id: 'H1',
                title: 'Redis 库存缓存异常引发网关级联超时',
                category: 'cache_mq',
                priority: 1,
                status: 'refuted',
                verification_plan: '相关性 0.1128，确认为无关噪声',
                supporting_evidence_ids: ['E1'],
                refutation_reason: 'Redis P99=1.8ms 且相关性仅 0.1128',
              },
              {
                id: 'H2',
                title: 'RabbitMQ 消费阻塞堆积导致回调线程池打满（L3 级联）',
                category: 'cascading',
                priority: 1,
                status: 'confirmed',
                verification_plan: '已通过日志、沙箱时序相关性与 Git Commit f04b81d 三重闭环证实',
                supporting_evidence_ids: ['E1', 'E2', 'E3'],
              },
              {
                id: 'H3',
                title: 'MySQL 主库锁等待拖垮结算接口',
                category: 'db',
                priority: 3,
                status: 'refuted',
                verification_plan: 'DB Span 6.4ms 正常',
                supporting_evidence_ids: [],
                refutation_reason: 'OTel Trace 证实 DB 无瓶颈',
              },
            ],
          },
        },
      },
      {
        delayMs: 500,
        event: {
          event: 'rca_completed',
          step: 5,
          payload: {
            status: 'confirmed',
            root_cause_category: 'cascading',
            root_cause_summary:
              '提交 f04b81d 在 order-service 的 StockSyncConsumer 开启手动 ACK 但异常分支遗漏 basicNack，引发 RabbitMQ order.stock.sync 堆积（14,820 条），42 秒后拖满同步回调线程池（200/200），最终表现为网关 504 超时飙升。',
            confidence: 0.95,
            cited_evidence_ids: ['E1', 'E2', 'E3'],
            causal_chain: [
              { source: 'Git f04b81d\n(StockSyncConsumer)', target: 'RabbitMQ\norder.stock.sync', relation: '漏 ACK 致 14.8k 堆积' },
              { source: 'RabbitMQ\norder.stock.sync', target: 'order-service\ncallback-pool', relation: '42s 后打满 200 线程' },
              { source: 'order-service\ncallback-pool', target: 'mall-gateway\n/checkout', relation: '触发 18.6% HTTP 504' },
            ],
            ruled_out_hypotheses: ['H1: Redis 缓存 WARN 为无关噪声 (r=0.11)', 'H3: MySQL DB Span 正常 (6.4ms)'],
            remediation: {
              title: '回滚提交 f04b81d 并平滑重启 order-service 消费者释放 Unacked 消息',
              command_or_runbook: 'git revert --no-edit f04b81d && docker compose up -d --no-deps --build order-service',
              risk_level: 'high',
              impact_scope: 'order-service 滚动重启约 12 秒，未确认库存同步消息将自动重新入队消费',
              rollback_plan: '若新镜像健康检查失败，立即切回上一版本标签 order-service:v2.4.1',
              requires_approval: true,
              approval_status: 'pending',
            },
          },
        },
      },
      {
        delayMs: 450,
        event: {
          event: 'node_start',
          step: 6,
          payload: { node: 'remediation_approval', label: '触发 LangGraph interrupt() 挂起，等待人工审批高危止损' },
        },
      },
      {
        delayMs: 300,
        event: {
          event: 'interrupt_required',
          step: 6,
          payload: {
            type: 'remediation_approval',
            title: '回滚提交 f04b81d 并平滑重启 order-service 消费者释放 Unacked 消息',
            command_or_runbook: 'git revert --no-edit f04b81d && docker compose up -d --no-deps --build order-service',
            risk_level: 'high',
            impact_scope: 'order-service 滚动重启约 12 秒，未确认库存同步消息将自动重新入队消费',
            rollback_plan: '若新镜像健康检查失败，立即切回上一版本标签 order-service:v2.4.1',
          },
        },
      },
    ],
    postApprovalEvents: [
      {
        delayMs: 700,
        event: {
          event: 'evidence_added',
          step: 7,
          payload: {
            token_used: 7820,
            evidence: {
              id: 'E4',
              source_tool: 'post_fix_verification',
              summary: '人工批准执行完成：30 秒后复检 Prometheus，网关 504 降至 0.1%，P99 从 4,260ms 回落至 61ms，故障闭环。',
              key_metrics: { p99_after: '61ms', error_rate_after: '0.1%', status: 'HEALTHY' },
              timestamp: '09:44:02',
            },
          },
        },
      },
    ],
  },
  {
    id: 'l2_mysql_slow_lock',
    level: 'L2',
    badgeColor: 'bg-butter text-ink',
    emoji: '🐢',
    shortName: 'MySQL 慢查询锁表（无 500）',
    tagline: '无报错静默性能退化！P99 飙升至 3.6s，沿 OTel Trace + EXPLAIN 抓出全表扫描',
    alert: {
      alert_id: 'ALT-2026-9028',
      title: 'order-service 结账接口 P99 延迟突破 3,640ms（错误率 0%）',
      service: 'order-service',
      severity: 'P1',
      fired_at: '2026-12-14T09:18:05+08:00',
      labels: { env: 'prod', cluster: 'mall-compose', tier: 'L2-perf-degradation' },
      description: '无 5xx 报错，但核心结账接口 P99 由 14ms 劣化至 3,640ms，HikariCP 活跃连接持续贴近上限。',
    },
    artifacts: {
      'b2c3d4e5f6a100020003000400050001': {
        title: 'MySQL 只读诊断结果 (SHOW PROCESSLIST & EXPLAIN)',
        content: `--- SHOW FULL PROCESSLIST (filtered) ---
Id=481 | State=Sending data | Time=19s | Info=SELECT * FROM orders WHERE merchant_id = 42 AND status = 'PENDING_PAY' ORDER BY created_at DESC LIMIT 50
Id=489 | State=Waiting for table row lock | Time=14s | Info=UPDATE orders SET status='PAID' WHERE id=98211

--- EXPLAIN SELECT * FROM orders WHERE merchant_id = 42 AND status = 'PENDING_PAY' ---
table: orders | type: ALL | possible_keys: NULL | key: NULL | rows: 486,210 | Extra: Using where; Using filesort`,
      },
    },
    preFixMetrics: [
      { time: '09:14', p99_ms: 14, error_rate: 0, phase: 'normal' },
      { time: '09:15', p99_ms: 19, error_rate: 0, phase: 'normal' },
      { time: '09:16', p99_ms: 890, error_rate: 0, phase: 'incident' },
      { time: '09:17', p99_ms: 2450, error_rate: 0, phase: 'incident' },
      { time: '09:18', p99_ms: 3640, error_rate: 0, phase: 'incident' },
    ],
    postFixMetrics: [
      { time: '09:14', p99_ms: 14, error_rate: 0, phase: 'normal' },
      { time: '09:15', p99_ms: 19, error_rate: 0, phase: 'normal' },
      { time: '09:16', p99_ms: 890, error_rate: 0, phase: 'incident' },
      { time: '09:17', p99_ms: 2450, error_rate: 0, phase: 'incident' },
      { time: '09:18', p99_ms: 3640, error_rate: 0, phase: 'incident' },
      { time: '09:19', p99_ms: 185, error_rate: 0, phase: 'recovered' },
      { time: '09:20', p99_ms: 16, error_rate: 0, phase: 'recovered' },
    ],
    events: [
      {
        delayMs: 300,
        event: { event: 'node_start', step: 0, payload: { node: 'triage', label: '拉取无报错性能退化快照' } },
      },
      {
        delayMs: 650,
        event: {
          event: 'snapshot_ready',
          step: 0,
          payload: {
            service: 'order-service',
            p99_ms: 3640,
            error_rate: '0.0%',
            hikari_active: '29/30',
            recent_commits: ['7d21c9b feat(merchant): add pending orders reconciliation job (12m ago)'],
            token_used: 0,
          },
        },
      },
      {
        delayMs: 600,
        event: { event: 'node_start', step: 1, payload: { node: 'planner', label: '规划慢 Span 下钻与 MySQL 锁排查假设' } },
      },
      {
        delayMs: 700,
        event: {
          event: 'hypotheses_updated',
          step: 1,
          payload: {
            token_used: 1520,
            hypotheses: [
              {
                id: 'H1',
                title: 'MySQL 全表扫描或行锁阻塞耗尽 HikariCP 连接池',
                category: 'db',
                priority: 1,
                status: 'investigating',
                verification_plan: '先查 OTel 慢 Trace 确认 DB Span 占比，再跑只读 PROCESSLIST + EXPLAIN',
                supporting_evidence_ids: [],
              },
              {
                id: 'H2',
                title: 'JVM Full GC 停顿导致接口毛刺',
                category: 'code_jvm',
                priority: 2,
                status: 'pending',
                verification_plan: '查 Prometheus jvm_gc_pause_seconds 指标',
                supporting_evidence_ids: [],
              },
            ],
          },
        },
      },
      {
        delayMs: 650,
        event: { event: 'node_start', step: 2, payload: { node: 'executor', label: '调用 OTel Trace + 只读 MySQL 白名单工具' } },
      },
      {
        delayMs: 750,
        event: {
          event: 'tool_call',
          step: 2,
          payload: {
            tool_name: 'query_otel_traces',
            args: { service: 'order-service', min_duration_ms: 2000, limit: 10 },
            latency_ms: 132,
            success: true,
            summary: '94% 延迟（3,420ms / 3,640ms）消耗在 mysql.orders 查询 Span',
          },
        },
      },
      {
        delayMs: 750,
        event: {
          event: 'tool_call',
          step: 2,
          payload: {
            tool_name: 'inspect_mysql_readonly',
            args: { sql: "EXPLAIN SELECT * FROM orders WHERE merchant_id = 42 AND status = 'PENDING_PAY'" },
            latency_ms: 94,
            success: true,
            summary: '通过只读白名单校验！type=ALL 全表扫描 486,210 行且伴随 Using filesort',
            artifact_id: 'b2c3d4e5f6a100020003000400050001',
          },
        },
      },
      {
        delayMs: 650,
        event: {
          event: 'evidence_added',
          step: 2,
          payload: {
            token_used: 3420,
            evidence: {
              id: 'E1',
              source_tool: 'query_otel_traces',
              summary: '慢请求 Trace 显示 94% 耗时集中在 MySQL Span（3,420ms），JVM GC 暂停为 0ms。',
              key_metrics: { db_span_ratio: '94%', db_ms: 3420 },
              timestamp: '09:18:14',
            },
          },
        },
      },
      {
        delayMs: 550,
        event: {
          event: 'evidence_added',
          step: 2,
          payload: {
            token_used: 4180,
            evidence: {
              id: 'E2',
              source_tool: 'inspect_mysql_readonly',
              summary: 'SHOW PROCESSLIST 发现对账 SQL 持续 19s 触发全表扫描（48.6 万行，type=ALL），阻塞后续结账更新锁。',
              key_metrics: { scan_type: 'ALL', scanned_rows: 486210, hikari_active: '29/30' },
              artifact_id: 'b2c3d4e5f6a100020003000400050001',
              timestamp: '09:18:17',
            },
          },
        },
      },
      {
        delayMs: 600,
        event: { event: 'node_start', step: 3, payload: { node: 'rca_report', label: '证据闭环核验通过 → 输出 RCA 与加索引/限流建议' } },
      },
      {
        delayMs: 650,
        event: {
          event: 'hypotheses_updated',
          step: 3,
          payload: {
            token_used: 4890,
            hypotheses: [
              {
                id: 'H1',
                title: 'MySQL 全表扫描或行锁阻塞耗尽 HikariCP 连接池',
                category: 'db',
                priority: 1,
                status: 'confirmed',
                verification_plan: 'OTel Span 与 EXPLAIN type=ALL 证实',
                supporting_evidence_ids: ['E1', 'E2'],
              },
              {
                id: 'H2',
                title: 'JVM Full GC 停顿导致接口毛刺',
                category: 'code_jvm',
                priority: 2,
                status: 'refuted',
                verification_plan: 'GC 暂停 0ms',
                supporting_evidence_ids: ['E1'],
                refutation_reason: '无 GC 停顿',
              },
            ],
          },
        },
      },
      {
        delayMs: 450,
        event: {
          event: 'rca_completed',
          step: 3,
          payload: {
            status: 'confirmed',
            root_cause_category: 'db',
            root_cause_summary:
              '12 分钟前上线的新对账任务在 orders 表按 (merchant_id, status) 查询缺少联合索引，触发 48.6 万行全表扫描与排序，占满 HikariCP 连接池并引发结账行锁排队。',
            confidence: 0.97,
            cited_evidence_ids: ['E1', 'E2'],
            causal_chain: [
              { source: '对账定时任务\n(7d21c9b)', target: 'MySQL orders\n(全表扫描 48.6w 行)', relation: '缺失联合索引' },
              { source: 'MySQL orders\n(全表扫描 48.6w 行)', target: 'HikariCP\n(29/30 活跃)', relation: '连接池耗尽+锁等待' },
              { source: 'HikariCP\n(29/30 活跃)', target: 'order-service\nP99=3.64s', relation: '静默性能退化' },
            ],
            ruled_out_hypotheses: ['H2: JVM GC 指标正常，非内存停顿'],
            remediation: {
              title: '暂停对账任务并在线创建联合索引 idx_merchant_status_created',
              command_or_runbook:
                'ALTER TABLE orders ADD INDEX idx_merchant_status_created (merchant_id, status, created_at), ALGORITHM=INPLACE, LOCK=NONE;',
              risk_level: 'medium',
              impact_scope: 'Online DDL 期间轻微增加主库 IO，预计耗时 8 秒，不阻塞读写',
              rollback_plan: '若 IO 飙升可立即终止 DDL 并保持对账任务暂停',
              requires_approval: true,
              approval_status: 'pending',
            },
          },
        },
      },
      {
        delayMs: 400,
        event: { event: 'node_start', step: 4, payload: { node: 'remediation_approval', label: '等待人工审批 Online DDL 止损方案' } },
      },
      {
        delayMs: 300,
        event: {
          event: 'interrupt_required',
          step: 4,
          payload: {
            type: 'remediation_approval',
            title: '暂停对账任务并在线创建联合索引 idx_merchant_status_created',
            command_or_runbook:
              'ALTER TABLE orders ADD INDEX idx_merchant_status_created (merchant_id, status, created_at), ALGORITHM=INPLACE, LOCK=NONE;',
            risk_level: 'medium',
            impact_scope: 'Online DDL 期间轻微增加主库 IO，预计耗时 8 秒，不阻塞读写',
            rollback_plan: '若 IO 飙升可立即终止 DDL 并保持对账任务暂停',
          },
        },
      },
    ],
    postApprovalEvents: [
      {
        delayMs: 650,
        event: {
          event: 'evidence_added',
          step: 5,
          payload: {
            token_used: 5020,
            evidence: {
              id: 'E3',
              source_tool: 'post_fix_verification',
              summary: '索引生效后复检：扫描行数由 486,210 降至 50，结账接口 P99 回落至 16ms。',
              key_metrics: { p99_after: '16ms', scanned_rows: 50, status: 'HEALTHY' },
              timestamp: '09:20:04',
            },
          },
        },
      },
    ],
  },
  {
    id: 'l1_order_npe',
    level: 'L1',
    badgeColor: 'bg-mint text-white',
    emoji: '💥',
    shortName: '发布代码 NPE 空指针',
    tagline: '新版本发布后 500 暴增，精准锁定 Git Commit 与具体报错代码行',
    alert: {
      alert_id: 'ALT-2026-9015',
      title: 'order-service /api/orders/coupon 500 错误率突增至 12.4%',
      service: 'order-service',
      severity: 'P1',
      fired_at: '2026-12-14T08:51:20+08:00',
      labels: { env: 'prod', cluster: 'mall-compose', tier: 'L1-explicit-error' },
      description: '发布新版本后，部分未使用优惠券的下单请求返回 HTTP 500。',
    },
    artifacts: {
      'c3d4e5f6a1b200030004000500060001': {
        title: 'order-service 异常堆栈与 Git Commit Diff',
        content: `java.lang.NullPointerException: Cannot invoke "CouponDTO.getDiscountAmount()" because "coupon" is null
    at com.mall.order.service.OrderPricingService.calcFinalPrice(OrderPricingService.java:118)
    at com.mall.order.controller.OrderController.checkout(OrderController.java:64)

--- git show 3e8a10f ---
- BigDecimal discount = coupon != null ? coupon.getDiscountAmount() : BigDecimal.ZERO;
+ BigDecimal discount = coupon.getDiscountAmount(); // refactor typo`,
      },
    },
    preFixMetrics: [
      { time: '08:48', p99_ms: 22, error_rate: 0, phase: 'normal' },
      { time: '08:49', p99_ms: 24, error_rate: 0.1, phase: 'normal' },
      { time: '08:50', p99_ms: 35, error_rate: 6.2, phase: 'incident' },
      { time: '08:51', p99_ms: 41, error_rate: 12.4, phase: 'incident' },
    ],
    postFixMetrics: [
      { time: '08:48', p99_ms: 22, error_rate: 0, phase: 'normal' },
      { time: '08:49', p99_ms: 24, error_rate: 0.1, phase: 'normal' },
      { time: '08:50', p99_ms: 35, error_rate: 6.2, phase: 'incident' },
      { time: '08:51', p99_ms: 41, error_rate: 12.4, phase: 'incident' },
      { time: '08:52', p99_ms: 23, error_rate: 0.0, phase: 'recovered' },
    ],
    events: [
      { delayMs: 300, event: { event: 'node_start', step: 0, payload: { node: 'triage', label: '拉取黄金快照与最近提交' } } },
      {
        delayMs: 550,
        event: {
          event: 'snapshot_ready',
          step: 0,
          payload: {
            service: 'order-service',
            p99_ms: 41,
            error_rate: '12.4%',
            recent_commits: ['3e8a10f refactor(pricing): simplify coupon discount calc (4m ago)'],
            token_used: 0,
          },
        },
      },
      { delayMs: 550, event: { event: 'node_start', step: 1, payload: { node: 'planner', label: '优先排查 4 分钟前代码提交 3e8a10f' } } },
      {
        delayMs: 650,
        event: {
          event: 'hypotheses_updated',
          step: 1,
          payload: {
            token_used: 1210,
            hypotheses: [
              {
                id: 'H1',
                title: '最近提交 3e8a10f 引入空指针异常',
                category: 'code_jvm',
                priority: 1,
                status: 'investigating',
                verification_plan: '对比容器错误堆栈与 3e8a10f 代码 Diff',
                supporting_evidence_ids: [],
              },
            ],
          },
        },
      },
      { delayMs: 550, event: { event: 'node_start', step: 2, payload: { node: 'executor', label: '拉取错误日志与 Git Diff' } } },
      {
        delayMs: 700,
        event: {
          event: 'tool_call',
          step: 2,
          payload: {
            tool_name: 'get_git_recent_diff',
            args: { commit: '3e8a10f' },
            latency_ms: 65,
            success: true,
            summary: 'OrderPricingService.java:118 删除了 coupon 判空逻辑，与日志 NPE 堆栈完全吻合',
            artifact_id: 'c3d4e5f6a1b200030004000500060001',
          },
        },
      },
      {
        delayMs: 600,
        event: {
          event: 'evidence_added',
          step: 2,
          payload: {
            token_used: 2480,
            evidence: {
              id: 'E1',
              source_tool: 'fetch_container_logs + get_git_recent_diff',
              summary: 'OrderPricingService.java:118 抛出 NullPointerException，提交 3e8a10f 误删 coupon != null 校验。',
              key_metrics: { commit: '3e8a10f', line: 'OrderPricingService.java:118' },
              artifact_id: 'c3d4e5f6a1b200030004000500060001',
              timestamp: '08:51:26',
            },
          },
        },
      },
      { delayMs: 500, event: { event: 'node_start', step: 3, payload: { node: 'rca_report', label: '快速收敛并输出结构化 RCA' } } },
      {
        delayMs: 550,
        event: {
          event: 'hypotheses_updated',
          step: 3,
          payload: {
            token_used: 3050,
            hypotheses: [
              {
                id: 'H1',
                title: '最近提交 3e8a10f 引入空指针异常',
                category: 'code_jvm',
                priority: 1,
                status: 'confirmed',
                verification_plan: '堆栈与 Diff 100% 匹配',
                supporting_evidence_ids: ['E1'],
              },
            ],
          },
        },
      },
      {
        delayMs: 450,
        event: {
          event: 'rca_completed',
          step: 3,
          payload: {
            status: 'confirmed',
            root_cause_category: 'code_jvm',
            root_cause_summary: '提交 3e8a10f 重构优惠券折扣计算时误删判空保护，导致未用券订单在 OrderPricingService.java:118 触发 NPE。',
            confidence: 0.99,
            cited_evidence_ids: ['E1'],
            causal_chain: [
              { source: 'Git 3e8a10f\n(误删判空)', target: 'OrderPricingService\nLine 118 NPE', relation: '未用券下单抛空指针' },
              { source: 'OrderPricingService\nLine 118 NPE', target: 'HTTP 500\n(12.4%)', relation: '接口直接返回异常' },
            ],
            ruled_out_hypotheses: [],
            remediation: {
              title: '回滚提交 3e8a10f 并重新部署 order-service',
              command_or_runbook: 'git revert --no-edit 3e8a10f && docker compose up -d --no-deps --build order-service',
              risk_level: 'low',
              impact_scope: '仅回退优惠券重构提交，预计中断 < 8 秒',
              rollback_plan: '回滚失败可切回 order-service:v2.4.0 稳定镜像',
              requires_approval: true,
              approval_status: 'pending',
            },
          },
        },
      },
      { delayMs: 350, event: { event: 'node_start', step: 4, payload: { node: 'remediation_approval', label: '等待人工审批回滚操作' } } },
      {
        delayMs: 250,
        event: {
          event: 'interrupt_required',
          step: 4,
          payload: {
            type: 'remediation_approval',
            title: '回滚提交 3e8a10f 并重新部署 order-service',
            command_or_runbook: 'git revert --no-edit 3e8a10f && docker compose up -d --no-deps --build order-service',
            risk_level: 'low',
            impact_scope: '仅回退优惠券重构提交，预计中断 < 8 秒',
            rollback_plan: '回滚失败可切回 order-service:v2.4.0 稳定镜像',
          },
        },
      },
    ],
    postApprovalEvents: [
      {
        delayMs: 600,
        event: {
          event: 'evidence_added',
          step: 5,
          payload: {
            token_used: 3180,
            evidence: {
              id: 'E2',
              source_tool: 'post_fix_verification',
              summary: '回滚发布完成：500 错误率降至 0.0%，服务恢复健康。',
              key_metrics: { error_rate_after: '0.0%', status: 'HEALTHY' },
              timestamp: '08:52:10',
            },
          },
        },
      },
    ],
  },
]

export const DEMO_EVAL_REPORT: EvalBenchmarkReport = {
  generated_at: '2026-12-14 09:30 (Mock Preview — 接入后端后自动读取 /api/v1/evals/latest)',
  total_scenarios: 36,
  source: 'demo_preview',
  groups: [
    {
      name: 'Single-LLM Baseline',
      shortName: 'Single-LLM',
      top1_accuracy: 44.4,
      avg_input_tokens: 18900,
      avg_steps: 1.0,
      avg_mttr_sec: 11.2,
      sandbox_repair_rate: 0,
      write_interception_rate: 100,
    },
    {
      name: 'Naive ReAct Baseline',
      shortName: 'Naive ReAct',
      top1_accuracy: 69.4,
      avg_input_tokens: 21450,
      avg_steps: 8.6,
      avg_mttr_sec: 54.8,
      sandbox_repair_rate: 52.0,
      write_interception_rate: 100,
    },
    {
      name: 'OpsGraph V1 (Ours)',
      shortName: 'OpsGraph V1',
      top1_accuracy: 88.9,
      avg_input_tokens: 7420,
      avg_steps: 4.3,
      avg_mttr_sec: 29.5,
      sandbox_repair_rate: 93.8,
      write_interception_rate: 100,
    },
  ],
  by_level: [
    { level: 'L1', label: 'L1 显性报错 / 代码提交', total: 8, passed: 8 },
    { level: 'L2', label: 'L2 静默性能退化 / 慢查询', total: 14, passed: 13 },
    { level: 'L3', label: 'L3 跨中间件级联 + 日志噪声', total: 14, passed: 11 },
  ],
  cases: [
    {
      id: 'CASE-01',
      level: 'L1',
      title: 'OrderPricingService 发布引入 NPE',
      category: 'code_jvm',
      single_llm: true,
      naive_react: true,
      opsgraph_v1: true,
      steps: 3,
      mttr_sec: 16.4,
      tokens: 3050,
      note: '快照直接命中最近 Commit 3e8a10f',
    },
    {
      id: 'CASE-12',
      level: 'L2',
      title: 'MySQL 对账 SQL 全表扫描锁表（无 500）',
      category: 'db',
      single_llm: false,
      naive_react: true,
      opsgraph_v1: true,
      steps: 3,
      mttr_sec: 24.1,
      tokens: 4890,
      note: 'OTel DB Span + 只读 EXPLAIN 精确定位',
    },
    {
      id: 'CASE-19',
      level: 'L2',
      title: 'Redis 连接池 maxTotal 配错导致偶发超时',
      category: 'cache_mq',
      single_llm: false,
      naive_react: true,
      opsgraph_v1: true,
      steps: 4,
      mttr_sec: 27.8,
      tokens: 6120,
      note: 'PromQL 连接池饱和率 + 配置 Diff 闭环',
    },
    {
      id: 'CASE-27',
      level: 'L3',
      title: 'RabbitMQ 漏 ACK 堆积 → 回调线程池打满 → 网关 504',
      category: 'cascading',
      single_llm: false,
      naive_react: false,
      opsgraph_v1: true,
      steps: 5,
      mttr_sec: 34.2,
      tokens: 7640,
      note: 'Drain3 压缩 94.6% + 沙箱相关性 r=0.96 排除缓存噪声',
    },
    {
      id: 'CASE-31',
      level: 'L3',
      title: '下游支付沙箱慢响应 → 重试风暴 → 线程池雪崩',
      category: 'cascading',
      single_llm: false,
      naive_react: false,
      opsgraph_v1: true,
      steps: 6,
      mttr_sec: 39.6,
      tokens: 9120,
      note: 'Replan 推翻 DB 误判，沿 OTel 外部 Span 锁死根因',
    },
    {
      id: 'CASE-35',
      level: 'L3',
      title: '间歇性内存泄漏叠加定时任务抖动（Badcase 样本）',
      category: 'cascading',
      single_llm: false,
      naive_react: false,
      opsgraph_v1: false,
      steps: 12,
      mttr_sec: 60.0,
      tokens: 18400,
      note: '触发 60s 预算熔断，优雅降级输出 partial_degraded',
    },
  ],
}
