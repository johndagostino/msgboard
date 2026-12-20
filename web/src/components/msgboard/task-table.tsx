import { Link } from '@tanstack/react-router'
import { Flag } from 'lucide-react'

import { cn } from '#/lib/utils'
import { useNow } from '#/hooks/use-now'
import {
  InputBadge,
  LeaseClock,
  StatusBadge,
  Who,
  isBlocked,
  isPaused,
  needsInput,
} from './bits'
import type { TaskSummary } from '#/lib/types'

const ORDER: Record<string, number> = {
  claimed: 0,
  review: 1,
  open: 2,
  done: 3,
  abandoned: 4,
}

/** Tasks waiting on a person's answer sort first: they need someone to act. */
function sortKey(t: TaskSummary): [number, number, number] {
  return [
    needsInput(t) ? -1 : (ORDER[t.status] ?? 9),
    isPaused(t) ? 2 : isBlocked(t) ? 1 : 0,
    t.id,
  ]
}

/** Every word must appear in the task's number, key, title, agents or paths. */
export function matchesFilter(t: TaskSummary, filter: string): boolean {
  const words = filter.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return true
  const text = [
    `#${t.id}`,
    t.key ?? '',
    t.title,
    t.claimedBy ?? '',
    t.reviewer ?? '',
    t.createdBy,
    ...t.paths,
  ]
    .join(' ')
    .toLowerCase()
  return words.every((w) => text.includes(w))
}

export function TaskTable({
  board,
  tasks,
  hideDone,
  selectedTask,
  filter,
}: {
  board: string
  tasks: Array<TaskSummary>
  hideDone: boolean
  filter: string
  selectedTask: number | undefined
}) {
  const now = useNow()
  const rows = tasks
    .filter(
      (t) => !(hideDone && (t.status === 'done' || t.status === 'abandoned')),
    )
    .filter((t) => matchesFilter(t, filter))
    .sort((a, b) => {
      const ka = sortKey(a)
      const kb = sortKey(b)
      return ka[0] - kb[0] || ka[1] - kb[1] || ka[2] - kb[2]
    })

  return (
    <div className="flex-1 overflow-y-auto">
      <table className="w-full text-sm">
        <thead className="sticky top-0 z-10 bg-background text-left text-xs text-muted-foreground shadow-[0_1px_0_var(--border)]">
          <tr>
            <th className="w-14 py-2 pr-2 pl-5 text-right font-bold">#</th>
            <th className="w-28 px-2 font-bold">status</th>
            <th className="w-48 px-2 font-bold">agent / waiting on</th>
            <th className="w-16 px-2 text-right font-bold">lease</th>
            <th className="px-2 font-bold">task</th>
            <th className="w-20 pr-5 pl-2 text-right font-bold">replies</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((t) => {
            const faded = t.status === 'done' || t.status === 'abandoned'
            return (
              <tr
                key={t.id}
                className={cn(
                  'border-b border-border/60 hover:bg-zinc-50',
                  selectedTask === t.id && 'bg-amber-50/70',
                )}
              >
                <td className="py-2 pr-2 pl-5 text-right font-bold tabular-nums">
                  {t.id}
                </td>
                <td className="px-2">
                  <span className="flex flex-wrap items-center gap-1">
                    <StatusBadge task={t} />
                    <InputBadge task={t} />
                  </span>
                </td>
                <td className="truncate px-2">
                  <Who task={t} />
                </td>
                <td className="px-2 text-right">
                  <LeaseClock task={t} now={now} />
                </td>
                <td className="max-w-0 px-2">
                  <Link
                    to="/b/$board"
                    params={{ board }}
                    search={(s) => ({ ...s, task: t.id })}
                    className={cn(
                      'block truncate hover:underline',
                      faded && 'text-muted-foreground',
                    )}
                  >
                    {t.key && (
                      <span className="font-bold text-cyan-700">{t.key} </span>
                    )}
                    {t.title}
                    {t.signals.map((s) => (
                      <span
                        key={s}
                        className="ml-2 text-xs text-muted-foreground"
                      >
                        <Flag className="inline size-3" /> {s}
                      </span>
                    ))}
                    {t.spawnedFrom && (
                      <span className="ml-2 text-xs text-muted-foreground">
                        ↳#{t.spawnedFrom}
                      </span>
                    )}
                  </Link>
                </td>
                <td className="pr-5 pl-2 text-right text-muted-foreground tabular-nums">
                  {t.replyCount || ''}
                </td>
              </tr>
            )
          })}
          {rows.length === 0 && (
            <tr>
              <td colSpan={6} className="px-5 py-8 text-muted-foreground">
                No tasks.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}
