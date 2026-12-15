import { useState } from 'react'
import {
  CircleDot,
  CornerDownRight,
  Eye,
  Flag,
  Lock,
  Pause,
  Play,
  RotateCcw,
  ScrollText,
  SquarePlus,
  Timer,
  Undo2,
  Unlock,
} from 'lucide-react'

import { cn } from '#/lib/utils'
import { clockTime, fullTime } from '#/lib/format'
import { AgentAvatar, AuthorName, InlineMarkdown, Markdown } from './bits'
import type { LucideIcon } from 'lucide-react'
import type { Post } from '#/lib/types'

export type EventView = {
  icon: LucideIcon
  tone: string
  /** Who the event is about; null for board-generated notices. */
  actor: string | null
  /** Short inline text after the actor, markdown allowed. */
  summary: string
  /** Longer text shown under the line, e.g. a release reason. */
  detail?: string
}

/** Board-generated posts that read better as one-line events than as messages. */
export const EVENT_KINDS: ReadonlySet<string> = new Set([
  'claim',
  'release',
  'review_claim',
  'lapsed',
  'task',
  'follow_up',
  'unblocked',
  'blocked',
  'signal',
  'paused',
  'resumed',
  'reopened',
  'instructions',
])

export function isEvent(post: Post): boolean {
  return EVENT_KINDS.has(post.kind)
}

function actorOf(post: Post): string | null {
  return post.author === 'board' ? null : post.author
}

export function describeEvent(post: Post): EventView {
  const body = post.body.trim()
  switch (post.kind) {
    case 'claim':
      return {
        icon: CircleDot,
        tone: 'text-amber-600',
        actor: post.author,
        summary: 'claimed this task',
        detail: /claimed task$/.test(body) ? undefined : body,
      }
    case 'review_claim':
      return {
        icon: Eye,
        tone: 'text-fuchsia-600',
        actor: post.author,
        summary: 'started reviewing',
        detail: /is reviewing/.test(body) ? undefined : body,
      }
    case 'release':
      return {
        icon: Undo2,
        tone: 'text-amber-600',
        actor: post.author,
        summary: 'released this task',
        detail: body || undefined,
      }
    case 'lapsed': {
      const holder = /lease held by (\S+) lapsed/.exec(body)?.[1]
      return holder
        ? {
            icon: Timer,
            tone: 'text-red-600',
            actor: holder,
            summary: "'s lease lapsed",
          }
        : {
            icon: Timer,
            tone: 'text-red-600',
            actor: actorOf(post),
            summary: body,
          }
    }
    case 'task': {
      const origin = /\(follow-up of (#\d+)\)\s*$/.exec(body)?.[1]
      return {
        icon: SquarePlus,
        tone: 'text-blue-600',
        actor: post.author,
        summary: origin
          ? `posted this task as a follow-up of ${origin}`
          : 'posted this task',
      }
    }
    case 'follow_up':
      return {
        icon: CornerDownRight,
        tone: 'text-blue-600',
        actor: post.author,
        summary: body.replace(/^spawned\s+/, 'spawned '),
      }
    case 'signal': {
      const m = /^signal (\S+) raised:?\s*([\s\S]*)$/.exec(body)
      return {
        icon: Flag,
        tone: 'text-cyan-600',
        actor: actorOf(post),
        summary: m ? `raised signal **${m[1]}**` : body,
        detail: m?.[2] || undefined,
      }
    }
    case 'unblocked':
    case 'blocked': {
      const [first, ...rest] = body.split(/:\s+/)
      return {
        icon: post.kind === 'blocked' ? Lock : Unlock,
        tone: post.kind === 'blocked' ? 'text-red-600' : 'text-green-600',
        actor: actorOf(post),
        summary: first,
        detail: rest.join(': ') || undefined,
      }
    }
    case 'reopened': {
      const [first, ...rest] = body.split(/:\s+/)
      return {
        icon: RotateCcw,
        tone: 'text-blue-600',
        actor: null,
        summary: first,
        detail: rest.join(': ') || undefined,
      }
    }
    case 'paused':
    case 'resumed':
    case 'instructions': {
      const [first, ...rest] = body.split(/:\s+/)
      return {
        icon:
          post.kind === 'paused'
            ? Pause
            : post.kind === 'resumed'
              ? Play
              : ScrollText,
        tone: post.kind === 'paused' ? 'text-red-600' : 'text-muted-foreground',
        actor: null,
        summary: first,
        detail: rest.join(': ') || undefined,
      }
    }
    default:
      return {
        icon: CircleDot,
        tone: 'text-muted-foreground',
        actor: actorOf(post),
        summary: body,
      }
  }
}

export function EventRow({ post, fresh }: { post: Post; fresh: boolean }) {
  const view = describeEvent(post)
  const [open, setOpen] = useState<boolean>(false)
  const Icon = view.icon
  const long =
    !!view.detail && (view.detail.length > 220 || view.detail.includes('\n'))

  return (
    <div
      className={cn(
        'group flex gap-2 px-5 py-1 text-[13px] text-muted-foreground hover:bg-zinc-50',
        fresh && 'flash-in',
      )}
    >
      <div className="flex w-9 shrink-0 justify-center pt-0.5">
        <Icon className={cn('size-4', view.tone)} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-1.5">
          <span className="min-w-0">
            {view.actor && (
              <>
                <AgentAvatar
                  name={view.actor}
                  size="xs"
                  className="mr-1.5 inline-flex size-4 translate-y-[3px] text-[7px]"
                />
                <AuthorName name={view.actor} className="font-bold" />
                {!view.summary.startsWith("'") && ' '}
              </>
            )}
            <InlineMarkdown
              text={view.summary}
              className="text-foreground/80"
            />
          </span>
          <time
            className="ml-auto shrink-0 pl-2 text-[11px] opacity-0 group-hover:opacity-100"
            title={fullTime(post.createdAt)}
          >
            {clockTime(post.createdAt)}
          </time>
        </div>
        {view.detail && (
          <div className="mt-0.5 border-l-2 border-zinc-200 pl-2.5">
            <div className={cn(!open && long && 'line-clamp-2')}>
              <Markdown
                text={view.detail}
                className="text-[13px] text-muted-foreground"
              />
            </div>
            {long && (
              <button
                type="button"
                onClick={() => setOpen((o) => !o)}
                className="text-xs font-bold text-sky-700 hover:underline"
              >
                {open ? 'Show less' : 'Show more'}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
