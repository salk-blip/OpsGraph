import { useCallback, useEffect, useRef, useState } from 'react'
import { DEMO_SCENARIOS } from '@/data/mockScenarios'
import {
  AgentDelegationPayload,
  AlertPayload,
  EvidenceItem,
  GraphMode,
  GraphNodeId,
  Hypothesis,
  IncidentFingerprint,
  IncidentSessionState,
  InterruptPayload,
  PatchProposal,
  PostFixVerification,
  RCAReport,
  SSEEvent,
  StormIngestResult,
  ToolCallPayload,
  TopologyAnalysis,
  TraceSummaryPayload,
} from '@/types/sse'

export type ConnectionMode = 'demo' | 'backend'

const INITIAL_STATE: IncidentSessionState = {
  threadId: null,
  scenarioId: null,
  alert: null,
  mood: 'idle',
  activeNode: null,
  completedNodes: [],
  stepCount: 0,
  maxSteps: 12,
  tokenUsed: 0,
  tokenBudget: 24000,
  elapsedSec: 0,
  drainReduction: null,
  snapshot: null,
  hypotheses: [],
  evidences: [],
  timeline: [],
  pendingInterrupt: null,
  approvalResult: null,
  rcaReport: null,
  recalledMemories: [],
  postFixVerification: null,
  traceSummary: null,
  topology: null,
  delegations: [],
  patchProposal: null,
  stormSummary: null,
  metricsSeries: [],
  errorMessage: null,
}

function formatEventTime(ts: string): string {
  if (/^\d{2}:\d{2}:\d{2}$/.test(ts)) return ts
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ts
  return d.toLocaleTimeString('zh-CN', { hour12: false })
}

function makeEntryTitle(ev: SSEEvent): { title: string; subtitle?: string; node?: GraphNodeId } {
  const p = ev.payload as Record<string, unknown>
  switch (ev.event) {
    case 'node_start':
      return {
        node: p.node as GraphNodeId,
        title: (p.label as string) || `进入节点 ${String(p.node ?? '')}`,
      }
    case 'snapshot_ready':
      return {
        node: 'triage',
        title: '黄金 3 分钟快照已就绪',
        subtitle: `服务 ${String(p.service ?? '')} · P99 ${String(p.p99_ms ?? '-')}ms · 错误率 ${String(p.error_rate ?? '-')}`,
      }
    case 'hypotheses_updated': {
      const hyps = (p.hypotheses as Hypothesis[]) || []
      const confirmed = hyps.find((h) => h.status === 'confirmed')
      const refuted = hyps.filter((h) => h.status === 'refuted').length
      return {
        node: 'planner',
        title: confirmed ? `假设 ${confirmed.id} 已获证实` : `假设板更新（共 ${hyps.length} 条，已证伪 ${refuted} 条）`,
      }
    }
    case 'tool_call': {
      const tc = p as unknown as ToolCallPayload
      return {
        node: 'executor',
        title: `调用工具 ${tc.tool_name}`,
        subtitle: tc.summary || `${tc.latency_ms}ms`,
      }
    }
    case 'evidence_added': {
      const e = p.evidence as EvidenceItem | undefined
      return {
        node: 'compactor',
        title: e ? `沉淀证据 [${e.id}] · ${e.source_tool}` : '沉淀结构化证据',
        subtitle: e?.summary,
      }
    }
    case 'rca_completed': {
      const rca = p as unknown as RCAReport
      return {
        node: 'rca_report',
        title: rca.status === 'confirmed' ? '生成结构化根因报告 (RCA)' : '触发预算熔断 · 输出优雅降级报告',
        subtitle: `置信度 ${Math.round((rca.confidence ?? 0) * 100)}% · 引用 ${rca.cited_evidence_ids?.join(', ') || '无'}`,
      }
    }
    case 'interrupt_required':
      return {
        node: 'remediation_approval',
        title: 'LangGraph interrupt() 挂起 · 等待人工审批止损',
        subtitle: String(p.title ?? ''),
      }
    case 'memory_recalled': {
      const count = Number(p.count ?? (Array.isArray(p.matches) ? p.matches.length : 0))
      return {
        node: 'triage',
        title: `命中 ${count} 条历史故障指纹记忆 (Episodic Memory)`,
        subtitle: '已作为高优先验假设注入 Planner（仍强制执行只读工具验证）',
      }
    }
    case 'post_fix_verified': {
      const pf = p as unknown as PostFixVerification
      return {
        node: 'post_fix_verify',
        title: pf.status === 'recovered' ? 'Post-fix 健康复检通过 · 服务已恢复' : 'Post-fix 复检未恢复 · 触发二次排查',
        subtitle: pf.summary,
      }
    }
    case 'trace_summary': {
      const tr = p as unknown as TraceSummaryPayload
      return {
        title: `Trace 可观测汇总 (${tr.langfuse_enabled ? 'Langfuse 已上报' : '本地 SQLite 落库'})`,
        subtitle: `Fast ${tr.fast_tokens.toLocaleString()} tok · Reasoning ${tr.reasoning_tokens.toLocaleString()} tok · $${tr.total_cost_usd.toFixed(4)}`,
      }
    }
    case 'topology_analyzed': {
      const topo = p as unknown as TopologyAnalysis
      return {
        node: 'triage',
        title: `OTel 确定性拓扑分析完成（嫌疑源头：${topo.suspect_roots?.[0] ?? '未知'}）`,
        subtitle: topo.summary || `${topo.nodes?.length ?? 0} 个服务节点 · ${topo.edges?.length ?? 0} 条调用边`,
      }
    }
    case 'agent_delegated': {
      const del = p as unknown as AgentDelegationPayload
      return {
        node: 'supervisor',
        title: `Supervisor 派单给 ${del.specialist}`,
        subtitle: `${del.reason}（权限白名单：${del.allowed_tools?.join(', ')}）`,
      }
    }
    case 'patch_proposed': {
      const patch = p as unknown as PatchProposal
      return {
        node: 'code_fix_agent',
        title: `CodeFix 专家产出只读补丁草案 · ${patch.target_file}`,
        subtitle: patch.summary,
      }
    }
    case 'error':
      return {
        title: '执行异常',
        subtitle: String(p.message ?? '未知错误'),
      }
  }
}

export function useIncidentStream(mode: ConnectionMode, graphMode: GraphMode) {
  const [state, setState] = useState<IncidentSessionState>(INITIAL_STATE)
  const [history, setHistory] = useState<AlertPayload[]>(DEMO_SCENARIOS.map((s) => s.alert))
  const [demoMemoryPool, setDemoMemoryPool] = useState<Record<string, IncidentFingerprint>>({})
  const timersRef = useRef<number[]>([])
  const tickRef = useRef<number | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  const clearTimers = useCallback(() => {
    timersRef.current.forEach((id) => window.clearTimeout(id))
    timersRef.current = []
    if (tickRef.current !== null) {
      window.clearInterval(tickRef.current)
      tickRef.current = null
    }
    if (abortRef.current) {
      abortRef.current.abort()
      abortRef.current = null
    }
  }, [])

  useEffect(() => clearTimers, [clearTimers])

  const startClock = useCallback(() => {
    if (tickRef.current !== null) window.clearInterval(tickRef.current)
    const startedAt = Date.now()
    tickRef.current = window.setInterval(() => {
      setState((prev) => {
        if (prev.mood !== 'investigating') return prev
        return { ...prev, elapsedSec: Number(((Date.now() - startedAt) / 1000).toFixed(1)) }
      })
    }, 200)
  }, [])

  const applyEvent = useCallback((ev: SSEEvent) => {
    setState((prev) => {
      const meta = makeEntryTitle(ev)
      const p = ev.payload as Record<string, unknown>
      const next: IncidentSessionState = {
        ...prev,
        threadId: ev.thread_id || prev.threadId,
        stepCount: Math.max(prev.stepCount, ev.step),
        tokenUsed: typeof p.token_used === 'number' ? p.token_used : prev.tokenUsed,
        timeline: [
          ...prev.timeline,
          {
            id: `${ev.event}-${ev.step}-${prev.timeline.length}`,
            event: ev.event,
            step: ev.step,
            ts: formatEventTime(ev.ts),
            node: meta.node,
            title: meta.title,
            subtitle: meta.subtitle,
            payload: p,
          },
        ],
      }

      if (ev.event === 'node_start') {
        const node = p.node as GraphNodeId
        if (prev.activeNode && prev.activeNode !== node && !prev.completedNodes.includes(prev.activeNode)) {
          next.completedNodes = [...prev.completedNodes, prev.activeNode]
        }
        next.activeNode = node
      } else if (ev.event === 'snapshot_ready') {
        next.snapshot = p
      } else if (ev.event === 'hypotheses_updated') {
        next.hypotheses = (p.hypotheses as Hypothesis[]) || prev.hypotheses
      } else if (ev.event === 'tool_call') {
        const tc = p as unknown as ToolCallPayload
        if (tc.drain_stats?.reduction) {
          next.drainReduction = tc.drain_stats.reduction
        }
      } else if (ev.event === 'evidence_added') {
        const item = p.evidence as EvidenceItem | undefined
        if (item && !prev.evidences.some((e) => e.id === item.id)) {
          next.evidences = [...prev.evidences, item]
        }
      } else if (ev.event === 'rca_completed') {
        next.rcaReport = p as unknown as RCAReport
        if (!next.completedNodes.includes('rca_report')) {
          next.completedNodes = [...next.completedNodes, 'rca_report']
        }
        if (!next.rcaReport.remediation?.requires_approval) {
          next.mood = 'resolved'
        }
      } else if (ev.event === 'interrupt_required') {
        next.pendingInterrupt = p as unknown as InterruptPayload
        next.mood = 'waiting_approval'
      } else if (ev.event === 'memory_recalled') {
        const matches = (p.matches as IncidentFingerprint[]) || []
        next.recalledMemories = matches
      } else if (ev.event === 'post_fix_verified') {
        const pf = p as unknown as PostFixVerification
        next.postFixVerification = pf
        if (!next.completedNodes.includes('post_fix_verify')) {
          next.completedNodes = [...next.completedNodes, 'post_fix_verify']
        }
        if (pf.status === 'recovered' && !next.completedNodes.includes('memory_commit')) {
          next.completedNodes = [...next.completedNodes, 'memory_commit']
        }
        if (pf.status === 'unrecovered') {
          next.mood = 'investigating'
          next.rcaReport = null
        }
      } else if (ev.event === 'trace_summary') {
        next.traceSummary = p as unknown as TraceSummaryPayload
      } else if (ev.event === 'topology_analyzed') {
        next.topology = p as unknown as TopologyAnalysis
      } else if (ev.event === 'agent_delegated') {
        const del = p as unknown as AgentDelegationPayload
        next.delegations = [...prev.delegations, del]
      } else if (ev.event === 'patch_proposed') {
        next.patchProposal = p as unknown as PatchProposal
      } else if (ev.event === 'error') {
        next.errorMessage = String(p.message ?? '后端流异常')
        next.mood = 'error'
      }

      return next
    })
  }, [])

  const streamBackendSSE = useCallback(
    async (url: string, body: unknown) => {
      const controller = new AbortController()
      abortRef.current = controller
      try {
        const res = await fetch(url, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
          body: JSON.stringify(body),
          signal: controller.signal,
        })
        if (!res.ok || !res.body) {
          throw new Error(`HTTP ${res.status}: 无法连接 FastAPI 后端，请确认服务已启动或切换“演示沙盘”模式`)
        }
        const reader = res.body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const frames = buffer.split('\n\n')
          buffer = frames.pop() ?? ''
          for (const frame of frames) {
            const dataLine = frame
              .split('\n')
              .filter((l) => l.startsWith('data:'))
              .map((l) => l.slice(5).trim())
              .join('')
            if (!dataLine) continue
            try {
              const parsed = JSON.parse(dataLine) as SSEEvent
              applyEvent(parsed)
            } catch {
              // ignore non-json keepalive
            }
          }
        }
      } catch (err) {
        if ((err as Error).name === 'AbortError') return
        applyEvent({
          event: 'error',
          thread_id: state.threadId || 'live',
          step: state.stepCount,
          ts: new Date().toISOString(),
          payload: { message: (err as Error).message },
        })
      }
    },
    [applyEvent, state.stepCount, state.threadId],
  )

  const triggerScenario = useCallback(
    (scenarioId: string, correlatedAlerts: AlertPayload[] = [], stormSummary: StormIngestResult | null = null) => {
      clearTimers()
      const scenario = DEMO_SCENARIOS.find((s) => s.id === scenarioId) ?? DEMO_SCENARIOS[0]
      const threadId = `inc-${Date.now().toString().slice(-6)}`

      setHistory((prev) => [scenario.alert, ...prev.filter((a) => a.alert_id !== scenario.alert.alert_id)])
      setState({
        ...INITIAL_STATE,
        threadId,
        scenarioId: scenario.id,
        alert: scenario.alert,
        mood: 'investigating',
        stormSummary,
        metricsSeries: scenario.preFixMetrics,
      })
      startClock()

      if (mode === 'backend') {
        void streamBackendSSE('/api/v1/incidents/analyze', {
          ...scenario.alert,
          thread_id: threadId,
          scenario_id: scenario.id,
          graph_mode: graphMode,
          correlated_alerts: correlatedAlerts,
        })
        return
      }

      const demoTopology: TopologyAnalysis =
        scenario.id === 'l3_mq_cascade_noise'
          ? {
              nodes: [
                { service: 'mall-gateway', error_rate: 0.186, p99_ms: 4260, blame_score: 0.21, role: 'victim' },
                { service: 'order-service', error_rate: 0.162, p99_ms: 3910, blame_score: 0.34, role: 'propagator' },
                { service: 'rabbitmq', error_rate: 0.42, p99_ms: 3100, blame_score: 0.89, role: 'suspect_root' },
              ],
              edges: [
                { source: 'mall-gateway', target: 'order-service', call_count: 1420, error_rate: 0.18, avg_latency_ms: 3920 },
                { source: 'order-service', target: 'rabbitmq', call_count: 984, error_rate: 0.41, avg_latency_ms: 2840 },
              ],
              suspect_roots: ['rabbitmq'],
              summary: '3 services, 2 dependencies · 上游根因游走锁定 rabbitmq',
            }
          : scenario.id === 'l2_mysql_slow_lock'
            ? {
                nodes: [
                  { service: 'order-service', error_rate: 0, p99_ms: 3640, blame_score: 0.24, role: 'victim' },
                  { service: 'mysql', error_rate: 0, p99_ms: 3420, blame_score: 0.91, role: 'suspect_root' },
                ],
                edges: [
                  { source: 'order-service', target: 'mysql', call_count: 640, error_rate: 0, avg_latency_ms: 3420 },
                ],
                suspect_roots: ['mysql'],
                summary: '2 services, 1 dependency · DB Span 占比 94%',
              }
            : {
                nodes: [
                  { service: 'mall-gateway', error_rate: 0.124, p99_ms: 41, blame_score: 0.18, role: 'victim' },
                  { service: 'order-service', error_rate: 0.124, p99_ms: 38, blame_score: 0.93, role: 'suspect_root' },
                ],
                edges: [
                  { source: 'mall-gateway', target: 'order-service', call_count: 520, error_rate: 0.124, avg_latency_ms: 38 },
                ],
                suspect_roots: ['order-service'],
                summary: '2 services, 1 dependency · order-service 自身异常抛出 500',
              }

      const v3InjectEvents: Array<{ delayMs: number; event: Omit<SSEEvent, 'thread_id' | 'ts'> }> = [
        { delayMs: 320, event: { event: 'topology_analyzed', step: 0, payload: demoTopology as unknown as Record<string, unknown> } },
      ]

      if (graphMode === 'multi_agent') {
        v3InjectEvents.push({
          delayMs: 420,
          event: {
            event: 'agent_delegated',
            step: 1,
            payload: {
              specialist: 'telemetry_agent',
              reason: '先由 Telemetry 专家拉取 Drain3 压缩日志与 OTel 慢链路',
              allowed_tools: ['fetch_container_logs', 'query_otel_traces', 'query_prometheus', 'run_python_sandbox'],
            },
          },
        })
        if (scenario.id === 'l1_order_npe') {
          v3InjectEvents.push(
            {
              delayMs: 480,
              event: {
                event: 'agent_delegated',
                step: 2,
                payload: {
                  specialist: 'code_fix_agent',
                  reason: '堆栈指向 OrderPricingService.java，派发 CodeFix 专家核对近期 Commit 并生成只读补丁草案',
                  allowed_tools: ['fetch_container_logs', 'get_git_recent_diff'],
                },
              },
            },
            {
              delayMs: 520,
              event: {
                event: 'patch_proposed',
                step: 2,
                payload: {
                  target_file: 'src/main/java/com/mall/order/service/OrderPricingService.java',
                  commit_sha: '3e8a10f9',
                  summary: '恢复 coupon 判空保护，防止未用券下单触发 NullPointerException（只读草案，未改动仓库）',
                  unified_diff:
                    '--- a/OrderPricingService.java\n+++ b/OrderPricingService.java\n@@ -118,1 +118,1 @@\n-BigDecimal discount = coupon.getDiscountAmount();\n+BigDecimal discount = coupon != null ? coupon.getDiscountAmount() : BigDecimal.ZERO;\n',
                  suggested_test: '提交有券与无券两笔测试订单，断言无 NPE 且金额计算准确。',
                  read_only_proposal: true,
                },
              },
            },
          )
        } else {
          v3InjectEvents.push({
            delayMs: 480,
            event: {
              event: 'agent_delegated',
              step: 3,
              payload: {
                specialist: 'data_infra_agent',
                reason:
                  scenario.id === 'l2_mysql_slow_lock'
                    ? '拓扑锁定 mysql，派发 DataInfra 专家执行只读 PROCESSLIST/EXPLAIN'
                    : '拓扑锁定 rabbitmq，派发 DataInfra 专家核查队列堆积与消费阻塞',
                allowed_tools: ['fetch_container_logs', 'inspect_mysql_readonly', 'query_prometheus'],
              },
            },
          })
        }
      }

      let accDelay = 0
      const recalled = demoMemoryPool[scenario.id]
      const baseEvents = recalled
        ? [
            scenario.events[0],
            scenario.events[1],
            ...v3InjectEvents,
            {
              delayMs: 450,
              event: {
                event: 'memory_recalled' as const,
                step: 0,
                payload: {
                  count: 1,
                  matches: [{ ...recalled, similarity_score: 0.94 }],
                },
              },
            },
            ...scenario.events.slice(-6),
          ]
        : [scenario.events[0], scenario.events[1], ...v3InjectEvents, ...scenario.events.slice(2)]

      baseEvents.forEach((step) => {
        accDelay += step.delayMs
        const id = window.setTimeout(() => {
          applyEvent({
            ...step.event,
            thread_id: threadId,
            ts: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
          })
        }, accDelay)
        timersRef.current.push(id)
      })
      const traceId = `tr-${threadId.replace('inc-', '')}v3`
      const traceTimer = window.setTimeout(() => {
        applyEvent({
          event: 'trace_summary',
          thread_id: threadId,
          step: recalled ? 2 : 5,
          ts: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
          payload: {
            trace_id: traceId,
            trace_url: null,
            fast_tokens: recalled ? 1240 : 2890,
            reasoning_tokens: recalled ? 1860 : 4750,
            total_cost_usd: recalled ? 0.0041 : 0.0108,
            langfuse_enabled: false,
          },
        })
      }, accDelay + 120)
      timersRef.current.push(traceTimer)
    },
    [applyEvent, clearTimers, demoMemoryPool, graphMode, mode, startClock, streamBackendSSE],
  )

  const triggerAlertStorm = useCallback(async () => {
    const baseTime = Date.now()
    const stormAlerts: AlertPayload[] = Array.from({ length: 12 }, (_, idx) => {
      const svc = idx < 5 ? 'mall-gateway' : idx < 9 ? 'order-service' : 'rabbitmq'
      return {
        alert_id: `STORM-${baseTime.toString().slice(-5)}-${idx + 1}`,
        title:
          svc === 'mall-gateway'
            ? `mall-gateway HTTP 504 暴增 (#${idx + 1})`
            : svc === 'order-service'
              ? `order-service callback-pool 线程池打满 (#${idx + 1})`
              : `rabbitmq order.stock.sync 队列积压 > 14k (#${idx + 1})`,
        service: svc,
        severity: svc === 'rabbitmq' ? 'P0' : 'P1',
        fired_at: new Date(baseTime + idx * 2500).toISOString(),
        labels: { env: 'prod', storm: 'true' },
        description: '60s 滑动窗内级联触发的风暴告警',
      }
    })

    if (mode === 'backend') {
      try {
        const res = await fetch('/api/v1/alerts/ingest', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ alerts: stormAlerts, scenario_id: 'l3_mq_cascade_noise' }),
        })
        if (res.ok) {
          const result = (await res.json()) as StormIngestResult
          const primaryGroup = result.groups[0]
          triggerScenario('l3_mq_cascade_noise', primaryGroup?.correlated_alerts ?? [], result)
          return
        }
      } catch {
        // fallback below if backend offline
      }
    }

    const mockStorm: StormIngestResult = {
      raw_count: 12,
      group_count: 1,
      noise_reduction_ratio: 11 / 12,
      groups: [
        {
          group_id: `grp-${baseTime.toString().slice(-6)}`,
          primary_alert: stormAlerts[9],
          correlated_alerts: stormAlerts.filter((_, i) => i !== 9),
          affected_services: ['mall-gateway', 'order-service', 'rabbitmq'],
          raw_alert_count: 12,
          noise_reduction_ratio: 11 / 12,
          created_at: stormAlerts[0].fired_at,
          window_expires_at: new Date(baseTime + 90_000).toISOString(),
        },
      ],
    }
    triggerScenario('l3_mq_cascade_noise', mockStorm.groups[0].correlated_alerts, mockStorm)
  }, [mode, triggerScenario])

  const submitApproval = useCallback(
    (approved: boolean, comment: string) => {
      if (!state.threadId || !state.pendingInterrupt) return
      const decidedAt = new Date().toLocaleTimeString('zh-CN', { hour12: false })

      setState((prev) => ({
        ...prev,
        pendingInterrupt: null,
        approvalResult: { approved, comment, decidedAt },
        mood: approved ? 'investigating' : 'resolved',
        completedNodes: prev.completedNodes.includes('remediation_approval')
          ? prev.completedNodes
          : [...prev.completedNodes, 'remediation_approval'],
        rcaReport: prev.rcaReport?.remediation
          ? {
              ...prev.rcaReport,
              remediation: {
                ...prev.rcaReport.remediation,
                approval_status: approved ? 'executed' : 'rejected',
              },
            }
          : prev.rcaReport,
      }))

      if (mode === 'backend') {
        void streamBackendSSE(`/api/v1/incidents/${state.threadId}/approve`, { approved, comment })
        return
      }

      const scenario = DEMO_SCENARIOS.find((s) => s.id === state.scenarioId)
      if (!approved || !scenario) return

      const prePeak = scenario.preFixMetrics[scenario.preFixMetrics.length - 1]
      const postEnd = scenario.postFixMetrics[scenario.postFixMetrics.length - 1]
      const threadId = state.threadId!

      const demoPostEvents: Array<{ delayMs: number; event: Omit<SSEEvent, 'thread_id' | 'ts'> }> = [
        {
          delayMs: 350,
          event: { event: 'node_start', step: 6, payload: { node: 'post_fix_verify', label: '等待观察窗并复检 Prometheus 健康指标' } },
        },
        {
          delayMs: 750,
          event: {
            event: 'post_fix_verified',
            step: 6,
            payload: {
              status: 'recovered',
              wait_seconds: 30,
              before_p99_ms: prePeak.p99_ms,
              after_p99_ms: postEnd.p99_ms,
              before_error_rate: prePeak.error_rate / 100,
              after_error_rate: postEnd.error_rate / 100,
              summary: `复检恢复：P99 ${prePeak.p99_ms} → ${postEnd.p99_ms} ms，错误率 ${prePeak.error_rate}% → ${postEnd.error_rate}%`,
              checked_at: new Date().toISOString(),
            },
          },
        },
        {
          delayMs: 400,
          event: { event: 'node_start', step: 7, payload: { node: 'memory_commit', label: '满足三重门禁 → 写入 Episodic Memory 故障指纹库' } },
        },
        ...scenario.postApprovalEvents,
      ]

      let accDelay = 0
      demoPostEvents.forEach((step, idx) => {
        accDelay += step.delayMs
        const id = window.setTimeout(() => {
          applyEvent({
            ...step.event,
            thread_id: threadId,
            ts: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
          })
          if (idx === demoPostEvents.length - 1) {
            setState((prev) => {
              if (prev.rcaReport && prev.rcaReport.root_cause_category !== 'unknown') {
                setDemoMemoryPool((pool) => ({
                  ...pool,
                  [scenario.id]: {
                    case_id: threadId,
                    service: scenario.alert.service,
                    alert_title: scenario.alert.title,
                    root_cause_category: prev.rcaReport!.root_cause_category as Exclude<
                      typeof prev.rcaReport.root_cause_category,
                      'unknown'
                    >,
                    root_cause_summary: prev.rcaReport!.root_cause_summary,
                    top_log_templates: ['ERROR callback-pool queue full', 'WARN Consumer ack timeout'],
                    effective_tools: ['fetch_container_logs', 'run_python_sandbox', 'get_git_recent_diff'],
                    verified_runbook: prev.rcaReport!.remediation?.command_or_runbook ?? '',
                    similarity_score: 0.94,
                    created_at: new Date().toISOString(),
                  },
                }))
              }
              return {
                ...prev,
                mood: 'resolved',
                metricsSeries: scenario.postFixMetrics,
              }
            })
          }
        }, accDelay)
        timersRef.current.push(id)
      })
    },
    [applyEvent, mode, state.pendingInterrupt, state.scenarioId, state.threadId, streamBackendSSE],
  )

  const submitCustomAlert = useCallback(
    (service: string, title: string, severity: AlertPayload['severity'], description: string) => {
      clearTimers()
      const threadId = `inc-${Date.now().toString().slice(-6)}`
      const customAlert: AlertPayload = {
        alert_id: `CUSTOM-${Date.now().toString().slice(-5)}`,
        title: title.trim() || `${service} 异常告警`,
        service: service.trim() || 'order-service',
        severity,
        fired_at: new Date().toISOString(),
        labels: { source: 'manual_input', mode },
        description: description.trim(),
      }
      setHistory((prev) => [customAlert, ...prev])
      setState({
        ...INITIAL_STATE,
        threadId,
        scenarioId: null,
        alert: customAlert,
        mood: mode === 'backend' ? 'investigating' : 'error',
        errorMessage:
          mode === 'demo'
            ? '当前为“演示沙盘”离线剧本模式，无法排查任意自定义故障。请点击右上角切换到「FastAPI SSE」模式（后端开启 TARGET_MODE=live）以真刀真枪排查任意真实故障！'
            : null,
      })
      if (mode !== 'backend') return
      startClock()
      void streamBackendSSE('/api/v1/incidents/analyze', {
        ...customAlert,
        thread_id: threadId,
        graph_mode: graphMode,
      })
    },
    [clearTimers, graphMode, mode, startClock, streamBackendSSE],
  )

  const resetSession = useCallback(() => {
    clearTimers()
    setState(INITIAL_STATE)
  }, [clearTimers])

  return {
    state,
    history,
    triggerScenario,
    triggerAlertStorm,
    submitCustomAlert,
    submitApproval,
    resetSession,
  }
}
