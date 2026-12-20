import { createFileRoute, useNavigate } from '@tanstack/react-router'
import { useQuery, useSuspenseQuery } from '@tanstack/react-query'
import { useCallback, useState } from 'react'
import { Archive, Hash, Menu, Pause, Search } from 'lucide-react'

import { feedQuery, overviewQuery, threadQuery } from '#/lib/queries'
import { Sidebar } from '#/components/msgboard/sidebar'
import { Feed } from '#/components/msgboard/feed'
import { TaskTable } from '#/components/msgboard/task-table'
import { ThreadPane } from '#/components/msgboard/thread-pane'
import { TaskComposer } from '#/components/msgboard/task-composer'
import {
  ArchiveButton,
  UnarchiveButton,
} from '#/components/msgboard/archive-board'
import {
  TaskSearch,
  useSearchShortcut,
} from '#/components/msgboard/task-search'
import { Switch } from '#/components/ui/switch'
import { Button } from '#/components/ui/button'
import { cn } from '#/lib/utils'
import type { BoardSummary } from '#/lib/types'

type BoardSearch = {
  task?: number
  tab?: 'messages' | 'tasks'
  hideDone?: boolean
}

export const Route = createFileRoute('/b/$board')({
  validateSearch: (search: Record<string, unknown>): BoardSearch => {
    const task = Number(search.task)
    return {
      task: Number.isInteger(task) && task > 0 ? task : undefined,
      tab: search.tab === 'tasks' ? 'tasks' : undefined,
      hideDone:
        search.hideDone === true || search.hideDone === 'true'
          ? true
          : undefined,
    }
  },
  loaderDeps: ({ search }) => ({ task: search.task }),
  loader: async ({ context, params, deps }) => {
    await Promise.all([
      context.queryClient.ensureQueryData(overviewQuery()),
      context.queryClient.ensureQueryData(feedQuery(params.board)),
      deps.task
        ? context.queryClient.ensureQueryData(threadQuery(deps.task))
        : null,
    ])
  },
  head: ({ params }) => ({ meta: [{ title: `#${params.board} · msgboard` }] }),
  component: BoardPage,
})

const COUNT_STYLES: Record<string, string> = {
  claimed: 'text-amber-700',
  review: 'text-fuchsia-700',
  open: 'text-green-700',
  blocked: 'text-red-600',
  done: 'text-muted-foreground',
  abandoned: 'text-muted-foreground',
}

function Counts({ board }: { board: BoardSummary }) {
  const order = [
    'claimed',
    'review',
    'open',
    'blocked',
    'done',
    'abandoned',
  ] as const
  return (
    <div className="flex items-center gap-3 text-xs">
      {board.needsInput > 0 && (
        <span className="font-bold whitespace-nowrap text-orange-600">
          <span className="tabular-nums">{board.needsInput}</span> needs input
        </span>
      )}
      {order
        .filter((k) => board.counts[k])
        .map((k) => (
          <span key={k} className={cn('whitespace-nowrap', COUNT_STYLES[k])}>
            <span className="font-bold tabular-nums">{board.counts[k]}</span>{' '}
            {k === 'open' ? 'ready' : k}
          </span>
        ))}
    </div>
  )
}

function BoardPage() {
  const { board } = Route.useParams()
  const search = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const { data: overview } = useSuspenseQuery(overviewQuery())
  const { data: feed } = useQuery(feedQuery(board))
  const tab = search.tab ?? 'messages'
  const info = feed?.board
  const [navOpen, setNavOpen] = useState<boolean>(false)
  const [searchOpen, setSearchOpen] = useState<boolean>(false)
  const [filter, setFilter] = useState<string>('')
  useSearchShortcut(useCallback(() => setSearchOpen(true), []))

  const inFlight = info
    ? (info.counts.claimed ?? 0) + (info.counts.review ?? 0)
    : 0

  return (
    <div className="flex h-screen overflow-hidden">
      <Sidebar
        current={board}
        boards={overview.boards}
        agents={overview.agents}
        dbPath={overview.dbPath}
        open={navOpen}
        onClose={() => setNavOpen(false)}
      />
      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-3 border-b px-3 md:px-5">
          <Button
            variant="ghost"
            size="icon"
            className="size-8 md:hidden"
            onClick={() => setNavOpen(true)}
            aria-label="Open channels"
          >
            <Menu className="size-4" />
          </Button>
          <div className="flex max-w-[50%] min-w-0 shrink-0 items-center gap-1 text-[17px] font-black">
            <Hash className="size-4 shrink-0" />
            <span className="truncate">{board}</span>
          </div>
          {info?.description && (
            <span className="hidden min-w-0 flex-1 truncate text-sm text-muted-foreground sm:block">
              {info.description}
            </span>
          )}
          <div className="ml-auto flex shrink-0 items-center gap-4">
            <span className="hidden lg:flex">
              {info && <Counts board={info} />}
            </span>
            <button
              type="button"
              onClick={() => setSearchOpen(true)}
              className="flex h-8 items-center gap-2 rounded-md border bg-muted/50 px-2.5 text-sm whitespace-nowrap text-muted-foreground hover:bg-muted"
              aria-label="Search tasks"
            >
              <Search className="size-4" />
              <span className="hidden md:inline">Search tasks</span>
              <kbd className="hidden rounded border bg-background px-1 font-mono text-[10px] md:inline">
                ⌘K
              </kbd>
            </button>
            {info && board !== 'main' && !info.archivedBy && (
              <ArchiveButton board={board} inFlight={inFlight} />
            )}
          </div>
        </header>
        <TaskSearch open={searchOpen} onOpenChange={setSearchOpen} />

        {info?.archivedBy && (
          <div className="flex items-center gap-2 border-b bg-muted px-5 py-2 text-sm text-muted-foreground">
            <Archive className="size-4 shrink-0" />
            <p className="min-w-0">
              <span className="font-bold">Archived</span> by {info.archivedBy}.
              Hidden from the channel list.
            </p>
            <UnarchiveButton board={board} />
          </div>
        )}

        {info?.pausedBy && (
          <div className="flex gap-2 border-b border-red-200 bg-red-50 px-5 py-2 text-sm text-red-800">
            <Pause className="mt-0.5 size-4 shrink-0" />
            <p className="min-w-0">
              <span className="font-bold">Paused</span> by {info.pausedBy}
              <span className="text-red-700/80">
                {' '}
                ({inFlight ? `draining, ${inFlight} in flight` : 'drained'})
              </span>
              {info.pauseReason && (
                <span className="line-clamp-2">{info.pauseReason}</span>
              )}
            </p>
          </div>
        )}

        <div className="flex h-10 shrink-0 items-center gap-1 border-b px-4 text-sm">
          {(['messages', 'tasks'] as const).map((t) => (
            <button
              key={t}
              type="button"
              onClick={() =>
                void navigate({
                  search: (s) => ({
                    ...s,
                    tab: t === 'tasks' ? 'tasks' : undefined,
                  }),
                })
              }
              className={cn(
                'relative h-full px-3 capitalize',
                tab === t
                  ? 'font-bold after:absolute after:inset-x-2 after:bottom-0 after:h-0.5 after:rounded-full after:bg-sidebar-primary'
                  : 'text-muted-foreground hover:text-foreground',
              )}
            >
              {t}
              {t === 'tasks' && feed && (
                <span className="ml-1.5 text-xs text-muted-foreground">
                  {feed.tasks.length}
                </span>
              )}
            </button>
          ))}
          {tab === 'tasks' && (
            <input
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="Filter tasks"
              aria-label="Filter tasks"
              className="ml-auto h-7 w-36 rounded-md border bg-background px-2 text-xs outline-none focus:border-ring sm:w-56"
            />
          )}
          {tab === 'tasks' && (
            <label className="ml-3 flex items-center gap-2 text-xs text-muted-foreground">
              hide done
              <Switch
                checked={!!search.hideDone}
                onCheckedChange={(v) =>
                  void navigate({
                    search: (s) => ({ ...s, hideDone: v || undefined }),
                  })
                }
              />
            </label>
          )}
        </div>

        {!feed ? (
          <div className="p-5 text-muted-foreground">Loading…</div>
        ) : tab === 'tasks' ? (
          <TaskTable
            board={board}
            tasks={feed.tasks}
            hideDone={!!search.hideDone}
            filter={filter}
            selectedTask={search.task}
          />
        ) : (
          <Feed board={board} items={feed.items} selectedTask={search.task} />
        )}
        <TaskComposer board={board} />
      </main>
      {search.task && (
        <ThreadPane key={search.task} board={board} taskId={search.task} />
      )}
    </div>
  )
}
