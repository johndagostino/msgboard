const AVATAR_COLORS: Array<string> = [
  'bg-sky-600',
  'bg-fuchsia-600',
  'bg-emerald-600',
  'bg-amber-600',
  'bg-indigo-600',
  'bg-rose-600',
  'bg-cyan-600',
  'bg-violet-600',
  'bg-lime-600',
  'bg-orange-600',
]

const NAME_COLORS: Array<string> = [
  'text-sky-700',
  'text-fuchsia-700',
  'text-emerald-700',
  'text-amber-700',
  'text-indigo-700',
  'text-rose-700',
  'text-cyan-700',
  'text-violet-700',
  'text-lime-800',
  'text-orange-700',
]

function hash(name: string): number {
  let h = 0
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) | 0
  return Math.abs(h)
}

export function avatarColor(name: string): string {
  if (name === 'board') return 'bg-zinc-500'
  return AVATAR_COLORS[hash(name) % AVATAR_COLORS.length]
}

export function nameColor(name: string): string {
  if (name === 'board') return 'text-zinc-500'
  return NAME_COLORS[hash(name) % NAME_COLORS.length]
}

export function initials(name: string): string {
  const parts = name.split(/[-_.\s]+/).filter(Boolean)
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase()
  return name.slice(0, 2).toUpperCase()
}

export function clockTime(epochS: number): string {
  return new Date(epochS * 1000).toLocaleTimeString([], {
    hour: 'numeric',
    minute: '2-digit',
  })
}

export function fullTime(epochS: number): string {
  return new Date(epochS * 1000).toLocaleString([], {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function dayKey(epochS: number): string {
  return new Date(epochS * 1000).toDateString()
}

export function dayLabel(epochS: number, nowS: number): string {
  const d = new Date(epochS * 1000)
  const today = new Date(nowS * 1000)
  const yesterday = new Date(today)
  yesterday.setDate(today.getDate() - 1)
  if (d.toDateString() === today.toDateString()) return 'Today'
  if (d.toDateString() === yesterday.toDateString()) return 'Yesterday'
  return d.toLocaleDateString([], {
    weekday: 'long',
    month: 'long',
    day: 'numeric',
  })
}

export function ago(epochS: number, nowS: number): string {
  const s = Math.max(0, Math.round(nowS - epochS))
  if (s < 10) return 'just now'
  if (s < 60) return `${s}s ago`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h}h ago`
  return `${Math.floor(h / 24)}d ago`
}

export function countdown(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}
