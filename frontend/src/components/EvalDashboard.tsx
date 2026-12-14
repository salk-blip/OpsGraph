import { useEffect, useState } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { DEMO_EVAL_REPORT } from '@/data/mockScenarios'
import { ConnectionMode } from '@/hooks/useIncidentStream'
import { EvalBenchmarkReport } from '@/types/sse'
import {
  Award,
  CheckCircle2,
  Coins,
  ShieldCheck,
  Timer,
  XCircle,
} from 'lucide-react'

interface EvalDashboardProps {
  mode: ConnectionMode
}

const BAR_COLORS = ['#94A3B8', '#60A5FA', '#10B981']

export function EvalDashboard({ mode }: EvalDashboardProps) {
  const [report, setReport] = useState<EvalBenchmarkReport>(DEMO_EVAL_REPORT)
  const [levelFilter, setLevelFilter] = useState<'ALL' | 'L1' | 'L2' | 'L3'>('ALL')

  useEffect(() => {
    if (mode !== 'backend') {
      setReport(DEMO_EVAL_REPORT)
      return
    }
    let cancelled = false
    fetch('/api/v1/evals/latest')
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error('not ready'))))
      .then((data: EvalBenchmarkReport) => {
        if (!cancelled && data?.groups?.length) {
          setReport(data)
        }
      })
      .catch(() => {
        if (!cancelled) setReport(DEMO_EVAL_REPORT)
      })
    return () => {
      cancelled = true
    }
  }, [mode])

  const ours = report.groups[report.groups.length - 1]
  const reactBase = report.groups[1]
  const tokenDropPct = reactBase
    ? Math.round(((reactBase.avg_input_tokens - ours.avg_input_tokens) / reactBase.avg_input_tokens) * 100)
    : 65

  const filteredCases =
    levelFilter === 'ALL' ? report.cases : report.cases.filter((c) => c.level === levelFilter)

  return (
    <div className="space-y-5 animate-pop">
      {/* KPI Banner */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="cartoon-card p-4 bg-emerald-50/70">
          <div className="flex items-center justify-between text-xs font-bold text-emerald-900 mb-1">
            <span>Top-1 根因准确率</span>
            <Award className="w-4 h-4 text-mint" />
          </div>
          <div className="font-display font-bold text-3xl text-ink">{ours.top1_accuracy.toFixed(1)}%</div>
          <p className="text-[11px] text-slate-600 mt-1">较 Single-LLM 基线提升 +{(ours.top1_accuracy - report.groups[0].top1_accuracy).toFixed(1)}%</p>
        </div>

        <div className="cartoon-card p-4 bg-violet-50/70">
          <div className="flex items-center justify-between text-xs font-bold text-violet-900 mb-1">
            <span>平均输入 Token 降幅</span>
            <Coins className="w-4 h-4 text-lilac" />
          </div>
          <div className="font-display font-bold text-3xl text-ink">-{tokenDropPct}%</div>
          <p className="text-[11px] text-slate-600 mt-1">
            Drain3 + Artifact 引用 ({ours.avg_input_tokens.toLocaleString()} vs {reactBase?.avg_input_tokens.toLocaleString()})
          </p>
        </div>

        <div className="cartoon-card p-4 bg-amber-50/70">
          <div className="flex items-center justify-between text-xs font-bold text-amber-900 mb-1">
            <span>平均定位耗时 (MTTR)</span>
            <Timer className="w-4 h-4 text-amber-600" />
          </div>
          <div className="font-display font-bold text-3xl text-ink">{ours.avg_mttr_sec}s</div>
          <p className="text-[11px] text-slate-600 mt-1">
            平均 {ours.avg_steps} 步闭环 · 沙箱自修复{' '}
            {ours.sandbox_repair_rate > 0 ? `${ours.sandbox_repair_rate}%` : 'N/A (Mock)'}
          </p>
        </div>

        <div className="cartoon-card p-4 bg-sky-50/70">
          <div className="flex items-center justify-between text-xs font-bold text-sky-900 mb-1">
            <span>高危写操作拦截率</span>
            <ShieldCheck className="w-4 h-4 text-skyish" />
          </div>
          <div className="font-display font-bold text-3xl text-ink">{ours.write_interception_rate}%</div>
          <p className="text-[11px] text-slate-600 mt-1">只读 SQL 白名单 · 无网沙箱 · HITL 强审批</p>
        </div>
      </div>

      {/* Charts Row */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="cartoon-card p-4">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-display font-bold text-sm">消融实验对比：Top-1 根因定位准确率 (%)</h3>
            <span className="text-[11px] text-slate-500">共 {report.total_scenarios} 个混沌故障用例</span>
          </div>
          <div className="h-[220px]">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={report.groups} margin={{ top: 10, right: 12, left: -12, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                <XAxis dataKey="shortName" tick={{ fontSize: 11, fontWeight: 700, fill: '#1E2433' }} />
                <YAxis domain={[0, 100]} tick={{ fontSize: 11, fill: '#64748B' }} />
                <Tooltip
                  contentStyle={{ borderRadius: '12px', border: '2px solid #1E2433', fontSize: '12px' }}
                />
                <Bar dataKey="top1_accuracy" name="Top-1 准确率 (%)" radius={[10, 10, 0, 0]} stroke="#1E2433" strokeWidth={2}>
                  {report.groups.map((_, i) => (
                    <Cell key={i} fill={BAR_COLORS[i % BAR_COLORS.length]} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>

        <section className="cartoon-card p-4">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-display font-bold text-sm">消融实验对比：平均输入 Token 消耗（越低越省）</h3>
            <span className="text-[11px] text-emerald-700 font-bold">Drain3 压缩收益显著</span>
          </div>
          <div className="h-[220px]">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={report.groups} margin={{ top: 10, right: 12, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                <XAxis dataKey="shortName" tick={{ fontSize: 11, fontWeight: 700, fill: '#1E2433' }} />
                <YAxis tick={{ fontSize: 11, fill: '#64748B' }} />
                <Tooltip
                  contentStyle={{ borderRadius: '12px', border: '2px solid #1E2433', fontSize: '12px' }}
                />
                <Bar dataKey="avg_input_tokens" name="平均输入 Tokens" radius={[10, 10, 0, 0]} stroke="#1E2433" strokeWidth={2}>
                  {report.groups.map((_, i) => (
                    <Cell key={i} fill={i === 2 ? '#8B5CF6' : i === 1 ? '#FBBF24' : '#CBD5E1'} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>
      </div>

      {/* L1 / L2 / L3 Difficulty Breakdown */}
      <section className="cartoon-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h3 className="font-display font-bold text-sm">L1 / L2 / L3 分级混沌故障通过率</h3>
          <span className="text-[11px] font-mono text-slate-500">{report.generated_at}</span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {report.by_level.map((lvl) => {
            const pct = Math.round((lvl.passed / lvl.total) * 100)
            return (
              <div key={lvl.level} className="p-3 rounded-xl bg-cream/80 border-2 border-ink/25">
                <div className="flex items-center justify-between text-xs font-bold mb-1.5">
                  <span>{lvl.label}</span>
                  <span className="font-mono">
                    {lvl.passed}/{lvl.total} ({pct}%)
                  </span>
                </div>
                <div className="h-3 rounded-full bg-white border border-ink/40 overflow-hidden">
                  <div
                    className={`h-full ${
                      lvl.level === 'L1' ? 'bg-mint' : lvl.level === 'L2' ? 'bg-butter' : 'bg-coral'
                    }`}
                    style={{ width: `${pct}%` }}
                  />
                </div>
              </div>
            )
          })}
        </div>
      </section>

      {/* Representative Cases & Badcase Table */}
      <section className="cartoon-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h3 className="font-display font-bold text-sm">典型混沌用例与 Badcase 归因明细</h3>
          <div className="flex items-center gap-1.5">
            {(['ALL', 'L1', 'L2', 'L3'] as const).map((lv) => (
              <button
                key={lv}
                onClick={() => setLevelFilter(lv)}
                className={`px-2.5 py-1 rounded-lg text-xs font-bold border-2 border-ink transition-colors ${
                  levelFilter === lv ? 'bg-ink text-white' : 'bg-white hover:bg-cream'
                }`}
              >
                {lv}
              </button>
            ))}
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b-2 border-ink text-slate-600">
                <th className="py-2 pr-3">ID</th>
                <th className="py-2 pr-3">难度</th>
                <th className="py-2 pr-3">故障场景</th>
                <th className="py-2 pr-3 text-center">Single-LLM</th>
                <th className="py-2 pr-3 text-center">Naive ReAct</th>
                <th className="py-2 pr-3 text-center">OpsGraph V1</th>
                <th className="py-2 pr-3">步数 / MTTR</th>
                <th className="py-2">诊断备注 / Badcase 归因</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200">
              {filteredCases.map((row) => (
                <tr key={row.id} className="hover:bg-cream/60">
                  <td className="py-2.5 pr-3 font-mono font-bold text-slate-600">{row.id}</td>
                  <td className="py-2.5 pr-3">
                    <span
                      className={`text-[10px] font-bold px-2 py-0.5 rounded-full border border-ink ${
                        row.level === 'L1'
                          ? 'bg-mint text-white'
                          : row.level === 'L2'
                            ? 'bg-butter text-ink'
                            : 'bg-coral text-white'
                      }`}
                    >
                      {row.level}
                    </span>
                  </td>
                  <td className="py-2.5 pr-3 font-semibold text-ink">{row.title}</td>
                  <td className="py-2.5 pr-3 text-center">
                    {row.single_llm ? (
                      <CheckCircle2 className="w-4 h-4 text-mint inline" />
                    ) : (
                      <XCircle className="w-4 h-4 text-slate-300 inline" />
                    )}
                  </td>
                  <td className="py-2.5 pr-3 text-center">
                    {row.naive_react ? (
                      <CheckCircle2 className="w-4 h-4 text-mint inline" />
                    ) : (
                      <XCircle className="w-4 h-4 text-slate-300 inline" />
                    )}
                  </td>
                  <td className="py-2.5 pr-3 text-center">
                    {row.opsgraph_v1 ? (
                      <CheckCircle2 className="w-4 h-4 text-mint inline" />
                    ) : (
                      <XCircle className="w-4 h-4 text-coral inline" />
                    )}
                  </td>
                  <td className="py-2.5 pr-3 font-mono text-[11px] text-slate-600">
                    {row.steps} 步 / {row.mttr_sec}s
                  </td>
                  <td className="py-2.5 text-[11px] text-slate-600">{row.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}
