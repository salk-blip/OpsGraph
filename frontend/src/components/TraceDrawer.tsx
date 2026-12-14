import { useEffect, useState } from 'react'
import { ConnectionMode } from '@/hooks/useIncidentStream'
import { TraceDetailResponse, TraceSummaryPayload } from '@/types/sse'
import { Activity, Cpu, ExternalLink, X } from 'lucide-react'

interface TraceDrawerProps {
  open: boolean
  threadId: string | null
  summary: TraceSummaryPayload | null
  mode: ConnectionMode
  onClose: () => void
}

export function TraceDrawer({ open, threadId, summary, mode, onClose }: TraceDrawerProps) {
  const [detail, setDetail] = useState<TraceDetailResponse | null>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!open || !threadId || !summary) return

    if (mode === 'demo') {
      setDetail({
        ...summary,
        thread_id: threadId,
        cost_by_tier_usd: {
          fast: Number((summary.total_cost_usd * 0.25).toFixed(5)),
          reasoning: Number((summary.total_cost_usd * 0.75).toFixed(5)),
        },
        by_agent: {
          supervisor: { latency_ms: 820, tokens: Math.round(summary.reasoning_tokens * 0.35), cost_usd: Number((summary.total_cost_usd * 0.28).toFixed(5)) },
          telemetry_agent: { latency_ms: 1180, tokens: Math.round(summary.fast_tokens + summary.reasoning_tokens * 0.35), cost_usd: Number((summary.total_cost_usd * 0.42).toFixed(5)) },
          data_infra_agent: { latency_ms: 940, tokens: Math.round(summary.reasoning_tokens * 0.3), cost_usd: Number((summary.total_cost_usd * 0.3).toFixed(5)) },
        },
        spans: [
          {
            span_id: 'sp-1',
            kind: 'node',
            name: 'triage + episodic_memory_search',
            started_at: '09:42:10',
            latency_ms: 148,
            status: 'ok',
            tokens: 0,
            estimated_cost_usd: 0,
          },
          {
            span_id: 'sp-2',
            kind: 'llm_generation',
            name: 'planner (reasoning_model)',
            started_at: '09:42:11',
            latency_ms: 1120,
            status: 'ok',
            model_tier: 'reasoning',
            model_name: 'qwen-plus',
            tokens: Math.round(summary.reasoning_tokens * 0.45),
            estimated_cost_usd: Number((summary.total_cost_usd * 0.35).toFixed(5)),
          },
          {
            span_id: 'sp-3',
            kind: 'tool_call',
            name: 'fetch_container_logs + Drain3',
            started_at: '09:42:13',
            latency_ms: 214,
            status: 'ok',
            tokens: 0,
            estimated_cost_usd: 0,
          },
          {
            span_id: 'sp-4',
            kind: 'llm_generation',
            name: 'compactor (fast_model)',
            started_at: '09:42:14',
            latency_ms: 410,
            status: 'ok',
            model_tier: 'fast',
            model_name: 'qwen-turbo',
            tokens: summary.fast_tokens,
            estimated_cost_usd: Number((summary.total_cost_usd * 0.25).toFixed(5)),
          },
          {
            span_id: 'sp-5',
            kind: 'tool_call',
            name: 'run_python_sandbox (Docker isolated)',
            started_at: '09:42:16',
            latency_ms: 486,
            status: 'ok',
            tokens: 0,
            estimated_cost_usd: 0,
          },
          {
            span_id: 'sp-6',
            kind: 'llm_generation',
            name: 'critic_verifier + rca_report (reasoning_model)',
            started_at: '09:42:18',
            latency_ms: 1380,
            status: 'ok',
            model_tier: 'reasoning',
            model_name: 'qwen-plus',
            tokens: Math.round(summary.reasoning_tokens * 0.55),
            estimated_cost_usd: Number((summary.total_cost_usd * 0.4).toFixed(5)),
          },
        ],
      })
      return
    }

    let cancelled = false
    setLoading(true)
    fetch(`/api/v1/traces/${threadId}`)
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then((data: TraceDetailResponse) => {
        if (!cancelled) setDetail(data)
      })
      .catch(() => {
        if (!cancelled) setDetail(null)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [mode, open, summary, threadId])

  if (!open || !summary) return null

  const totalTokens = summary.fast_tokens + summary.reasoning_tokens
  const fastPct = totalTokens > 0 ? Math.round((summary.fast_tokens / totalTokens) * 100) : 0
  const reasoningPct = totalTokens > 0 ? 100 - fastPct : 0

  return (
    <div className="fixed inset-0 z-50 bg-ink/40 backdrop-blur-[2px] flex justify-end" onClick={onClose}>
      <div
        className="w-full max-w-2xl bg-cream border-l-2 border-ink h-full flex flex-col shadow-2xl animate-pop"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-4 bg-white border-b-2 border-ink flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <span className="w-9 h-9 rounded-xl bg-lilac/20 border-2 border-ink flex items-center justify-center">
              <Activity className="w-4 h-4 text-lilac" />
            </span>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h3 className="font-display font-bold text-sm">OpsTracer 链路与分层模型成本</h3>
                <span
                  className={`text-[10px] font-bold px-2 py-0.5 rounded-full border border-ink ${
                    summary.langfuse_enabled ? 'bg-mint text-white' : 'bg-butter text-ink'
                  }`}
                >
                  {summary.langfuse_enabled ? 'Langfuse Live' : 'SQLite Local'}
                </span>
              </div>
              <p className="font-mono text-[10px] text-slate-500 truncate">Trace ID: {summary.trace_id}</p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {summary.trace_url && (
              <a
                href={summary.trace_url}
                target="_blank"
                rel="noreferrer"
                className="cartoon-btn px-2.5 py-1.5 bg-lilac text-white text-xs"
              >
                打开 Langfuse
                <ExternalLink className="w-3.5 h-3.5" />
              </a>
            )}
            <button onClick={onClose} className="cartoon-btn p-1.5 bg-white hover:bg-slate-100">
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-auto p-5 space-y-4">
          {/* Model Tier Token Split */}
          <div className="cartoon-card-sm p-4 space-y-2.5">
            <div className="flex items-center justify-between text-xs font-bold">
              <span className="flex items-center gap-1.5">
                <Cpu className="w-4 h-4 text-lilac" />
                大小模型路由 Token 分布
              </span>
              <span className="font-mono text-emerald-700">
                总估算成本: ${summary.total_cost_usd.toFixed(5)}
              </span>
            </div>

            <div className="h-3.5 rounded-full border-2 border-ink overflow-hidden flex bg-slate-100">
              <div className="bg-skyish h-full" style={{ width: `${fastPct}%` }} title={`Fast Model ${fastPct}%`} />
              <div className="bg-lilac h-full" style={{ width: `${reasoningPct}%` }} title={`Reasoning Model ${reasoningPct}%`} />
            </div>

            <div className="grid grid-cols-2 gap-2 text-[11px] font-mono">
              <div className="p-2 rounded-lg bg-sky-50 border border-sky-300">
                <div className="text-sky-900 font-bold">Fast Model ({fastPct}%)</div>
                <div className="text-slate-600">{summary.fast_tokens.toLocaleString()} tokens</div>
              </div>
              <div className="p-2 rounded-lg bg-violet-50 border border-violet-300">
                <div className="text-violet-900 font-bold">Reasoning Model ({reasoningPct}%)</div>
                <div className="text-slate-600">{summary.reasoning_tokens.toLocaleString()} tokens</div>
              </div>
            </div>
          </div>

          {/* V3 Per-Agent Attribution */}
          {detail?.by_agent && Object.keys(detail.by_agent).length > 0 && (
            <div className="cartoon-card-sm p-4">
              <h4 className="font-display font-bold text-xs mb-2.5">V3 分专家资源归属 (by_agent)</h4>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-[11px] font-mono">
                {Object.entries(detail.by_agent).map(([agent, stats]) => (
                  <div key={agent} className="p-2.5 rounded-xl bg-cream/80 border border-ink/20">
                    <div className="font-bold text-ink truncate">{agent}</div>
                    <div className="text-slate-600 mt-0.5">
                      {(stats.tokens ?? 0).toLocaleString()} tok · {Math.round(stats.latency_ms ?? 0)}ms
                    </div>
                    <div className="text-emerald-700 font-bold">${(stats.cost_usd ?? 0).toFixed(5)}</div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Span List */}
          <div className="cartoon-card-sm p-4">
            <h4 className="font-display font-bold text-xs mb-3">执行 Span 瀑布明细 ({detail?.spans.length ?? 0} 条)</h4>
            {loading ? (
              <p className="text-xs text-slate-500">正在加载 Span 数据…</p>
            ) : !detail?.spans.length ? (
              <p className="text-xs text-slate-500">暂无 Span 明细。</p>
            ) : (
              <div className="space-y-2">
                {detail.spans.map((sp) => (
                  <div
                    key={sp.span_id}
                    className="p-2.5 rounded-xl bg-cream/80 border border-slate-200 flex items-center justify-between gap-3 text-xs"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span
                          className={`text-[10px] font-mono font-bold px-1.5 py-0.2 rounded border border-ink/40 ${
                            sp.kind === 'llm_generation'
                              ? 'bg-violet-100 text-violet-900'
                              : sp.kind === 'tool_call'
                                ? 'bg-sky-100 text-sky-900'
                                : 'bg-slate-200 text-slate-800'
                          }`}
                        >
                          {sp.kind}
                        </span>
                        <span className="font-semibold text-ink truncate">{sp.name}</span>
                      </div>
                      {sp.model_name && (
                        <div className="text-[10px] font-mono text-slate-500 mt-0.5">
                          model={sp.model_name} · tokens={sp.tokens.toLocaleString()} · ${sp.estimated_cost_usd.toFixed(5)}
                        </div>
                      )}
                    </div>
                    <div className="shrink-0 text-right font-mono text-[11px]">
                      <div className="font-bold text-ink">{Math.round(sp.latency_ms)} ms</div>
                      <div className={`text-[10px] ${sp.status === 'ok' ? 'text-emerald-700' : 'text-amber-700'}`}>
                        {sp.status}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
