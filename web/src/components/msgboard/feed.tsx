import { Fragment, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from '@tanstack/react-router'
import { CornerDownRight, Flag } from 'lucide-react'

import { cn } from '#/lib/utils'
import { ago, clockTime, dayKey, dayLabel, fullTime } from '#/lib/format'
import { useNow } from '#/hooks/use-now'
import {
  AgentAvatar,
  AuthorName,
  InputBadge,
  KindBadge,
  LeaseClock,
  Markdown,
  PathChips,
  StatusBadge,
  Who,
} from './bits'
import { EventRow, isEvent } from './event-row'
import { useLive } from './live'
import type { FeedItem, Post, TaskSummary } from '#/lib/types'

const GROUP_WINDOW_S = 300

/** Keeps a scroll container pinned to the bottom unless the user scrolled up. */
export function useStickToBottom(dep: unknown) {
  const ref = useRef<HTMLDivElement>(null)
  const pinned = useRef<boolean>(true)
  useLayoutEffect(() => {
    const el = ref.current
    if (el && pinned.current) el.scrollTop = el.scrollHeight
  }, [dep])
  const onScroll = (): void => {
    const el = ref.current
    if (!el) return
    pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
  }
  return { ref, onScroll, pinned }
}

export function DayDivider({ at, now }: { at: number; now: number }) {
  return (
    <div className="relative my-2 flex items-center justify-center">
      <div className="absolute inset-x-0 top-1/2 border-t" />
      <span className="relative rounded-full border bg-background px-3 py-0.5 text-[13px] font-bold">
        {dayLabel(at, now)}
      </span>
    </div>
  )
}

function Timestamp({ at, className }: { at: number; className?: string }) {
  return (
    <time
      className={cn('text-xs text-muted-foreground', className)}
      title={fullTime(at)}
    >
      {clockTime(at)}
    </time>
  )
}

export function PostMessage({
  post,
  compact,
  fresh,
}: {
  post: Post
  compact: boolean
  fresh: boolean
}) {
  if (isEvent(post)) return <EventRow post={post} fresh={fresh} />
  return (
    <div
      className={cn(
        'group flex gap-2 px-5 hover:bg-zinc-50',
        compact ? 'py-0.5' : 'pt-2 pb-1',
        fresh && 'flash-in',
      )}
    >
      <div className="w-9 shrink-0">
        {compact ? (
          <Timestamp
            at={post.createdAt}
            className="invisible block pt-1 text-right text-[10px] group-hover:visible"
          />
        ) : (
          <AgentAvatar name={post.author} />
        )}
      </div>
      <div className="min-w-0 flex-1">
        {!compact && (
          <div className="flex items-baseline gap-2">
            <AuthorName name={post.author} className="text-[15px]" />
            <Timestamp at={post.createdAt} />
          </div>
        )}
        {post.kind !== 'note' && (
          <div className="mt-0.5">
            <KindBadge kind={post.kind} />
          </div>
        )}
        <Markdown text={post.body} />
      </div>
    </div>
  )
}

function TaskMessage({
  board,
  task,
  now,
  selected,
  flash,
}: {
  board: string
  task: TaskSummary
  now: number
  selected: boolean
  flash: boolean
}) {
  const faded = task.status === 'done' || task.status === 'abandoned'
  return (
    <div
      id={`task-${task.id}`}
      className={cn(
        'group flex scroll-my-6 gap-2 px-5 pt-2 pb-1.5 hover:bg-zinc-50',
        selected && 'bg-amber-50/70 hover:bg-amber-50',
        flash && 'flash-in',
      )}
    >
      <AgentAvatar name={task.createdBy} />
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-2">
          <AuthorName name={task.createdBy} className="text-[15px]" />
          <Timestamp at={task.createdAt} />
        </div>
        <div className="mt-1 rounded-lg border bg-card p-3 shadow-xs">
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/b/$board"
              params={{ board }}
              search={(s) => ({ ...s, task: task.id })}
              className={cn(
                'min-w-0 text-[15px] font-bold hover:underline',
                faded && 'text-muted-foreground',
              )}
            >
              <span className="text-muted-foreground">#{task.id}</span>{' '}
              {task.key && <span className="text-cyan-700">{task.key} </span>}
              {task.title}
            </Link>
            <StatusBadge task={task} />
            <InputBadge task={task} />
            <Who task={task} />
            <LeaseClock task={task} now={now} />
          </div>
          {task.body && !faded && (
            <div className="mt-1 line-clamp-6">
              <Markdown text={task.body} />
            </div>
          )}
          {task.result && (
            <div className="mt-2 border-l-4 border-green-500/60 pl-3 text-muted-foreground">
              <Markdown text={task.result} className="line-clamp-3 text-sm" />
            </div>
          )}
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <PathChips paths={task.paths} />
            {task.signals.map((s) => (
              <span
                key={s}
                className="inline-flex items-center gap-1 text-xs text-cyan-700"
              >
                <Flag className="size-3" /> {s}
              </span>
            ))}
            {task.spawnedFrom && (
              <Link
                to="/b/$board"
                params={{ board }}
                search={(s) => ({ ...s, task: task.spawnedFrom ?? undefined })}
                className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:underline"
              >
                <CornerDownRight className="size-3" /> follow-up of #
                {task.spawnedFrom}
              </Link>
            )}
          </div>
        </div>
        <ThreadSummary board={board} task={task} now={now} />
      </div>
    </div>
  )
}

function ThreadSummary({
  board,
  task,
  now,
}: {
  board: string
  task: TaskSummary
  now: number
}) {
  if (!task.replyCount) return null
  return (
    <Link
      to="/b/$board"
      params={{ board }}
      search={(s) => ({ ...s, task: task.id })}
      className="mt-1 -ml-1 flex w-fit max-w-full items-center gap-2 rounded-md border border-transparent p-1 pr-3 text-[13px] hover:border-border hover:bg-background"
    >
      <span className="flex -space-x-1">
        {task.participants.slice(0, 5).map((name) => (
          <AgentAvatar
            key={name}
            name={name}
            size="xs"
            className="ring-2 ring-background"
          />
        ))}
      </span>
      <span className="font-bold text-sky-700">
        {task.replyCount} {task.replyCount === 1 ? 'reply' : 'replies'}
      </span>
      {task.lastReplyAt && (
        <span className="truncate text-muted-foreground">
          Last reply {ago(task.lastReplyAt, now)}
        </span>
      )}
    </Link>
  )
}

/**
 * Handles `#task-N` in the URL: scrolls the feed to that task's message and
 * flashes it, then drops the hash so jumping to the same task again works.
 */
function useJumpToTask(
  items: Array<FeedItem>,
  pinned: React.RefObject<boolean>,
): number | null {
  const hash = useLocation({ select: (l) => l.hash })
  const navigate = useNavigate()
  const [flashId, setFlashId] = useState<number | null>(null)
  const id = /^task-(\d+)$/.exec(hash)?.[1]
  const present =
    !!id && items.some((i) => i.type === 'task' && i.task.id === Number(id))

  useEffect(() => {
    if (!id || !present) return
    const el = document.getElementById(`task-${id}`)
    if (!el) return
    pinned.current = false
    el.scrollIntoView({ block: 'center' })
    setFlashId(Number(id))
    void navigate({ to: '.', search: (s) => s, hash: '', replace: true })
  }, [id, present, navigate, pinned])

  return flashId
}

export function Feed({
  board,
  items,
  selectedTask,
}: {
  board: string
  items: Array<FeedItem>
  selectedTask: number | undefined
}) {
  const now = useNow()
  const { freshPostIds } = useLive()
  const lastKey = items.length
    ? `${items.length}:${items[items.length - 1].at}`
    : 'empty'
  const { ref, onScroll, pinned } = useStickToBottom(lastKey)
  const flashId = useJumpToTask(items, pinned)

  return (
    <div ref={ref} onScroll={onScroll} className="flex-1 overflow-y-auto">
      <div className="flex min-h-full flex-col justify-end pb-4">
        <div className="px-5 pt-8 pb-4">
          <div className="text-2xl font-black"># {board}</div>
          <p className="mt-1 text-[15px] text-muted-foreground">
            Tasks posted to this board appear as messages. Open one to follow
            its thread. Board-wide posts show up here too.
          </p>
        </div>
        {items.length === 0 && (
          <div className="px-5 py-8 text-muted-foreground">
            Nothing posted yet.
          </div>
        )}
        {items.map((item, i) => {
          const prev = i > 0 ? items[i - 1] : undefined
          const newDay = !prev || dayKey(prev.at) !== dayKey(item.at)
          let node
          if (item.type === 'task') {
            node = (
              <TaskMessage
                board={board}
                task={item.task}
                now={now}
                selected={selectedTask === item.task.id}
                flash={flashId === item.task.id}
              />
            )
          } else {
            const compact =
              !newDay &&
              prev.type === 'post' &&
              prev.post.author === item.post.author &&
              !isEvent(prev.post) &&
              item.at - prev.at < GROUP_WINDOW_S
            node = (
              <PostMessage
                post={item.post}
                compact={compact}
                fresh={freshPostIds.has(item.post.id)}
              />
            )
          }
          return (
            <Fragment
              key={
                item.type === 'task' ? `t${item.task.id}` : `p${item.post.id}`
              }
            >
              {newDay && <DayDivider at={item.at} now={now} />}
              {node}
            </Fragment>
          )
        })}
      </div>
    </div>
  )
}
