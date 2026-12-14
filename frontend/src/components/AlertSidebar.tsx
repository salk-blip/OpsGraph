import { useState } from 'react'
import { AlertPayload, Severity, StormIngestResult } from '@/types/sse'
import { DEMO_SCENARIOS } from '@/data/mockScenarios'
import { ConnectionMode } from '@/hooks/useIncidentStream'
import { Flame, Play, RotateCcw, Send, ShieldCheck, Sparkles, Zap } from 'lucide-react'

interface AlertSidebarProps {
  mode: ConnectionMode
  activeScenarioId: string | null
  activeAlertId: string | null
  isRunning: boolean
  history: AlertPayload[]
  stormSummary: StormIngestResult | null
  onTriggerScenario: (scenarioId: string) => void
  onTriggerStorm: () => void
  onSubmitCustomAlert: (service: string, title: string, severity: Severity, description: string) => void
  onReset: () => void
}

const SEVERITY_STYLE: Record<AlertPayload['severity'], string> = {
  P0: 'bg-coral text-white',
  P1: 'bg-butter text-ink',
  P2: 'bg-sky-100 text-sky-900',
}

export function AlertSidebar({
  mode,
  activeScenarioId,
  activeAlertId,
  isRunning,
  history,
  stormSummary,
  onTriggerScenario,
  onTriggerStorm,
  onSubmitCustomAlert,
  onReset,
}: AlertSidebarProps) {
  const [showCustomForm, setShowCustomForm] = useState(false)
  const [customService, setCustomService] = useState('order-service')
  const [customTitle, setCustomTitle] = useState('')
  const [customSeverity, setCustomSeverity] = useState<Severity>('P1')
  const [customDesc, setCustomDesc] = useState('')

  const handleCustomSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!customTitle.trim()) return
    onSubmitCustomAlert(customService, customTitle, customSeverity, customDesc)
  }

  return (
    <aside className="flex flex-col gap-4 min-h-0">
      {/* Honest Scenario Replay / Live Alert Trigger Panel */}
      <section className="cartoon-card p-4">
        <div className="flex items-center justify-between mb-3">
          <div className="flex items-center gap-2">
            <span className="w-7 h-7 rounded-lg bg-coral/15 border-2 border-ink flex items-center justify-center text-coral">
              <Flame className="w-4 h-4" />
            </span>
            <div>
              <h2 className="font-display font-bold text-sm leading-tight">
                {mode === 'demo' ? '场景演示回放（离线剧本）' : '后端告警排障测试台'}
              </h2>
              <p className="text-[11px] text-slate-500">
                {mode === 'demo'
                  ? '演示 UI 流程；切右上角 FastAPI SSE 连真后端'
                  : '发送预设回放或任意自定义真实告警（零剧透）'}
              </p>
            </div>
          </div>
          {activeScenarioId && (
            <button
              onClick={onReset}
              className="text-xs px-2 py-1 rounded-lg border border-ink/25 hover:bg-slate-100 flex items-center gap-1 font-medium text-slate-600"
              title="重置排障台"
            >
              <RotateCcw className="w-3 h-3" />
              重置
            </button>
          )}
        </div>

        {/* Custom Arbitrary Real Alert Submission (Zero Pre-baked Answer) */}
        <div className="mb-2.5">
          <button
            type="button"
            onClick={() => setShowCustomForm((v) => !v)}
            className="w-full px-3 py-2 rounded-xl border-2 border-dashed border-ink/50 hover:border-ink bg-cream/70 text-xs font-bold text-ink flex items-center justify-between transition-colors"
          >
            <span className="flex items-center gap-1.5">
              <Send className="w-3.5 h-3.5 text-skyish" />
              手动提交任意真实告警（非预设）
            </span>
            <span className="text-[10px] font-mono text-slate-500">{showCustomForm ? '收起' : '展开'}</span>
          </button>

          {showCustomForm && (
            <form onSubmit={handleCustomSubmit} className="mt-2 p-3 rounded-xl bg-cream border-2 border-ink space-y-2 text-xs">
              <div className="grid grid-cols-3 gap-1.5">
                <input
                  value={customService}
                  onChange={(e) => setCustomService(e.target.value)}
                  placeholder="服务名"
                  className="col-span-2 px-2.5 py-1.5 rounded-lg border border-ink/40 bg-white font-mono text-[11px] outline-none focus:border-ink"
                  required
                />
                <select
                  value={customSeverity}
                  onChange={(e) => setCustomSeverity(e.target.value as Severity)}
                  className="px-2 py-1.5 rounded-lg border border-ink/40 bg-white font-bold text-[11px] outline-none focus:border-ink"
                >
                  <option value="P0">P0</option>
                  <option value="P1">P1</option>
                  <option value="P2">P2</option>
                </select>
              </div>
              <input
                value={customTitle}
                onChange={(e) => setCustomTitle(e.target.value)}
                placeholder="报警现象，如：/checkout 持续报 504 超时"
                className="w-full px-2.5 py-1.5 rounded-lg border border-ink/40 bg-white text-[11px] outline-none focus:border-ink"
                required
              />
              <input
                value={customDesc}
                onChange={(e) => setCustomDesc(e.target.value)}
                placeholder="可选补充说明（不剧透根因）"
                className="w-full px-2.5 py-1.5 rounded-lg border border-ink/40 bg-white text-[11px] outline-none focus:border-ink"
              />
              <button
                type="submit"
                disabled={isRunning}
                className="cartoon-btn w-full py-1.5 bg-skyish text-white text-xs hover:bg-blue-600"
              >
                <Send className="w-3.5 h-3.5" />
                发送给后端自主排查
              </button>
            </form>
          )}
        </div>

        <div className="space-y-2.5">
          {/* V3: 12-Alert Storm One-click Correlation */}
          <button
            onClick={onTriggerStorm}
            disabled={isRunning}
            className="w-full text-left p-3 rounded-xl border-2 border-ink bg-gradient-to-r from-amber-100 via-orange-50 to-rose-100 hover:brightness-95 shadow-tactile-sm active:translate-x-[2px] active:translate-y-[2px] active:shadow-none transition-all disabled:opacity-60"
          >
            <div className="flex items-center justify-between gap-2 mb-1">
              <span className="flex items-center gap-1.5 font-display font-bold text-[13px] text-ink">
                <Zap className="w-4 h-4 text-coral fill-coral" />
                模拟 12 条告警风暴降噪
              </span>
              <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-ink text-butter border border-ink">
                V3 风暴聚合
              </span>
            </div>
            <p className="text-[11px] text-slate-700 leading-snug">
              60s 滑动窗 + 拓扑连通分量归并，自动选举最深上游主告警拉起单次排障
            </p>
            {stormSummary && (
              <div className="mt-2 pt-1.5 border-t border-ink/20 flex items-center justify-between text-[10px] font-mono font-bold text-rose-900">
                <span>
                  {stormSummary.raw_count} 条告警 → {stormSummary.group_count} 组
                </span>
                <span className="px-1.5 py-0.5 rounded bg-mint text-white border border-ink">
                  降噪 -{(stormSummary.noise_reduction_ratio * 100).toFixed(1)}%
                </span>
              </div>
            )}
          </button>

          {DEMO_SCENARIOS.map((sc) => {
            const selected = activeScenarioId === sc.id
            return (
              <button
                key={sc.id}
                onClick={() => onTriggerScenario(sc.id)}
                disabled={isRunning}
                className={`w-full text-left p-3 rounded-xl border-2 border-ink transition-all duration-150 ${
                  selected
                    ? 'bg-amber-50 shadow-none translate-x-[2px] translate-y-[2px]'
                    : 'bg-white hover:bg-cream shadow-tactile-sm active:translate-x-[2px] active:translate-y-[2px] active:shadow-none'
                } disabled:opacity-60`}
              >
                <div className="flex items-center justify-between gap-2 mb-1">
                  <span className="flex items-center gap-1.5 font-display font-bold text-[13px] text-ink">
                    <span className="text-base">{sc.emoji}</span>
                    {sc.shortName}
                  </span>
                  <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full border border-ink ${sc.badgeColor}`}>
                    {sc.level}
                  </span>
                </div>
                <p className="text-[11px] text-slate-600 leading-relaxed mb-2">{sc.tagline}</p>
                <div className="flex items-center justify-between text-[11px] font-semibold text-sky-700">
                  <span className="font-mono text-[10px] text-slate-500">{sc.alert.service}</span>
                  <span className="inline-flex items-center gap-1">
                    <Play className="w-3 h-3 fill-current" />
                    {selected ? '重新排障' : '触发排障'}
                  </span>
                </div>
              </button>
            )
          })}
        </div>
      </section>

      {/* Alert Queue */}
      <section className="cartoon-card p-4 flex-1 min-h-0 flex flex-col">
        <div className="flex items-center justify-between mb-2.5">
          <h2 className="font-display font-bold text-sm flex items-center gap-1.5">
            <Sparkles className="w-4 h-4 text-lilac" />
            告警事件队列
          </h2>
          <span className="text-[11px] font-mono bg-slate-100 border border-ink/20 px-2 py-0.5 rounded-full">
            {history.length} 条
          </span>
        </div>

        <div className="space-y-2 overflow-y-auto pr-1 flex-1">
          {history.map((item) => {
            const isActive = activeAlertId === item.alert_id
            const linkedScenario = DEMO_SCENARIOS.find((s) => s.alert.alert_id === item.alert_id)
            return (
              <div
                key={item.alert_id}
                onClick={() => linkedScenario && !isRunning && onTriggerScenario(linkedScenario.id)}
                className={`p-2.5 rounded-xl border-2 transition-colors cursor-pointer ${
                  isActive
                    ? 'border-ink bg-sky-50/90'
                    : 'border-slate-200 hover:border-ink/60 bg-slate-50/60'
                }`}
              >
                <div className="flex items-center justify-between gap-2 mb-1">
                  <span className="font-mono text-[10px] font-bold text-slate-500">{item.alert_id}</span>
                  <span className={`text-[10px] font-bold px-1.5 py-0.2 rounded-md border border-ink ${SEVERITY_STYLE[item.severity]}`}>
                    {item.severity}
                  </span>
                </div>
                <p className="text-xs font-semibold text-ink leading-snug line-clamp-2">{item.title}</p>
                <div className="mt-1.5 flex items-center justify-between text-[10px] text-slate-500 font-mono">
                  <span>{item.service}</span>
                  <span>{item.labels.tier ?? 'prod'}</span>
                </div>
              </div>
            )
          })}
        </div>

        {/* Security Guardrail Mini Badge */}
        <div className="mt-3 pt-3 border-t-2 border-dashed border-slate-200 flex items-center gap-2 text-[11px] text-slate-600">
          <ShieldCheck className="w-4 h-4 text-mint shrink-0" />
          <span>只读 MCP 鉴权 · SQL 白名单 · 无网沙箱隔离已启用</span>
        </div>
      </section>
    </aside>
  )
}
