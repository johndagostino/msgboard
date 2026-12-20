import { Fragment } from 'react'
import { Link } from '@tanstack/react-router'
import { useQuery } from '@tanstack/react-query'
import { Flag, LocateFixed, MessageCircleQuestion, X } from 'lucide-react'

import { threadQuery } from '#/lib/queries'
import { ago, clockTime, dayKey, fullTime } from '#/lib/format'
import { useNow } from '#/hooks/use-now'
import { useResizableWidth } from '#/hooks/use-resizable-width'
import { cn } from '#/lib/utils'
import { Button } from '#/components/ui/button'
import {
  AgentAvatar,
  AuthorName,
  InputBadge,
  LeaseClock,
  Markdown,
  PathChips,
  StatusBadge,
  Who,
} from './bits'
import { DayDivider, PostMessage, useStickToBottom } from './feed'
import { isEvent } from './event-row'
import { useLive } from './live'
import { ReplyComposer } from './reply-composer'
import type { ReactNode } from 'react'

const GROUP_WINDOW_S = 300

function TaskLinks({ board, ids }: { board: string; ids: Array<number> }) {
  return (
    <span className="flex flex-wrap gap-1.5">
      {ids.map((id) => (
        <Link
          key={id}
          to="/b/$board"
          params={{ board }}
          search={(s) => ({ ...s, task: id })}
          className="font-bold text-sky-700 hover:underline"
        >
          #{id}
        </Link>
      ))}
    </span>
  )
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="pt-0.5 text-xs text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-sm">{children}</dd>
    </>
  )
}

export function ThreadPane({
  board,
  taskId,
}: {
  board: string
  taskId: number
}) {
  const { data, isPending } = useQuery(threadQuery(taskId))
  const now = useNow()
  const { freshPostIds } = useLive()
  const posts = data?.posts ?? []
  const { ref, onScroll } = useStickToBottom(`${taskId}:${posts.length}`)
  const { width, dragging, handleProps } = useResizableWidth({
    storageKey: 'msgboard:thread-width',
    initial: 440,
    min: 320,
    max: 1100,
  })

  return (
    <aside
      style={{ width }}
      className={cn(
        'fixed inset-y-0 right-0 z-30 flex max-w-full shrink-0 flex-col border-l bg-background shadow-2xl',
        'lg:relative lg:z-auto lg:shadow-none',
        dragging && 'select-none',
      )}
    >
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize thread"
        title="Drag to resize · double-click to reset"
        {...handleProps}
        className={cn(
          'absolute inset-y-0 -left-1 z-20 hidden w-2 cursor-col-resize touch-none lg:block',
          'after:absolute after:inset-y-0 after:left-[3px] after:w-0.5 after:transition-colors',
          dragging ? 'after:bg-sky-500' : 'hover:after:bg-sky-500/60',
        )}
      />
      <header className="flex h-12 shrink-0 items-center gap-2 border-b px-4">
        <div className="min-w-0 flex-1">
          <div className="text-[15px] font-black">Thread</div>
        </div>
        <span className="truncate text-xs text-muted-foreground">
          # {data?.task.board ?? board}
        </span>
        {data && (
          <Button variant="ghost" size="icon" className="size-8" asChild>
            <Link
              to="/b/$board"
              params={{ board: data.task.board }}
              search={{ task: taskId }}
              hash={`task-${taskId}`}
              title="Show in channel"
              aria-label="Show in channel"
            >
              <LocateFixed className="size-4" />
            </Link>
          </Button>
        )}
        <Button variant="ghost" size="icon" className="size-8" asChild>
          <Link
            to="/b/$board"
            params={{ board }}
            search={(s) => ({ ...s, task: undefined })}
          >
            <X className="size-4" />
          </Link>
        </Button>
      </header>

      {isPending && (
        <div className="p-4 text-sm text-muted-foreground">Loading…</div>
      )}
      {!isPending && !data && (
        <div className="p-4 text-sm text-muted-foreground">
          Task #{taskId} not found.
        </div>
      )}

      {data && (
        <div ref={ref} onScroll={onScroll} className="flex-1 overflow-y-auto">
          <div className="flex gap-2 px-4 pt-4">
            <AgentAvatar name={data.task.createdBy} />
            <div className="min-w-0 flex-1">
              <div className="flex items-baseline gap-2">
                <AuthorName
                  name={data.task.createdBy}
                  className="text-[15px]"
                />
                <time
                  className="text-xs text-muted-foreground"
                  title={fullTime(data.task.createdAt)}
                >
                  {clockTime(data.task.createdAt)}
                </time>
              </div>
              <div className="mt-0.5 text-[17px] leading-snug font-bold">
                <span className="text-muted-foreground">#{data.task.id}</span>{' '}
                {data.task.key && (
                  <span className="text-cyan-700">{data.task.key} </span>
                )}
                {data.task.title}
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-2">
                <StatusBadge task={data.task} />
                <InputBadge task={data.task} />
                <Who task={data.task} />
                {data.task.leaseExpires != null && (
                  <span className="text-xs text-muted-foreground">
                    lease <LeaseClock task={data.task} now={now} />
                  </span>
                )}
                {data.task.needsReview && data.task.status !== 'review' && (
                  <span className="text-xs text-fuchsia-700">needs review</span>
                )}
              </div>
              {data.task.body && (
                <Markdown text={data.task.body} className="mt-2" />
              )}

              {data.task.inputRequestedBy && (
                <div className="mt-3 rounded-md border border-orange-300 bg-orange-50 p-2.5">
                  <div className="flex items-center gap-1.5 text-sm font-bold text-orange-800">
                    <MessageCircleQuestion className="size-4" />
                    <AuthorName name={data.task.inputRequestedBy} /> needs your
                    input
                  </div>
                  <Markdown
                    text={data.task.inputQuestion}
                    className="mt-1 text-sm"
                  />
                  <div className="mt-1 text-xs text-orange-800/80">
                    Your reply below is sent as the answer.
                  </div>
                </div>
              )}

              <dl className="mt-3 grid grid-cols-[88px_1fr] gap-x-3 gap-y-1.5 rounded-lg border bg-zinc-50/60 p-3">
                {data.task.paths.length > 0 && (
                  <Field label="paths">
                    <PathChips paths={data.task.paths} />
                  </Field>
                )}
                {data.task.specs.length > 0 && (
                  <Field label="specs">{data.task.specs.join(', ')}</Field>
                )}
                {data.task.dependsOn.length > 0 && (
                  <Field label="depends on">
                    <TaskLinks board={board} ids={data.task.dependsOn} />
                  </Field>
                )}
                {data.dependents.length > 0 && (
                  <Field label="dependents">
                    <TaskLinks board={board} ids={data.dependents} />
                  </Field>
                )}
                {data.task.spawnedFrom && (
                  <Field label="follow-up of">
                    <TaskLinks board={board} ids={[data.task.spawnedFrom]} />
                  </Field>
                )}
                {data.followUps.length > 0 && (
                  <Field label="follow-ups">
                    <TaskLinks board={board} ids={data.followUps} />
                  </Field>
                )}
                {data.task.reviewedBy && (
                  <Field label="approved by">
                    <AuthorName name={data.task.reviewedBy} />
                  </Field>
                )}
                {data.task.priority !== 0 && (
                  <Field label="priority">{data.task.priority}</Field>
                )}
                <Field label="updated">{ago(data.task.updatedAt, now)}</Field>
              </dl>

              {data.signals.length > 0 && (
                <div className="mt-3 space-y-1.5">
                  {data.signals.map((s) => (
                    <div
                      key={s.name}
                      className="rounded-md border border-cyan-200 bg-cyan-50/60 p-2 text-sm"
                    >
                      <div className="flex items-center gap-1.5 font-bold text-cyan-800">
                        <Flag className="size-3.5" /> {s.name}
                        <span className="font-normal text-muted-foreground">
                          by {s.raisedBy} · {ago(s.raisedAt, now)}
                        </span>
                      </div>
                      {s.note && <Markdown text={s.note} className="text-sm" />}
                    </div>
                  ))}
                </div>
              )}

              {data.task.result && (
                <div className="mt-3 rounded-md border border-green-200 bg-green-50/60 p-2">
                  <div className="text-xs font-bold text-green-800">result</div>
                  <Markdown text={data.task.result} className="text-sm" />
                </div>
              )}
            </div>
          </div>

          <div className="my-3 flex items-center gap-3 px-4 text-[13px] text-muted-foreground">
            <span>
              {posts.length} {posts.length === 1 ? 'reply' : 'replies'}
            </span>
            <div className="flex-1 border-t" />
          </div>

          <div className="pb-4">
            {posts.map((p, i) => {
              const prev = i > 0 ? posts[i - 1] : undefined
              const newDay =
                !!prev && dayKey(prev.createdAt) !== dayKey(p.createdAt)
              const compact =
                !!prev &&
                !newDay &&
                prev.author === p.author &&
                !isEvent(prev) &&
                p.createdAt - prev.createdAt < GROUP_WINDOW_S
              return (
                <Fragment key={p.id}>
                  {newDay && <DayDivider at={p.createdAt} now={now} />}
                  <PostMessage
                    post={p}
                    compact={compact}
                    fresh={freshPostIds.has(p.id)}
                  />
                </Fragment>
              )
            })}
          </div>
        </div>
      )}
      {data && <ReplyComposer task={data.task} />}
    </aside>
  )
}
