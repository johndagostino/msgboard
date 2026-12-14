import { useEffect, useState } from 'react'
import { useNavigate } from '@tanstack/react-router'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Command as CommandPrimitive } from 'cmdk'
import { Search } from 'lucide-react'

import { searchQuery } from '#/lib/queries'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '#/components/ui/dialog'
import { StatusBadge } from './bits'

function useDebounced<TValue>(value: TValue, ms: number): TValue {
  const [debounced, setDebounced] = useState<TValue>(value)
  useEffect(() => {
    const id = setTimeout(() => setDebounced(value), ms)
    return () => clearTimeout(id)
  }, [value, ms])
  return debounced
}

/** Opens on ⌘K / Ctrl-K anywhere on the page. */
export function useSearchShortcut(open: () => void): void {
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key.toLowerCase() === 'k' && (e.metaKey || e.ctrlKey)) {
        e.preventDefault()
        open()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])
}

export function TaskSearch({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const navigate = useNavigate()
  const [query, setQuery] = useState<string>('')
  const debounced = useDebounced(query.trim(), 120)
  const { data: results = [], isFetching } = useQuery({
    ...searchQuery(debounced),
    enabled: open,
    placeholderData: keepPreviousData,
  })

  const jump = (board: string, id: number): void => {
    onOpenChange(false)
    void navigate({
      to: '/b/$board',
      params: { board },
      search: { task: id },
      hash: `task-${id}`,
    })
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="top-[15%] translate-y-0 overflow-hidden p-0 sm:max-w-2xl"
        showCloseButton={false}
      >
        <DialogTitle className="sr-only">Search tasks</DialogTitle>
        <DialogDescription className="sr-only">
          Search tasks on every board by number, key, title, body or path.
        </DialogDescription>
        <CommandPrimitive
          shouldFilter={false}
          loop
          className="flex min-w-0 flex-col"
        >
          <div className="flex items-center gap-2 border-b px-3">
            <Search className="size-4 shrink-0 text-muted-foreground" />
            <CommandPrimitive.Input
              value={query}
              onValueChange={setQuery}
              placeholder="Search tasks: #63, a key, words from the title or body, a path"
              className="h-12 flex-1 bg-transparent text-[15px] outline-none placeholder:text-muted-foreground"
            />
            {isFetching && (
              <span className="text-xs text-muted-foreground">searching…</span>
            )}
          </div>
          <CommandPrimitive.List className="max-h-[60vh] overflow-y-auto p-1.5">
            <CommandPrimitive.Empty className="px-3 py-8 text-center text-sm text-muted-foreground">
              No tasks match.
            </CommandPrimitive.Empty>
            {!debounced && results.length > 0 && (
              <div className="px-2 pt-1 pb-1.5 text-xs font-bold text-muted-foreground">
                Active work
              </div>
            )}
            {results.map((t) => (
              <CommandPrimitive.Item
                key={t.id}
                value={String(t.id)}
                onSelect={() => jump(t.board, t.id)}
                className="flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2 text-sm data-[selected=true]:bg-accent"
              >
                <span className="w-12 shrink-0 text-right font-bold text-muted-foreground tabular-nums">
                  #{t.id}
                </span>
                <span className="min-w-0 flex-1 truncate">
                  {t.key && (
                    <span className="font-bold text-cyan-700">{t.key} </span>
                  )}
                  {t.title}
                </span>
                <span className="shrink-0 text-xs text-muted-foreground">
                  # {t.board}
                </span>
                <StatusBadge task={t} className="shrink-0" />
              </CommandPrimitive.Item>
            ))}
          </CommandPrimitive.List>
          <div className="flex items-center gap-3 border-t px-3 py-2 text-[11px] text-muted-foreground">
            <span>↑↓ to move</span>
            <span>↵ to jump to the task</span>
            <span className="ml-auto">esc to close</span>
          </div>
        </CommandPrimitive>
      </DialogContent>
    </Dialog>
  )
}
