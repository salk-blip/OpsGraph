import { BotMood } from '@/types/sse'

interface OpsBotMascotProps {
  mood: BotMood
  size?: 'sm' | 'md' | 'lg'
  speech?: string
}

const MOOD_COPY: Record<BotMood, { label: string; badgeBg: string; defaultSpeech: string }> = {
  idle: {
    label: '待命中',
    badgeBg: 'bg-sky-100 text-sky-800',
    defaultSpeech: '随时待命！点左侧任意故障，看我怎么剥离表象抓根因~',
  },
  investigating: {
    label: '取证排查中',
    badgeBg: 'bg-violet-100 text-violet-800',
    defaultSpeech: '正在交叉核验指标、Drain3 日志与沙箱计算结果…',
  },
  waiting_approval: {
    label: '等你审批',
    badgeBg: 'bg-amber-100 text-amber-900',
    defaultSpeech: '高危止损命令已锁在安全门禁！请人类大人核对后点击批准。',
  },
  resolved: {
    label: '排障闭环',
    badgeBg: 'bg-emerald-100 text-emerald-800',
    defaultSpeech: '搞定收工！证据链 100% 核验通过，指标已恢复健康。',
  },
  error: {
    label: '连接异常',
    badgeBg: 'bg-rose-100 text-rose-800',
    defaultSpeech: '哎呀后端还没启动，可以先切到“演示沙盘”模式体验哦！',
  },
}

export function OpsBotMascot({ mood, size = 'md', speech }: OpsBotMascotProps) {
  const dim = size === 'sm' ? 46 : size === 'lg' ? 76 : 58
  const meta = MOOD_COPY[mood]
  const bodyColor =
    mood === 'resolved'
      ? '#D1FAE5'
      : mood === 'waiting_approval'
        ? '#FEF3C7'
        : mood === 'error'
          ? '#FFE4E6'
          : '#E0F2FE'
  const antennaDot =
    mood === 'investigating'
      ? '#8B5CF6'
      : mood === 'waiting_approval'
        ? '#F59E0B'
        : mood === 'resolved'
          ? '#10B981'
          : mood === 'error'
            ? '#FF6B4A'
            : '#3B82F6'

  return (
    <div className="flex items-center gap-3">
      <div
        className={`relative shrink-0 ${mood === 'investigating' ? 'animate-wiggle' : 'animate-float'}`}
        style={{ width: dim, height: dim }}
      >
        <svg viewBox="0 0 88 88" fill="none" xmlns="http://www.w3.org/2000/svg" className="w-full h-full">
          {/* Antenna */}
          <line x1="44" y1="18" x2="44" y2="9" stroke="#1E2433" strokeWidth="3.5" strokeLinecap="round" />
          <circle cx="44" cy="7.5" r="5" fill={antennaDot} stroke="#1E2433" strokeWidth="2.5" />
          {mood === 'investigating' && (
            <circle cx="44" cy="7.5" r="8.5" stroke={antennaDot} strokeWidth="1.5" strokeDasharray="3 3" opacity="0.7" />
          )}

          {/* Side ears */}
          <rect x="7" y="34" width="8" height="18" rx="4" fill="#FBBF24" stroke="#1E2433" strokeWidth="2.8" />
          <rect x="73" y="34" width="8" height="18" rx="4" fill="#FBBF24" stroke="#1E2433" strokeWidth="2.8" />

          {/* Main rounded head */}
          <rect x="14" y="18" width="60" height="52" rx="18" fill={bodyColor} stroke="#1E2433" strokeWidth="3.2" />

          {/* Detective cap brim */}
          <path d="M22 21C22 14 31 11 44 11C57 11 66 14 66 21H22Z" fill="#1E2433" />
          <path d="M18 22H70" stroke="#FF6B4A" strokeWidth="3.5" strokeLinecap="round" />

          {/* Visor screen */}
          <rect x="22" y="30" width="44" height="24" rx="9" fill="#1E2433" />

          {/* Eyes by mood */}
          {mood === 'resolved' ? (
            <>
              <path d="M30 43C32 39 36 39 38 43" stroke="#34D399" strokeWidth="3" strokeLinecap="round" />
              <path d="M50 43C52 39 56 39 58 43" stroke="#34D399" strokeWidth="3" strokeLinecap="round" />
            </>
          ) : mood === 'error' ? (
            <>
              <path d="M31 38L37 44M37 38L31 44" stroke="#FF6B4A" strokeWidth="2.8" strokeLinecap="round" />
              <path d="M51 38L57 44M57 38L51 44" stroke="#FF6B4A" strokeWidth="2.8" strokeLinecap="round" />
            </>
          ) : mood === 'waiting_approval' ? (
            <>
              <circle cx="34" cy="41" r="4.2" fill="#FBBF24" />
              <circle cx="54" cy="41" r="4.2" fill="#FBBF24" />
              <circle cx="35.3" cy="39.5" r="1.4" fill="#FFFFFF" />
              <circle cx="55.3" cy="39.5" r="1.4" fill="#FFFFFF" />
            </>
          ) : (
            <>
              <circle cx="34" cy="42" r="4.5" fill={mood === 'investigating' ? '#A78BFA' : '#60A5FA'} />
              <circle cx="54" cy="42" r="4.5" fill={mood === 'investigating' ? '#A78BFA' : '#60A5FA'} />
              <circle cx="35.5" cy="40.5" r="1.5" fill="#FFFFFF" />
              <circle cx="55.5" cy="40.5" r="1.5" fill="#FFFFFF" />
            </>
          )}

          {/* Cheek blushes */}
          <circle cx="25" cy="59" r="3" fill="#FDA4AF" opacity="0.8" />
          <circle cx="63" cy="59" r="3" fill="#FDA4AF" opacity="0.8" />

          {/* Mouth */}
          {mood === 'waiting_approval' ? (
            <circle cx="44" cy="61" r="2.8" fill="#1E2433" />
          ) : mood === 'error' ? (
            <path d="M38 63C40 59 48 59 50 63" stroke="#1E2433" strokeWidth="2.6" strokeLinecap="round" />
          ) : (
            <path d="M37 59C39.5 63.5 48.5 63.5 51 59" stroke="#1E2433" strokeWidth="2.8" strokeLinecap="round" />
          )}

          {/* Mini magnifying glass when investigating */}
          {mood === 'investigating' && (
            <g transform="translate(56, 52)">
              <circle cx="10" cy="10" r="8" fill="#FFFBEB" stroke="#1E2433" strokeWidth="2.8" />
              <line x1="16" y1="16" x2="23" y2="23" stroke="#FF6B4A" strokeWidth="4" strokeLinecap="round" />
            </g>
          )}
        </svg>
      </div>

      {speech !== undefined && (
        <div className="min-w-0">
          <div className="flex items-center gap-2 mb-0.5">
            <span className="font-display font-bold text-sm text-ink">OpsBot 小侦探</span>
            <span className={`text-[11px] font-bold px-2 py-0.5 rounded-full border border-ink/20 ${meta.badgeBg}`}>
              {meta.label}
            </span>
          </div>
          <p className="text-xs text-slate-600 leading-snug line-clamp-2">{speech || meta.defaultSpeech}</p>
        </div>
      )}
    </div>
  )
}
