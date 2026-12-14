import { useState } from 'react'
import {
  EvidenceItem,
  GraphMode,
  GraphNodeId,
  Hypothesis,
  IncidentSessionState,
  SpecialistId,
  ToolCallPayload,
} from '@/types/sse'
import { OpsBotMascot } from './OpsBotMascot'
import {
  Activity,
  AlertTriangle,
  Box,
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Code2,
  Cpu,
  FileCode2,
  HeartPulse,
  Layers,
  Lock,
  ShieldAlert,
  Sparkles,
  Users,
  Wrench,
  XCircle,
} from 'lucide-react'

interface TraceTimelineProps {
  state: IncidentSessionState
  graphMode: GraphMode
  onApprove: (approved: boolean, comment: string) => void
  onInspectArtifact: (artifactId: string) => void
  onOpenTrace: () => void
}

const SINGLE_PIPELINE_NODES: Array<{ id: GraphNodeId; label: string }> = [
  { id: 'triage', label: '快照/拓扑' },
  { id: 'planner', label: '规划' },
  { id: 'executor', label: '取证/沙箱' },
  { id: 'compactor', label: 'Drain3' },
  { id: 'critic_verifier', label: '反思' },
  { id: 'rca_report', label: 'RCA' },
  { id: 'remediation_approval', label: '审批' },
  { id: 'post_fix_verify', label: '30s复检' },
  { id: 'memory_commit', label: '记忆沉淀' },
]

const MULTI_PIPELINE_NODES: Array<{ id: GraphNodeId; label: string }> = [
  { id: 'triage', label: '快照/拓扑' },
  { id: 'supervisor', label: 'Supervisor' },
  { id: 'telemetry_agent', label: 'Telemetry' },
  { id: 'data_infra_agent', label: 'DataInfra' },
  { id: 'code_fix_agent', label: 'CodeFix' },
  { id: 'compactor', label: 'Drain3' },
  { id: 'rca_report', label: 'RCA' },
  { id: 'remediation_approval', label: '审批' },
  { id: 'post_fix_verify', label: '复检/记忆' },
]

const SPECIALIST_META: Record<SpecialistId, { emoji: string; name: string; color: string }> = {
  telemetry_agent: { emoji: '📡', name: 'Telemetry 专家', color: 'bg-sky-100 text-sky-900 border-sky-400' },
  data_infra_agent: { emoji: '🗄️', name: 'DataInfra 专家', color: 'bg-amber-100 text-amber-900 border-amber-400' },
  code_fix_agent: { emoji: '🛠️', name: 'CodeFix 专家', color: 'bg-violet-100 text-violet-900 border-violet-400' },
}

const HYPOTHESIS_BADGE: Record<Hypothesis['status'], { text: string; cls: string }> = {
  pending: { text: '待验证', cls: 'bg-slate-100 text-slate-600 border-slate-300' },
  investigating: { text: '排查中', cls: 'bg-violet-100 text-violet-800 border-violet-400' },
  confirmed: { text: '✅ 已证实', cls: 'bg-emerald-100 text-emerald-800 border-emerald-500' },
  refuted: { text: '❌ 已证伪', cls: 'bg-rose-50 text-rose-700 border-rose-300 line-through' },
}

export function TraceTimeline({ state, graphMode, onApprove, onInspectArtifact, onOpenTrace }: TraceTimelineProps) {
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({})
  const [approvalComment, setApprovalComment] = useState('已核对证据链与回滚预案，准予执行。')

  const pipelineNodes = graphMode === 'multi_agent' ? MULTI_PIPELINE_NODES : SINGLE_PIPELINE_NODES

  const toggleExpand = (id: string) => {
    setExpandedIds((prev) => ({ ...prev, [id]: !prev[id] }))
  }

  const tokenPct = Math.min(100, Math.round((state.tokenUsed / state.tokenBudget) * 100))

  return (
    <section className="cartoon-card p-4 flex flex-col min-h-0">
      {/* Mascot + Budget Ribbon */}
      <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b-2 border-dashed border-slate-200">
        <OpsBotMascot mood={state.mood} size="sm" speech="" />

        <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
          <div className="px-2.5 py-1 rounded-lg bg-cream border border-ink/25 flex items-center gap-1.5">
            <Layers className="w-3.5 h-3.5 text-skyish" />
            <span>
              步数 <b>{state.stepCount}</b>/{state.maxSteps}
            </span>
          </div>
          <div className="px-2.5 py-1 rounded-lg bg-cream border border-ink/25 flex items-center gap-1.5">
            <Cpu className="w-3.5 h-3.5 text-lilac" />
            <span>
              Token <b>{state.tokenUsed.toLocaleString()}</b> ({tokenPct}%)
            </span>
          </div>
          <div className="px-2.5 py-1 rounded-lg bg-cream border border-ink/25 flex items-center gap-1.5">
            <Clock className="w-3.5 h-3.5 text-amber-600" />
            <span>{state.elapsedSec.toFixed(1)}s</span>
          </div>
          {state.drainReduction !== null && (
            <div className="px-2.5 py-1 rounded-lg bg-emerald-50 border border-emerald-400 text-emerald-800 font-bold">
              Drain3 -{(state.drainReduction * 100).toFixed(1)}%
            </div>
          )}
          {state.traceSummary && (
            <button
              onClick={onOpenTrace}
              className="px-2.5 py-1 rounded-lg bg-violet-100 hover:bg-violet-200 border border-ink text-violet-900 font-bold flex items-center gap-1 transition-colors"
              title="查看分层模型成本与 Trace 明细"
            >
              <Activity className="w-3.5 h-3.5" />
              {state.traceSummary.langfuse_enabled ? 'Langfuse' : 'Trace'} · $
              {state.traceSummary.total_cost_usd.toFixed(4)}
            </button>
          )}
        </div>
      </div>

      {/* LangGraph Pipeline Stepper */}
      <div className="py-2.5 flex items-center gap-1.5 overflow-x-auto border-b border-slate-100">
        {pipelineNodes.map((n, idx) => {
          const isActive = state.activeNode === n.id
          const isDone = state.completedNodes.includes(n.id)
          return (
            <div key={n.id} className="flex items-center gap-1.5 shrink-0">
              <div
                className={`px-2.5 py-1 rounded-full text-[11px] font-bold border-2 transition-all ${
                  isActive
                    ? 'bg-lilac text-white border-ink shadow-tactile-sm scale-[1.03]'
                    : isDone
                      ? 'bg-emerald-100 text-emerald-900 border-ink/70'
                      : 'bg-slate-50 text-slate-400 border-slate-200'
                }`}
              >
                {isDone && !isActive ? '✓ ' : ''}
                {n.label}
              </div>
              {idx < pipelineNodes.length - 1 && <span className="text-slate-300 text-xs font-bold">→</span>}
            </div>
          )
        })}
      </div>

      {/* Empty Welcome Canvas */}
      {!state.alert ? (
        <div className="flex-1 flex flex-col items-center justify-center text-center p-6">
          <OpsBotMascot mood="idle" size="lg" />
          <h3 className="font-display font-bold text-lg text-ink mt-4">OpsGraph 假设驱动排障引擎就绪</h3>
          <p className="text-xs text-slate-600 max-w-md mt-1.5 leading-relaxed">
            点击左侧任意混沌故障场景，实时观察 LangGraph 状态机如何通过
            <span className="font-semibold text-ink"> 黄金快照 → 多假设规划 → Drain3 日志压缩 → Docker 沙箱自修复 → 人工审批止损 </span>
            定位真实根因。
          </p>
        </div>
      ) : (
        <div className="flex-1 overflow-y-auto pt-3 pr-1 space-y-3">
          {/* V3: Multi-Agent Specialist Dispatch Board */}
          {state.delegations.length > 0 && (
            <div className="animate-pop p-3 rounded-2xl bg-sky-50/80 border-2 border-ink shadow-tactile-sm">
              <div className="flex items-center justify-between gap-2 mb-2">
                <span className="font-display font-bold text-xs text-ink flex items-center gap-1.5">
                  <Users className="w-4 h-4 text-skyish" />
                  V3 最小权限三专家派单轨迹 (Supervisor)
                </span>
                <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded-full bg-white border border-ink">
                  硬隔离白名单
                </span>
              </div>
              <div className="space-y-1.5">
                {state.delegations.map((del, i) => {
                  const meta = SPECIALIST_META[del.specialist]
                  return (
                    <div key={`${del.specialist}-${i}`} className="p-2 rounded-xl bg-white border border-ink/25 text-[11px]">
                      <div className="flex items-center justify-between gap-2 flex-wrap">
                        <span className={`font-bold px-2 py-0.5 rounded-full border ${meta.color}`}>
                          {meta.emoji} {meta.name}
                        </span>
                        <div className="flex flex-wrap gap-1 font-mono text-[9px] text-slate-500">
                          {del.allowed_tools.map((t) => (
                            <span key={t} className="px-1.5 py-0.2 rounded bg-cream border border-slate-200">
                              {t}
                            </span>
                          ))}
                        </div>
                      </div>
                      <p className="text-slate-600 mt-1 leading-snug">{del.reason}</p>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {/* V3: Read-Only Code Patch Proposal Diff Card */}
          {state.patchProposal && (
            <div className="animate-pop rounded-2xl border-2 border-ink shadow-tactile-sm overflow-hidden bg-white">
              <div className="px-3.5 py-2 bg-violet-100 border-b-2 border-ink flex items-center justify-between gap-2">
                <span className="font-display font-bold text-xs text-ink flex items-center gap-1.5">
                  <Code2 className="w-4 h-4 text-lilac" />
                  CodeFix 补丁草案 · {state.patchProposal.target_file.split('/').pop()}
                </span>
                <span className="inline-flex items-center gap-1 text-[10px] font-bold px-2 py-0.5 rounded-full bg-ink text-mint">
                  <Lock className="w-3 h-3" />
                  只读草案 · 零磁盘修改
                </span>
              </div>
              <div className="p-3 space-y-2 text-xs">
                <p className="text-slate-700 font-medium">{state.patchProposal.summary}</p>
                <div className="rounded-xl bg-slate-900 p-2.5 font-mono text-[11px] overflow-x-auto leading-relaxed">
                  {state.patchProposal.unified_diff.split('\n').map((line, idx) => (
                    <div
                      key={idx}
                      className={
                        line.startsWith('+') && !line.startsWith('+++')
                          ? 'text-emerald-300 bg-emerald-950/60 px-1'
                          : line.startsWith('-') && !line.startsWith('---')
                            ? 'text-rose-300 bg-rose-950/60 px-1'
                            : line.startsWith('@@')
                              ? 'text-sky-300'
                              : 'text-slate-300'
                      }
                    >
                      {line || ' '}
                    </div>
                  ))}
                </div>
                {state.patchProposal.suggested_test && (
                  <div className="p-2 rounded-lg bg-cream border border-ink/20 text-[11px] text-slate-700">
                    <span className="font-bold text-ink">建议回归单测：</span>
                    {state.patchProposal.suggested_test}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* V2: Episodic Memory Recall Flash Card */}
          {state.recalledMemories.length > 0 && (
            <div className="animate-pop p-3 rounded-2xl bg-violet-50 border-2 border-ink shadow-tactile-sm">
              <div className="flex items-center justify-between gap-2 mb-1.5">
                <span className="font-display font-bold text-xs text-violet-950 flex items-center gap-1.5">
                  <Brain className="w-4 h-4 text-lilac" />
                  Episodic Memory 命中历史故障指纹！
                </span>
                <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded-full bg-lilac text-white border border-ink">
                  相似度 {Math.round(state.recalledMemories[0].similarity_score * 100)}%
                </span>
              </div>
              {state.recalledMemories.map((mem) => (
                <div key={mem.case_id} className="text-[11px] text-slate-700 space-y-1">
                  <p className="font-semibold text-ink">{mem.root_cause_summary}</p>
                  <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono text-violet-800">
                    <span>优先复核工具：</span>
                    {mem.effective_tools.map((tool) => (
                      <span key={tool} className="px-1.5 py-0.2 rounded bg-white border border-violet-300">
                        {tool}
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* V2: Post-fix 30s Automated Health Verification Card */}
          {state.postFixVerification && (
            <div
              className={`animate-pop p-3 rounded-2xl border-2 border-ink shadow-tactile-sm ${
                state.postFixVerification.status === 'recovered' ? 'bg-emerald-50' : 'bg-amber-50'
              }`}
            >
              <div className="flex items-center justify-between gap-2 mb-1">
                <span className="font-display font-bold text-xs flex items-center gap-1.5 text-ink">
                  <HeartPulse
                    className={`w-4 h-4 ${
                      state.postFixVerification.status === 'recovered' ? 'text-mint' : 'text-coral'
                    }`}
                  />
                  Post-fix 自动健康复检（观察窗 {state.postFixVerification.wait_seconds}s）
                </span>
                <span
                  className={`text-[10px] font-bold px-2 py-0.5 rounded-full border border-ink ${
                    state.postFixVerification.status === 'recovered'
                      ? 'bg-mint text-white'
                      : 'bg-coral text-white'
                  }`}
                >
                  {state.postFixVerification.status === 'recovered'
                    ? '✅ 真恢复 · 已写记忆库'
                    : '🔄 未恢复 · 自动重入排障'}
                </span>
              </div>
              <p className="text-xs text-slate-700 font-medium">{state.postFixVerification.summary}</p>
            </div>
          )}

          {/* Active Hypotheses Board */}
          {state.hypotheses.length > 0 && (
            <div className="p-3 rounded-xl bg-cream/90 border-2 border-ink/80">
              <div className="flex items-center justify-between mb-2">
                <span className="font-display font-bold text-xs flex items-center gap-1.5">
                  <Sparkles className="w-3.5 h-3.5 text-lilac" />
                  实时假设追踪板 (Hypothesis Board)
                </span>
                <span className="text-[10px] text-slate-500">动态证伪 · 证据驱动重规划</span>
              </div>
              <div className="grid gap-2">
                {state.hypotheses.map((h) => {
                  const badge = HYPOTHESIS_BADGE[h.status]
                  return (
                    <div
                      key={h.id}
                      className={`p-2.5 rounded-xl border bg-white flex items-start justify-between gap-2 ${
                        h.status === 'confirmed'
                          ? 'border-emerald-500 ring-2 ring-emerald-200'
                          : h.status === 'investigating'
                            ? 'border-violet-400'
                            : 'border-slate-200 opacity-85'
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="font-mono text-[11px] font-bold px-1.5 py-0.2 rounded bg-ink text-white">
                            {h.id}
                          </span>
                          <span className="text-xs font-bold text-ink">{h.title}</span>
                        </div>
                        <p className="text-[11px] text-slate-500 mt-1 leading-snug">
                          {h.refutation_reason ? `证伪依据：${h.refutation_reason}` : `验证计划：${h.verification_plan}`}
                        </p>
                      </div>
                      <span className={`shrink-0 text-[10px] font-bold px-2 py-0.5 rounded-full border ${badge.cls}`}>
                        {badge.text}
                      </span>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {/* HITL Remediation Approval Card (Prominent Hazard Banner) */}
          {state.pendingInterrupt && (
            <div className="animate-pop rounded-2xl border-2 border-ink shadow-tactile overflow-hidden bg-white">
              <div className="hazard-stripe px-4 py-2.5 border-b-2 border-ink flex items-center justify-between">
                <div className="flex items-center gap-2 font-display font-bold text-sm text-ink">
                  <ShieldAlert className="w-5 h-5 text-coral" />
                  LangGraph interrupt() 高危止损审批门禁
                </div>
                <span className="text-[11px] font-bold px-2 py-0.5 rounded-full bg-coral text-white border border-ink uppercase">
                  风险: {state.pendingInterrupt.risk_level}
                </span>
              </div>
              <div className="p-4 space-y-2.5 text-xs">
                <p className="font-bold text-ink text-sm">{state.pendingInterrupt.title}</p>
                <div className="p-2.5 rounded-xl bg-ink text-emerald-300 font-mono text-[11px] overflow-x-auto">
                  $ {state.pendingInterrupt.command_or_runbook}
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px]">
                  <div className="p-2 rounded-lg bg-amber-50 border border-amber-300">
                    <span className="font-bold text-amber-900">影响面预估：</span>
                    <span className="text-amber-800">{state.pendingInterrupt.impact_scope}</span>
                  </div>
                  <div className="p-2 rounded-lg bg-sky-50 border border-sky-300">
                    <span className="font-bold text-sky-900">回滚兜底方案：</span>
                    <span className="text-sky-800">{state.pendingInterrupt.rollback_plan}</span>
                  </div>
                </div>
                <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 pt-1">
                  <input
                    value={approvalComment}
                    onChange={(e) => setApprovalComment(e.target.value)}
                    placeholder="填写审批备注…"
                    className="flex-1 px-3 py-1.5 text-xs rounded-xl border-2 border-ink/30 focus:border-ink outline-none bg-cream/60"
                  />
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => onApprove(true, approvalComment)}
                      className="cartoon-btn px-3.5 py-1.5 bg-mint text-white text-xs hover:bg-emerald-500"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      批准执行并复检
                    </button>
                    <button
                      onClick={() => onApprove(false, approvalComment || '暂缓执行，转人工处理')}
                      className="cartoon-btn px-3 py-1.5 bg-white text-coral text-xs hover:bg-rose-50"
                    >
                      <XCircle className="w-3.5 h-3.5" />
                      驳回
                    </button>
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Approval Receipt */}
          {state.approvalResult && (
            <div
              className={`animate-pop p-3 rounded-xl border-2 border-ink flex items-center justify-between text-xs ${
                state.approvalResult.approved ? 'bg-emerald-50' : 'bg-rose-50'
              }`}
            >
              <div className="flex items-center gap-2 font-semibold">
                {state.approvalResult.approved ? (
                  <CheckCircle2 className="w-4 h-4 text-mint" />
                ) : (
                  <XCircle className="w-4 h-4 text-coral" />
                )}
                <span>
                  人工审批已{state.approvalResult.approved ? '批准执行' : '驳回'}：{state.approvalResult.comment}
                </span>
              </div>
              <span className="font-mono text-[10px] text-slate-500">{state.approvalResult.decidedAt}</span>
            </div>
          )}

          {/* Error Banner */}
          {state.errorMessage && (
            <div className="p-3 rounded-xl border-2 border-coral bg-rose-50 text-rose-900 text-xs flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 shrink-0 text-coral" />
              <span>{state.errorMessage}</span>
            </div>
          )}

          {/* Live Stream Timeline Cards */}
          <div className="space-y-2">
            {state.timeline.map((item) => {
              const isTool = item.event === 'tool_call'
              const isEvidence = item.event === 'evidence_added'
              const tc = isTool ? (item.payload as unknown as ToolCallPayload) : null
              const ev = isEvidence ? (item.payload.evidence as EvidenceItem | undefined) : null
              const isExpanded = Boolean(expandedIds[item.id])
              const hasDetails = isTool || item.event === 'snapshot_ready'

              return (
                <div
                  key={item.id}
                  className={`animate-pop rounded-xl border-2 p-2.5 transition-colors ${
                    isTool && tc?.sandbox_repaired
                      ? 'border-lilac bg-violet-50/50'
                      : isEvidence
                        ? 'border-emerald-400 bg-emerald-50/40'
                        : item.event === 'node_start'
                          ? 'border-slate-200 bg-slate-50/70'
                          : 'border-ink/25 bg-white'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div
                      className={`flex items-start gap-2 min-w-0 ${hasDetails ? 'cursor-pointer' : ''}`}
                      onClick={() => hasDetails && toggleExpand(item.id)}
                    >
                      <span className="mt-0.5 shrink-0">
                        {isTool ? (
                          tc?.tool_name === 'run_python_sandbox' ? (
                            <Box className="w-4 h-4 text-lilac" />
                          ) : (
                            <Wrench className="w-4 h-4 text-skyish" />
                          )
                        ) : isEvidence ? (
                          <CheckCircle2 className="w-4 h-4 text-mint" />
                        ) : (
                          <span className="inline-block w-2.5 h-2.5 mt-1 rounded-full bg-ink/70" />
                        )}
                      </span>
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-xs font-bold text-ink">{item.title}</span>
                          {tc?.sandbox_repaired && (
                            <span className="text-[10px] font-bold px-1.5 py-0.2 rounded-full bg-lilac text-white">
                              沙箱自修复 ×{tc.sandbox_attempts}
                            </span>
                          )}
                          {tc?.drain_stats && (
                            <span className="text-[10px] font-bold px-1.5 py-0.2 rounded-full bg-emerald-100 text-emerald-800">
                              {tc.drain_stats.line_count}行 → {tc.drain_stats.template_count}模板
                            </span>
                          )}
                        </div>
                        {item.subtitle && (
                          <p className="text-[11px] text-slate-600 mt-0.5 leading-snug">{item.subtitle}</p>
                        )}
                      </div>
                    </div>

                    <div className="flex items-center gap-1.5 shrink-0">
                      {(tc?.artifact_id || ev?.artifact_id) && (
                        <button
                          onClick={() => onInspectArtifact((tc?.artifact_id || ev?.artifact_id)!)}
                          className="text-[10px] font-mono font-bold px-2 py-0.5 rounded-lg bg-cream border border-ink/40 hover:bg-butter/40 flex items-center gap-1"
                        >
                          <FileCode2 className="w-3 h-3" />
                          Artifact
                        </button>
                      )}
                      <span className="text-[10px] font-mono text-slate-400">{item.ts}</span>
                      {hasDetails && (
                        <button onClick={() => toggleExpand(item.id)} className="text-slate-400 hover:text-ink">
                          {isExpanded ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                        </button>
                      )}
                    </div>
                  </div>

                  {/* Expanded Technical Details */}
                  {isExpanded && (
                    <div className="mt-2 pt-2 border-t border-slate-200/80 space-y-1.5 text-[11px] font-mono">
                      {tc?.sandbox_stderr && (
                        <div className="p-2 rounded-lg bg-amber-50 border border-amber-300 text-amber-900">
                          🔄 自修复轨迹：{tc.sandbox_stderr}
                        </div>
                      )}
                      <pre className="p-2 rounded-lg bg-slate-900 text-slate-100 overflow-x-auto text-[10px] leading-relaxed">
                        {JSON.stringify(isTool ? tc?.args : item.payload, null, 2)}
                      </pre>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </div>
      )}
    </section>
  )
}
