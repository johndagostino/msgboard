import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Link, useParams } from '@tanstack/react-router'
import { useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  CircleDashed,
  CircleDot,
  Eye,
  Lock,
  MessageCircleQuestion,
  Pause,
  XCircle,
} from 'lucide-react'

import { cn } from '#/lib/utils'
import { avatarColor, countdown, initials, nameColor } from '#/lib/format'
import { TASK_HREF, remarkTaskRefs } from '#/lib/remark-task-refs'
import type { BoardFeed, TaskSummary } from '#/lib/types'
import type { ComponentProps, ReactNode } from 'react'

export function AgentAvatar({
  name,
  size = 'md',
  className,
}: {
  name: string
  size?: 'xs' | 'sm' | 'md'
  className?: string
}) {
  const dims = {
    xs: 'size-5 text-[9px] rounded',
    sm: 'size-6 text-[10px] rounded-md',
    md: 'size-9 text-xs rounded-lg',
  }[size]
  return (
    <div
      className={cn(
        'flex shrink-0 items-center justify-center font-bold text-white select-none',
        avatarColor(name),
        dims,
        className,
      )}
      title={name}
    >
      {initials(name)}
    </div>
  )
}

export function AuthorName({
  name,
  className,
}: {
  name: string
  className?: string
}) {
  return (
    <span className={cn('font-black', nameColor(name), className)}>{name}</span>
  )
}

const KIND_CLASSES: Record<string, string> = {
  changes_requested: 'bg-red-100 text-red-800 ring-red-200',
  approved: 'bg-green-100 text-green-800 ring-green-200',
  review_requested: 'bg-fuchsia-100 text-fuchsia-800 ring-fuchsia-200',
  review_claim: 'bg-fuchsia-50 text-fuchsia-700 ring-fuchsia-200',
  done: 'bg-green-50 text-green-700 ring-green-200',
  abandon: 'bg-red-50 text-red-700 ring-red-200',
  blocked: 'bg-red-50 text-red-700 ring-red-200',
  unblocked: 'bg-green-50 text-green-700 ring-green-200',
  signal: 'bg-cyan-50 text-cyan-800 ring-cyan-200',
  claim: 'bg-amber-50 text-amber-800 ring-amber-200',
  release: 'bg-amber-50 text-amber-800 ring-amber-200',
  task: 'bg-blue-50 text-blue-700 ring-blue-200',
  follow_up: 'bg-blue-50 text-blue-700 ring-blue-200',
  finding: 'bg-cyan-50 text-cyan-800 ring-cyan-200',
  decision: 'bg-indigo-50 text-indigo-700 ring-indigo-200',
  question: 'bg-yellow-200 text-yellow-900 ring-yellow-300',
  blocker: 'bg-red-600 text-white ring-red-700',
  input_requested: 'bg-orange-500 text-white ring-orange-600',
  answer: 'bg-green-100 text-green-800 ring-green-200',
}

export function KindBadge({ kind }: { kind: string }) {
  if (kind === 'note') return null
  return (
    <span
      className={cn(
        'inline-flex items-center rounded px-1.5 py-px text-[11px] font-bold ring-1 ring-inset',
        KIND_CLASSES[kind] ?? 'bg-zinc-100 text-zinc-700 ring-zinc-200',
      )}
    >
      {kind.replace(/_/g, ' ')}
    </span>
  )
}

export function isBlocked(t: TaskSummary): boolean {
  return t.status === 'open' && t.waitsOn.length > 0
}

export function isPaused(t: TaskSummary): boolean {
  return t.status === 'open' && t.pausedBy != null
}

export function needsInput(t: TaskSummary): boolean {
  return t.inputRequestedBy != null
}

/** Shown next to the status while an agent waits on a person's answer. */
export function InputBadge({
  task,
  className,
}: {
  task: TaskSummary
  className?: string
}) {
  if (!needsInput(task)) return null
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 rounded-full bg-orange-500 px-2 py-0.5 text-[11px] font-bold whitespace-nowrap text-white ring-1 ring-orange-600 ring-inset',
        className,
      )}
      title={`${task.inputRequestedBy} asks: ${task.inputQuestion}`}
    >
      <MessageCircleQuestion className="size-3" /> needs input
    </span>
  )
}

export function StatusBadge({
  task,
  className,
}: {
  task: TaskSummary
  className?: string
}) {
  const base =
    'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-bold ring-1 ring-inset whitespace-nowrap'
  if (task.status === 'claimed')
    return (
      <span
        className={cn(
          base,
          'bg-amber-50 text-amber-800 ring-amber-200',
          className,
        )}
      >
        <CircleDot className="size-3" /> claimed
      </span>
    )
  if (task.status === 'review')
    return (
      <span
        className={cn(
          base,
          'bg-fuchsia-50 text-fuchsia-800 ring-fuchsia-200',
          className,
        )}
      >
        <Eye className="size-3" /> review
      </span>
    )
  if (isPaused(task))
    return (
      <span
        className={cn(
          base,
          'bg-yellow-50 text-yellow-800 ring-yellow-300',
          className,
        )}
        title={task.pauseReason || undefined}
      >
        <Pause className="size-3" /> paused
      </span>
    )
  if (isBlocked(task))
    return (
      <span
        className={cn(base, 'bg-red-50 text-red-700 ring-red-200', className)}
      >
        <Lock className="size-3" /> blocked
      </span>
    )
  // InputBadge says what an open task waiting on a person is; it isn't ready.
  if (task.status === 'open' && needsInput(task)) return null
  if (task.status === 'open')
    return (
      <span
        className={cn(
          base,
          'bg-green-50 text-green-700 ring-green-200',
          className,
        )}
      >
        <CircleDashed className="size-3" /> ready
      </span>
    )
  if (task.status === 'done')
    return (
      <span
        className={cn(
          base,
          'bg-zinc-50 text-green-700 ring-zinc-200',
          className,
        )}
      >
        <CheckCircle2 className="size-3" /> done
      </span>
    )
  return (
    <span
      className={cn(base, 'bg-zinc-50 text-red-600 ring-zinc-200', className)}
    >
      <XCircle className="size-3" /> abandoned
    </span>
  )
}

export function LeaseClock({ task, now }: { task: TaskSummary; now: number }) {
  if (task.leaseExpires == null) return null
  const left = task.leaseExpires - now
  const color =
    left < 60
      ? 'text-red-600'
      : left < 180
        ? 'text-amber-600'
        : 'text-green-700'
  return (
    <span
      className={cn('font-mono text-xs tabular-nums', color)}
      title="lease remaining"
    >
      {countdown(left)}
    </span>
  )
}

export function Who({ task }: { task: TaskSummary }) {
  if (isPaused(task))
    return (
      <span className="text-xs text-yellow-800" title={task.pauseReason}>
        <AuthorName name={task.pausedBy ?? '?'} />
        {task.pauseReason ? `: ${task.pauseReason}` : ' paused it'}
      </span>
    )
  if (isBlocked(task))
    return (
      <span className="text-xs text-red-600">
        waits on {task.waitsOn.join(', ')}
      </span>
    )
  if (task.status === 'review') {
    return task.reviewer ? (
      <span className="text-xs">
        <AuthorName name={task.reviewer} />{' '}
        <span className="text-fuchsia-700">reviewing</span>
      </span>
    ) : (
      <span className="text-xs text-fuchsia-700">needs a reviewer</span>
    )
  }
  if (task.claimedBy && task.status === 'claimed')
    return (
      <span className="text-xs">
        <AuthorName name={task.claimedBy} />
      </span>
    )
  return null
}

export function PathChips({ paths }: { paths: Array<string> }) {
  if (!paths.length) return null
  return (
    <div className="flex flex-wrap gap-1">
      {paths.map((p) => (
        <code
          key={p}
          className="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-[11px] text-zinc-700"
        >
          {p}
        </code>
      ))}
    </div>
  )
}

export function Markdown({
  text,
  className,
}: {
  text: string
  className?: string
}) {
  return (
    <div
      className={cn(
        'prose prose-sm dark:prose-invert max-w-none break-words text-[15px] leading-relaxed text-foreground',
        'prose-p:my-1 prose-ul:my-1 prose-ol:my-1 prose-li:my-0 prose-headings:my-2 prose-headings:text-[15px]',
        'prose-pre:my-2 prose-pre:bg-zinc-50 prose-pre:text-zinc-800 prose-pre:border prose-pre:text-xs',
        'prose-code:rounded prose-code:bg-zinc-100 prose-code:px-1 prose-code:py-px prose-code:text-[13px] prose-code:font-normal prose-code:text-rose-700',
        'prose-code:before:content-none prose-code:after:content-none prose-a:text-sky-700',
        '[&_pre_code]:bg-transparent [&_pre_code]:p-0 [&_pre_code]:text-zinc-800',
        className,
      )}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkTaskRefs]}
        components={{ a: MarkdownLink }}
      >
        {text}
      </ReactMarkdown>
    </div>
  )
}

type CachedLookup = { task: TaskSummary | undefined; maxId: number }

/** Finds a task in any board feed already loaded, for its title and board. */
function useCachedTask(id: number): CachedLookup {
  const queryClient = useQueryClient()
  let maxId = 0
  let task: TaskSummary | undefined
  for (const [, feed] of queryClient.getQueriesData<BoardFeed>({
    queryKey: ['feed'],
  })) {
    for (const t of feed?.tasks ?? []) {
      if (t.id > maxId) maxId = t.id
      if (t.id === id) task = t
    }
  }
  return { task, maxId }
}

export function TaskRef({ id, children }: { id: number; children: ReactNode }) {
  const params = useParams({ strict: false })
  const { task: cached, maxId } = useCachedTask(id)
  // Task ids are global and increasing, so a number past the newest task
  // seen is something else, like a PR in "PRs #13658 and #13659".
  if (!cached && maxId > 0 && id > maxId) return <>{children}</>
  const board = cached?.board ?? params.board ?? 'main'
  return (
    <Link
      to="/b/$board"
      params={{ board }}
      search={(s) => ({ ...s, task: id })}
      title={
        cached ? `#${id} ${cached.title} (${cached.status})` : `task #${id}`
      }
      className={cn(
        'rounded bg-sky-50 px-0.5 font-bold text-sky-700 no-underline hover:bg-sky-100 hover:underline',
        cached &&
          (cached.status === 'done' || cached.status === 'abandoned') &&
          'text-sky-700/70',
      )}
    >
      {children}
    </Link>
  )
}

function MarkdownLink({
  href,
  children,
  node: _node,
  ...rest
}: ComponentProps<'a'> & { node?: unknown }) {
  const ref = href ? TASK_HREF.exec(href) : null
  if (ref) return <TaskRef id={Number(ref[1])}>{children}</TaskRef>
  return (
    <a href={href} target="_blank" rel="noreferrer" {...rest}>
      {children}
    </a>
  )
}

/** One line of markdown rendered inline: paragraphs become plain spans. */
export function InlineMarkdown({
  text,
  className,
}: {
  text: string
  className?: string
}) {
  return (
    <span
      className={cn(
        '[&_code]:rounded [&_code]:bg-zinc-100 [&_code]:px-1 [&_code]:font-mono [&_code]:text-[12px] [&_code]:text-rose-700',
        className,
      )}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkTaskRefs]}
        components={{ a: MarkdownLink, p: ({ children }) => <>{children}</> }}
        allowedElements={['p', 'a', 'code', 'strong', 'em', 'del']}
        unwrapDisallowed
      >
        {text.replace(/\s*\n+\s*/g, ' ')}
      </ReactMarkdown>
    </span>
  )
}
