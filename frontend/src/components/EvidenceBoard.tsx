import { useMemo, useState } from 'react'
import {
  Background,
  Edge,
  MarkerType,
  Node,
  ReactFlow,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { IncidentSessionState } from '@/types/sse'
import {
  Activity,
  CheckCircle2,
  FileSearch,
  GitBranch,
  ShieldCheck,
} from 'lucide-react'

interface EvidenceBoardProps {
  state: IncidentSessionState
  onInspectArtifact: (artifactId: string) => void
}

export function EvidenceBoard({ state, onInspectArtifact }: EvidenceBoardProps) {
  const [graphView, setGraphView] = useState<'auto' | 'topology' | 'causal'>('auto')
  const hasTopology = Boolean(state.topology && state.topology.nodes.length > 0)
  const hasCausal = Boolean(state.rcaReport && state.rcaReport.causal_chain.length > 0)
  const effectiveView =
    graphView === 'topology'
      ? 'topology'
      : graphView === 'causal'
        ? 'causal'
        : hasTopology && !hasCausal
          ? 'topology'
          : hasTopology
            ? 'topology'
            : 'causal'

  const { nodes, edges } = useMemo(() => {
    if (effectiveView === 'topology' && state.topology && state.topology.nodes.length > 0) {
      const roleOrder = { suspect_root: 0, propagator: 1, victim: 2, healthy: 3 }
      const sortedNodes = [...state.topology.nodes].sort((a, b) => roleOrder[a.role] - roleOrder[b.role])
      const roleBg = {
        suspect_root: '#FFE4E6',
        propagator: '#EDE9FE',
        victim: '#FEF3C7',
        healthy: '#D1FAE5',
      }
      const roleTag = {
        suspect_root: '🎯 嫌疑根因',
        propagator: '🔀 传播节点',
        victim: '⚠️ 下游受害者',
        healthy: '✅ 健康',
      }
      const builtNodes: Node[] = sortedNodes.map((n, idx) => ({
        id: n.service,
        position: { x: 16, y: idx * 84 + 8 },
        data: {
          label: `${roleTag[n.role]} · ${n.service}\nP99 ${Math.round(n.p99_ms)}ms · Err ${(n.error_rate * 100).toFixed(1)}% · Blame ${n.blame_score.toFixed(2)}`,
        },
        style: {
          background: roleBg[n.role],
          border: '2px solid #1E2433',
          borderRadius: '14px',
          boxShadow: '2px 2px 0px #1E2433',
          fontSize: '10.5px',
          fontWeight: 700,
          color: '#1E2433',
          padding: '7px 10px',
          width: 265,
          textAlign: 'center',
          whiteSpace: 'pre-line',
        },
      }))

      const builtEdges: Edge[] = state.topology.edges.map((e, idx) => ({
        id: `topo-${idx}`,
        source: e.source,
        target: e.target,
        label: `${Math.round(e.avg_latency_ms)}ms · ${(e.error_rate * 100).toFixed(0)}% err`,
        animated: e.error_rate > 0 || e.avg_latency_ms > 200,
        style: { stroke: '#1E2433', strokeWidth: 2 },
        labelStyle: { fontSize: 9.5, fontWeight: 700, fill: '#475569' },
        labelBgStyle: { fill: '#FAF7F0', fillOpacity: 0.95 },
        markerEnd: { type: MarkerType.ArrowClosed, color: '#1E2433' },
      }))

      return { nodes: builtNodes, edges: builtEdges }
    }

    const chain = state.rcaReport?.causal_chain ?? []
    if (chain.length === 0) return { nodes: [] as Node[], edges: [] as Edge[] }

    const orderedLabels: string[] = []
    chain.forEach((c) => {
      if (!orderedLabels.includes(c.source)) orderedLabels.push(c.source)
      if (!orderedLabels.includes(c.target)) orderedLabels.push(c.target)
    })

    const builtNodes: Node[] = orderedLabels.map((label, idx) => {
      const isRoot = idx === 0
      const isSymptom = idx === orderedLabels.length - 1
      return {
        id: label,
        position: { x: 16, y: idx * 82 + 8 },
        data: { label },
        style: {
          background: isRoot ? '#FFE4E6' : isSymptom ? '#FEF3C7' : '#EFF6FF',
          border: '2px solid #1E2433',
          borderRadius: '14px',
          boxShadow: '2px 2px 0px #1E2433',
          fontSize: '11px',
          fontWeight: 700,
          color: '#1E2433',
          padding: '8px 12px',
          width: 245,
          textAlign: 'center',
          whiteSpace: 'pre-line',
        },
      }
    })

    const builtEdges: Edge[] = chain.map((c, idx) => ({
      id: `edge-${idx}`,
      source: c.source,
      target: c.target,
      label: c.relation,
      animated: true,
      style: { stroke: '#1E2433', strokeWidth: 2 },
      labelStyle: { fontSize: 10, fontWeight: 700, fill: '#475569' },
      labelBgStyle: { fill: '#FAF7F0', fillOpacity: 0.95 },
      markerEnd: { type: MarkerType.ArrowClosed, color: '#1E2433' },
    }))

    return { nodes: builtNodes, edges: builtEdges }
  }, [effectiveView, state.rcaReport, state.topology])

  const rca = state.rcaReport
  const evidenceMap = useMemo(
    () => new Map(state.evidences.map((e) => [e.id, e])),
    [state.evidences],
  )
  const verifiedCitations = useMemo(() => {
    if (!rca) return true
    return rca.cited_evidence_ids.every((id) => evidenceMap.has(id))
  }, [evidenceMap, rca])

  return (
    <aside className="flex flex-col gap-4 min-h-0 overflow-y-auto pr-0.5">
      {/* Structured RCA Conclusion Card */}
      <section className="cartoon-card p-4">
        <div className="flex items-center justify-between mb-2.5">
          <h2 className="font-display font-bold text-sm flex items-center gap-1.5">
            <FileSearch className="w-4 h-4 text-coral" />
            结构化根因报告 (RCA)
          </h2>
          {rca && (
            <span
              className={`text-[10px] font-bold px-2 py-0.5 rounded-full border border-ink ${
                rca.status === 'confirmed' ? 'bg-mint text-white' : 'bg-butter text-ink'
              }`}
            >
              {rca.status === 'confirmed' ? `置信度 ${Math.round(rca.confidence * 100)}%` : '熔断降级报告'}
            </span>
          )}
        </div>

        {!rca ? (
          <div className="p-4 rounded-xl bg-cream/80 border-2 border-dashed border-slate-300 text-center text-xs text-slate-500">
            等待 Agent 完成多源取证与证据链闭环核验…
          </div>
        ) : (
          <div className="space-y-3 animate-pop">
            <div className="p-3 rounded-xl bg-rose-50/70 border-2 border-ink/80 text-xs leading-relaxed text-ink font-medium">
              {rca.root_cause_summary}
            </div>

            {/* Anti-hallucination Verified Citations */}
            <div>
              <div className="flex items-center justify-between text-[11px] mb-1.5">
                <span className="font-bold text-slate-600">强绑定证据引用（点击查看原文）</span>
                {verifiedCitations && (
                  <span className="inline-flex items-center gap-1 text-emerald-700 font-bold">
                    <ShieldCheck className="w-3.5 h-3.5" />
                    防幻觉 100% 校验
                  </span>
                )}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {rca.cited_evidence_ids.map((id) => {
                  const ev = evidenceMap.get(id)
                  return (
                    <button
                      key={id}
                      onClick={() => ev?.artifact_id && onInspectArtifact(ev.artifact_id)}
                      className={`px-2.5 py-1 rounded-lg text-[11px] font-mono font-bold border-2 border-ink transition-transform active:scale-95 ${
                        ev?.artifact_id
                          ? 'bg-butter/60 hover:bg-butter cursor-pointer'
                          : 'bg-slate-100 cursor-default'
                      }`}
                      title={ev?.summary}
                    >
                      [{id}] {ev?.source_tool?.split(' ')[0] ?? ''}
                    </button>
                  )
                })}
              </div>
            </div>

            {/* Evidence List */}
            {state.evidences.length > 0 && (
              <div className="space-y-1.5 pt-1">
                {state.evidences.map((ev) => (
                  <div
                    key={ev.id}
                    className="p-2 rounded-xl bg-cream/80 border border-slate-200 text-[11px] flex items-start justify-between gap-2"
                  >
                    <div>
                      <span className="font-mono font-bold text-ink mr-1.5">[{ev.id}]</span>
                      <span className="text-slate-700">{ev.summary}</span>
                    </div>
                    {ev.artifact_id && (
                      <button
                        onClick={() => onInspectArtifact(ev.artifact_id!)}
                        className="shrink-0 text-[10px] font-bold text-sky-700 underline"
                      >
                        原文
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </section>

      {/* Causal & OTel Service Topology (React Flow) */}
      <section className="cartoon-card p-4">
        <div className="flex items-center justify-between gap-2 mb-2">
          <h2 className="font-display font-bold text-sm flex items-center gap-1.5">
            <GitBranch className="w-4 h-4 text-lilac" />
            {effectiveView === 'topology' ? 'OTel 确定性服务拓扑' : '故障因果传播链路图'}
          </h2>
          {hasTopology && hasCausal ? (
            <div className="flex items-center gap-1 text-[10px] font-bold bg-cream p-0.5 rounded-lg border border-ink/30">
              <button
                onClick={() => setGraphView('topology')}
                className={`px-1.5 py-0.5 rounded ${effectiveView === 'topology' ? 'bg-ink text-white' : 'text-slate-600'}`}
              >
                OTel拓扑
              </button>
              <button
                onClick={() => setGraphView('causal')}
                className={`px-1.5 py-0.5 rounded ${effectiveView === 'causal' ? 'bg-ink text-white' : 'text-slate-600'}`}
              >
                因果链
              </button>
            </div>
          ) : (
            <span className="text-[10px] text-slate-500">红=根因 · 黄=受害者</span>
          )}
        </div>

        <div className="h-[250px] rounded-xl border-2 border-ink/20 bg-cream/60 overflow-hidden">
          {nodes.length === 0 ? (
            <div className="h-full flex items-center justify-center text-xs text-slate-400">
              根因锁定后自动生成服务因果传播图
            </div>
          ) : (
            <ReactFlow
              nodes={nodes}
              edges={edges}
              fitView
              fitViewOptions={{ padding: 0.16 }}
              nodesDraggable={false}
              nodesConnectable={false}
              panOnDrag={false}
              zoomOnScroll={false}
            >
              <Background gap={16} size={1} color="#CBD5E1" />
            </ReactFlow>
          )}
        </div>
      </section>

      {/* Post-fix Verification P99 Curve */}
      <section className="cartoon-card p-4">
        <div className="flex items-center justify-between mb-2">
          <h2 className="font-display font-bold text-sm flex items-center gap-1.5">
            <Activity className="w-4 h-4 text-mint" />
            指标趋势与恢复复检 (P99 ms)
          </h2>
          {state.mood === 'resolved' && state.approvalResult?.approved && (
            <span className="inline-flex items-center gap-1 text-[10px] font-bold text-emerald-700 bg-emerald-100 px-2 py-0.5 rounded-full">
              <CheckCircle2 className="w-3 h-3" />
              指标已回落
            </span>
          )}
        </div>

        <div className="h-[145px]">
          {state.metricsSeries.length === 0 ? (
            <div className="h-full rounded-xl bg-cream/60 border border-dashed border-slate-300 flex items-center justify-center text-xs text-slate-400">
              触发告警后加载实时 Prometheus 指标曲线
            </div>
          ) : (
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={state.metricsSeries} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                <defs>
                  <linearGradient id="p99Fill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#FF6B4A" stopOpacity={0.45} />
                    <stop offset="95%" stopColor="#10B981" stopOpacity={0.08} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                <XAxis dataKey="time" tick={{ fontSize: 10, fill: '#64748B' }} />
                <YAxis tick={{ fontSize: 10, fill: '#64748B' }} />
                <Tooltip
                  contentStyle={{
                    borderRadius: '12px',
                    border: '2px solid #1E2433',
                    fontSize: '11px',
                  }}
                />
                <Area
                  type="monotone"
                  dataKey="p99_ms"
                  name="P99 延迟 (ms)"
                  stroke="#1E2433"
                  strokeWidth={2.5}
                  fill="url(#p99Fill)"
                />
              </AreaChart>
            </ResponsiveContainer>
          )}
        </div>
      </section>
    </aside>
  )
}
