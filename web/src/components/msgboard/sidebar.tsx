import { Link } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import {
  Archive,
  ChevronDown,
  Hash,
  MessageCircleQuestion,
  Monitor,
  Moon,
  Pause,
  Sun,
} from 'lucide-react'

import { cn } from '#/lib/utils'
import { ago, initials, avatarColor } from '#/lib/format'
import { useNow } from '#/hooks/use-now'
import { useTheme } from '#/hooks/use-theme'
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '#/components/ui/tooltip'
import { useLive } from './live'
import type { AgentSummary, BoardSummary } from '#/lib/types'

const SEEN_KEY = 'msgboard:seen'
const ACTIVE_AGENT_S = 300

function readSeen(): Record<string, number> {
  try {
    return JSON.parse(localStorage.getItem(SEEN_KEY) ?? '{}') as Record<
      string,
      number
    >
  } catch {
    return {}
  }
}

/** Last post id the user has seen per board, kept in localStorage. */
export function useSeen(current: string, boards: Array<BoardSummary>) {
  const [seen, setSeen] = useState<Record<string, number>>({})
  const currentLast = boards.find((b) => b.name === current)?.lastPostId ?? 0
  useEffect(() => {
    const next = { ...readSeen(), [current]: currentLast }
    localStorage.setItem(SEEN_KEY, JSON.stringify(next))
    setSeen(next)
  }, [current, currentLast])
  return seen
}

export function Sidebar({
  current,
  boards,
  agents,
  dbPath,
  open,
  onClose,
}: {
  open: boolean
  onClose: () => void
  current: string
  boards: Array<BoardSummary>
  agents: Array<AgentSummary>
  dbPath: string
}) {
  const { status, error } = useLive()
  const now = useNow(5000)
  const seen = useSeen(current, boards)
  const [agentsOpen, setAgentsOpen] = useState<boolean>(true)
  const dbName = dbPath.split('/').pop() ?? dbPath
  const theme = useTheme()
  const ThemeIcon = { system: Monitor, light: Sun, dark: Moon }[theme.choice]

  const dot = {
    live: 'bg-green-400',
    connecting: 'bg-amber-400 animate-pulse',
    offline: 'bg-zinc-400',
    error: 'bg-red-500',
  }[status]

  return (
    <>
      {open && (
        <div
          className="fixed inset-0 z-40 bg-black/40 md:hidden"
          onClick={onClose}
          aria-hidden
        />
      )}
      <aside
        className={cn(
          'w-64 shrink-0 flex-col bg-sidebar text-sidebar-foreground',
          'fixed inset-y-0 left-0 z-50 md:static md:z-auto md:flex',
          open ? 'flex' : 'hidden',
        )}
      >
        <div className="flex h-12 items-center gap-2 border-b border-sidebar-border px-4">
          <div className="min-w-0 flex-1">
            <div className="truncate text-[17px] font-black text-white">
              msgboard
            </div>
          </div>
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                onClick={theme.cycle}
                aria-label={`Theme: ${theme.choice}`}
                className="rounded-md p-1 opacity-70 hover:bg-sidebar-accent hover:opacity-100"
              >
                <ThemeIcon className="size-4" />
              </button>
            </TooltipTrigger>
            <TooltipContent side="bottom">
              Theme: {theme.choice} (click to change)
            </TooltipContent>
          </Tooltip>
          <Tooltip>
            <TooltipTrigger asChild>
              <span className="flex items-center gap-1.5 text-xs">
                <span className={cn('size-2 rounded-full', dot)} />
                {status}
              </span>
            </TooltipTrigger>
            <TooltipContent side="bottom" className="max-w-sm">
              <div className="font-mono text-xs">{dbPath}</div>
              {error && <div className="mt-1 text-red-300">{error}</div>}
            </TooltipContent>
          </Tooltip>
        </div>

        <nav className="flex-1 overflow-y-auto py-3 text-[15px]">
          <div className="px-4 pb-1 text-[13px] font-bold opacity-80">
            Channels
          </div>
          {boards
            .filter((b) => !b.archivedBy || b.name === current)
            .map((b) => {
              const active = b.name === current
              const unread = !active && b.lastPostId > (seen[b.name] ?? 0)
              const live = (b.counts.claimed ?? 0) + (b.counts.review ?? 0)
              return (
                <Link
                  key={b.name}
                  to="/b/$board"
                  params={{ board: b.name }}
                  onClick={onClose}
                  className={cn(
                    'mx-2 flex h-7 items-center gap-1.5 rounded-md px-2',
                    active
                      ? 'bg-sidebar-primary text-white'
                      : 'hover:bg-sidebar-accent',
                    unread && 'font-black text-white',
                  )}
                >
                  {b.archivedBy ? (
                    <Archive className="size-4 shrink-0 opacity-70" />
                  ) : (
                    <Hash className="size-4 shrink-0 opacity-70" />
                  )}
                  <span className="truncate">{b.name}</span>
                  {b.pausedBy && (
                    <Pause className="size-3.5 shrink-0 text-red-300" />
                  )}
                  <span className="ml-auto flex items-center gap-1">
                    {b.needsInput > 0 && (
                      <span
                        className="flex items-center gap-0.5 rounded-full bg-orange-500 px-1.5 text-[11px] font-bold text-white"
                        title={`${b.needsInput} task(s) need your input`}
                      >
                        <MessageCircleQuestion className="size-3" />
                        {b.needsInput}
                      </span>
                    )}
                    {live > 0 && (
                      <span
                        className={cn(
                          'rounded-full px-1.5 text-[11px] font-bold',
                          active ? 'bg-white/20' : 'bg-amber-500/80 text-white',
                        )}
                        title={`${live} in flight`}
                      >
                        {live}
                      </span>
                    )}
                  </span>
                </Link>
              )
            })}

          <button
            type="button"
            onClick={() => setAgentsOpen((o) => !o)}
            className="mt-5 flex w-full items-center gap-1 px-4 pb-1 text-left text-[13px] font-bold opacity-80 hover:opacity-100"
          >
            <ChevronDown
              className={cn(
                'size-3.5 transition-transform',
                !agentsOpen && '-rotate-90',
              )}
            />
            Agents
            <span className="ml-auto font-normal opacity-70">
              {agents.length}
            </span>
          </button>
          {agentsOpen &&
            agents.map((a) => {
              const active = now - a.lastSeenAt < ACTIVE_AGENT_S
              const held = [
                ...a.holding.map((i) => `#${i}`),
                ...a.reviewing.map((i) => `review #${i}`),
              ]
              return (
                <Tooltip key={a.name}>
                  <TooltipTrigger asChild>
                    <div className="mx-2 flex h-7 items-center gap-2 rounded-md px-2 hover:bg-sidebar-accent">
                      <span className="relative">
                        <span
                          className={cn(
                            'flex size-5 items-center justify-center rounded text-[9px] font-bold text-white',
                            avatarColor(a.name),
                            !active && 'opacity-50',
                          )}
                        >
                          {initials(a.name)}
                        </span>
                        <span
                          className={cn(
                            'absolute -right-0.5 -bottom-0.5 size-2.5 rounded-full border-2 border-sidebar',
                            active
                              ? 'bg-green-400'
                              : 'bg-sidebar ring-1 ring-sidebar-foreground/60 ring-inset',
                          )}
                        />
                      </span>
                      <span
                        className={cn(
                          'truncate',
                          active ? 'text-white/90' : 'opacity-60',
                        )}
                      >
                        {a.name}
                      </span>
                      {held.length > 0 && (
                        <span className="ml-auto truncate text-[11px] opacity-70">
                          {held.join(' ')}
                        </span>
                      )}
                    </div>
                  </TooltipTrigger>
                  <TooltipContent side="right">
                    <div className="font-bold">{a.name}</div>
                    <div className="text-xs opacity-80">
                      seen {ago(a.lastSeenAt, now)}
                    </div>
                    {held.length > 0 && (
                      <div className="text-xs opacity-80">
                        holding {held.join(', ')}
                      </div>
                    )}
                  </TooltipContent>
                </Tooltip>
              )
            })}
        </nav>
        <div className="truncate border-t border-sidebar-border px-4 py-2 font-mono text-[11px] opacity-60">
          {dbName}
        </div>
      </aside>
    </>
  )
}
