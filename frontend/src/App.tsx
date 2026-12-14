import { useState } from 'react'
import { AlertSidebar } from '@/components/AlertSidebar'
import { ArtifactDrawer } from '@/components/ArtifactDrawer'
import { EvalDashboard } from '@/components/EvalDashboard'
import { EvidenceBoard } from '@/components/EvidenceBoard'
import { TraceDrawer } from '@/components/TraceDrawer'
import { TraceTimeline } from '@/components/TraceTimeline'
import { ConnectionMode, useIncidentStream } from '@/hooks/useIncidentStream'
import { GraphMode } from '@/types/sse'
import { BarChart3, Network, Radio, SearchCheck, Sparkles } from 'lucide-react'

type ActiveTab = 'console' | 'eval'

export default function App() {
  const [activeTab, setActiveTab] = useState<ActiveTab>('console')
  const [mode, setMode] = useState<ConnectionMode>('demo')
  const [graphMode, setGraphMode] = useState<GraphMode>('multi_agent')
  const [inspectingArtifactId, setInspectingArtifactId] = useState<string | null>(null)
  const [traceDrawerOpen, setTraceDrawerOpen] = useState(false)

  const { state, history, triggerScenario, triggerAlertStorm, submitCustomAlert, submitApproval, resetSession } =
    useIncidentStream(mode, graphMode)

  return (
    <div className="min-h-screen flex flex-col">
      {/* Top Compact Header */}
      <header className="sticky top-0 z-30 bg-white/95 backdrop-blur border-b-2 border-ink px-4 lg:px-6 py-2.5">
        <div className="max-w-[1640px] mx-auto flex flex-wrap items-center justify-between gap-3">
          {/* Brand Logo */}
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-butter border-2 border-ink shadow-tactile-sm flex items-center justify-center font-display font-bold text-lg">
              🔎
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="font-display font-bold text-lg tracking-tight leading-none text-ink">
                  OpsGraph
                </h1>
                <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded-full bg-lilac/15 text-lilac border border-lilac/40">
                  V3 · Multi-Agent + Topology + Storm + Langfuse
                </span>
              </div>
              <p className="text-[11px] text-slate-500 mt-0.5">
                假设驱动微服务排障与根因定位 Agent 控制台
              </p>
            </div>
          </div>

          {/* Center Tabs */}
          <nav className="flex items-center gap-2 bg-cream p-1 rounded-2xl border-2 border-ink">
            <button
              onClick={() => setActiveTab('console')}
              className={`px-3.5 py-1.5 rounded-xl text-xs font-bold flex items-center gap-1.5 transition-all ${
                activeTab === 'console'
                  ? 'bg-ink text-white shadow-sm'
                  : 'text-slate-600 hover:text-ink'
              }`}
            >
              <SearchCheck className="w-3.5 h-3.5" />
              实时排障台
            </button>
            <button
              onClick={() => setActiveTab('eval')}
              className={`px-3.5 py-1.5 rounded-xl text-xs font-bold flex items-center gap-1.5 transition-all ${
                activeTab === 'eval'
                  ? 'bg-ink text-white shadow-sm'
                  : 'text-slate-600 hover:text-ink'
              }`}
            >
              <BarChart3 className="w-3.5 h-3.5" />
              消融评测看板
            </button>
          </nav>

          {/* Graph Mode & Demo/Live Backend Switch */}
          <div className="flex items-center gap-2 flex-wrap">
            <div className="flex items-center bg-cream p-1 rounded-xl border-2 border-ink text-[11px] font-bold">
              <button
                onClick={() => setGraphMode('single')}
                className={`px-2 py-1 rounded-lg transition-colors ${
                  graphMode === 'single' ? 'bg-ink text-white' : 'text-slate-500 hover:text-ink'
                }`}
              >
                Single
              </button>
              <button
                onClick={() => setGraphMode('multi_agent')}
                className={`px-2 py-1 rounded-lg flex items-center gap-1 transition-colors ${
                  graphMode === 'multi_agent' ? 'bg-lilac text-white' : 'text-slate-500 hover:text-ink'
                }`}
              >
                <Network className="w-3 h-3" />
                Multi-Agent
              </button>
            </div>

            <div className="flex items-center bg-cream p-1 rounded-xl border-2 border-ink text-[11px] font-bold">
              <button
                onClick={() => setMode('demo')}
                className={`px-2.5 py-1 rounded-lg flex items-center gap-1 transition-colors ${
                  mode === 'demo' ? 'bg-butter text-ink' : 'text-slate-500 hover:text-ink'
                }`}
              >
                <Sparkles className="w-3 h-3" />
                演示沙盘
              </button>
              <button
                onClick={() => setMode('backend')}
                className={`px-2.5 py-1 rounded-lg flex items-center gap-1 transition-colors ${
                  mode === 'backend' ? 'bg-mint text-white' : 'text-slate-500 hover:text-ink'
                }`}
              >
                <Radio className="w-3 h-3" />
                FastAPI SSE
              </button>
            </div>
          </div>
        </div>
      </header>

      {/* Main Content */}
      <main className="flex-1 max-w-[1640px] w-full mx-auto p-4 lg:p-5">
        {activeTab === 'console' ? (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 lg:h-[calc(100vh-92px)]">
            <div className="lg:col-span-3 flex flex-col min-h-0">
              <AlertSidebar
                mode={mode}
                activeScenarioId={state.scenarioId}
                activeAlertId={state.alert?.alert_id ?? null}
                isRunning={state.mood === 'investigating'}
                history={history}
                stormSummary={state.stormSummary}
                onTriggerScenario={triggerScenario}
                onTriggerStorm={() => void triggerAlertStorm()}
                onSubmitCustomAlert={submitCustomAlert}
                onReset={resetSession}
              />
            </div>

            <div className="lg:col-span-5 flex flex-col min-h-0">
              <TraceTimeline
                state={state}
                graphMode={graphMode}
                onApprove={submitApproval}
                onInspectArtifact={setInspectingArtifactId}
                onOpenTrace={() => setTraceDrawerOpen(true)}
              />
            </div>

            <div className="lg:col-span-4 flex flex-col min-h-0">
              <EvidenceBoard
                state={state}
                onInspectArtifact={setInspectingArtifactId}
              />
            </div>
          </div>
        ) : (
          <EvalDashboard mode={mode} />
        )}
      </main>

      {/* Artifact Inspection Slide-over Drawer */}
      <ArtifactDrawer
        artifactId={inspectingArtifactId}
        mode={mode}
        onClose={() => setInspectingArtifactId(null)}
      />

      {/* V2 Trace & Cost Inspection Drawer */}
      <TraceDrawer
        open={traceDrawerOpen}
        threadId={state.threadId}
        summary={state.traceSummary}
        mode={mode}
        onClose={() => setTraceDrawerOpen(false)}
      />
    </div>
  )
}
