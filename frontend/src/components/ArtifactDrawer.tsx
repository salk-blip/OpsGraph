import { useEffect, useState } from 'react'
import { DEMO_SCENARIOS } from '@/data/mockScenarios'
import { ConnectionMode } from '@/hooks/useIncidentStream'
import { FileCode2, X } from 'lucide-react'

interface ArtifactDrawerProps {
  artifactId: string | null
  mode: ConnectionMode
  onClose: () => void
}

export function ArtifactDrawer({ artifactId, mode, onClose }: ArtifactDrawerProps) {
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!artifactId) return

    if (mode === 'demo') {
      for (const sc of DEMO_SCENARIOS) {
        if (sc.artifacts[artifactId]) {
          setTitle(sc.artifacts[artifactId].title)
          setContent(sc.artifacts[artifactId].content)
          return
        }
      }
      setTitle(`Artifact ${artifactId}`)
      setContent('演示模式下未找到该 Artifact 样本内容。')
      return
    }

    let cancelled = false
    setLoading(true)
    fetch(`/api/v1/artifacts/${artifactId}`)
      .then((res) => (res.ok ? res.text() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then((text) => {
        if (!cancelled) {
          setTitle(`Artifact · ${artifactId}`)
          setContent(text)
        }
      })
      .catch((err: Error) => {
        if (!cancelled) {
          setTitle(`Artifact 读取失败`)
          setContent(err.message)
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [artifactId, mode])

  if (!artifactId) return null

  return (
    <div className="fixed inset-0 z-50 bg-ink/40 backdrop-blur-[2px] flex justify-end" onClick={onClose}>
      <div
        className="w-full max-w-2xl bg-cream border-l-2 border-ink h-full flex flex-col shadow-2xl animate-pop"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-4 bg-white border-b-2 border-ink flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <span className="w-8 h-8 rounded-xl bg-butter/50 border-2 border-ink flex items-center justify-center">
              <FileCode2 className="w-4 h-4 text-ink" />
            </span>
            <div className="min-w-0">
              <h3 className="font-display font-bold text-sm truncate">{title || '原始落盘 Artifact'}</h3>
              <p className="font-mono text-[10px] text-slate-500 truncate">ID: {artifactId}</p>
            </div>
          </div>
          <button onClick={onClose} className="cartoon-btn p-1.5 bg-white hover:bg-slate-100">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex-1 overflow-auto p-5">
          {loading ? (
            <div className="text-xs text-slate-500">正在加载原始 Artifact 数据…</div>
          ) : (
            <pre className="p-4 rounded-2xl bg-slate-900 text-slate-100 border-2 border-ink font-mono text-xs leading-relaxed whitespace-pre-wrap break-all">
              {content}
            </pre>
          )}
        </div>
      </div>
    </div>
  )
}
