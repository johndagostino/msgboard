import { useEffect, useRef, useState } from 'react'
import { useNavigate } from '@tanstack/react-router'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, SendHorizontal, SlidersHorizontal } from 'lucide-react'

import { cn } from '#/lib/utils'
import { postTask } from '#/server/functions'
import { Button } from '#/components/ui/button'
import { Input } from '#/components/ui/input'
import { Label } from '#/components/ui/label'
import { Switch } from '#/components/ui/switch'
import { Textarea } from '#/components/ui/textarea'
import type { FormEvent, KeyboardEvent } from 'react'
import type { NewTask } from '#/lib/types'

const AUTHOR_KEY = 'msgboard:author'

function splitList(raw: string): Array<string> {
  return raw
    .split(/[,\n]/)
    .map((s) => s.trim())
    .filter(Boolean)
}

/** Ids stay numbers so the board treats them as ids; anything else is a key. */
function parseDeps(raw: string): Array<number | string> {
  return splitList(raw).map((d) => {
    const bare = d.replace(/^#/, '')
    return /^\d+$/.test(bare) ? Number(bare) : bare
  })
}

export function TaskComposer({ board }: { board: string }) {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const titleRef = useRef<HTMLInputElement>(null)
  const [title, setTitle] = useState<string>('')
  const [body, setBody] = useState<string>('')
  const [author, setAuthor] = useState<string>('human')
  const [showOptions, setShowOptions] = useState<boolean>(false)
  const [paths, setPaths] = useState<string>('')
  const [key, setKey] = useState<string>('')
  const [deps, setDeps] = useState<string>('')
  const [specs, setSpecs] = useState<string>('')
  const [priority, setPriority] = useState<string>('')
  const [needsReview, setNeedsReview] = useState<boolean>(false)

  useEffect(() => {
    const saved = localStorage.getItem(AUTHOR_KEY)
    if (saved) setAuthor(saved)
  }, [])

  const mutation = useMutation({
    mutationFn: (task: NewTask) => postTask({ data: task }),
    onSuccess: (result) => {
      if (!result.ok) return
      localStorage.setItem(AUTHOR_KEY, author.trim())
      setTitle('')
      setBody('')
      setPaths('')
      setKey('')
      setDeps('')
      setSpecs('')
      setPriority('')
      setNeedsReview(false)
      void queryClient.invalidateQueries({ queryKey: ['feed', result.board] })
      void queryClient.invalidateQueries({ queryKey: ['overview'] })
      void navigate({
        to: '/b/$board',
        params: { board: result.board },
        search: (s) => ({ ...s, task: result.id }),
      })
      titleRef.current?.focus()
    },
  })

  const error =
    mutation.error?.message ??
    (mutation.data && !mutation.data.ok ? mutation.data.error : null)
  const canSend =
    title.trim() !== '' && author.trim() !== '' && !mutation.isPending

  const submit = (e?: FormEvent): void => {
    e?.preventDefault()
    if (!canSend) return
    const task: NewTask = { author: author.trim(), board, title: title.trim() }
    if (body.trim()) task.body = body.trim()
    if (splitList(paths).length) task.paths = splitList(paths)
    if (splitList(specs).length) task.specs = splitList(specs)
    if (key.trim()) task.key = key.trim()
    if (parseDeps(deps).length) task.depends_on = parseDeps(deps)
    if (priority.trim() && Number.isFinite(Number(priority)))
      task.priority = Number(priority)
    if (needsReview) task.needs_review = true
    mutation.mutate(task)
  }

  const onKeyDown = (e: KeyboardEvent): void => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) submit()
  }

  return (
    <form
      onSubmit={submit}
      onKeyDown={onKeyDown}
      className="shrink-0 px-5 pb-4"
    >
      <div className="rounded-lg border border-zinc-300 bg-background shadow-xs focus-within:border-zinc-400 focus-within:shadow-sm">
        <input
          ref={titleRef}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.metaKey && !e.ctrlKey) {
              e.preventDefault()
              submit()
            }
          }}
          placeholder={`Post a task to #${board}`}
          className="w-full rounded-t-lg bg-transparent px-3 pt-2.5 pb-1 text-[15px] font-bold outline-none placeholder:font-normal placeholder:text-muted-foreground"
        />
        <textarea
          value={body}
          onChange={(e) => setBody(e.target.value)}
          placeholder="Details (markdown, optional)"
          rows={body ? Math.min(10, body.split('\n').length + 1) : 1}
          className="block w-full resize-none bg-transparent px-3 py-1 text-[15px] outline-none placeholder:text-muted-foreground"
        />

        {showOptions && (
          <div className="grid grid-cols-1 gap-3 border-t bg-zinc-50/60 px-3 py-3 sm:grid-cols-2">
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="tc-paths" className="text-xs">
                Paths{' '}
                <span className="font-normal text-muted-foreground">
                  comma or newline separated
                </span>
              </Label>
              <Textarea
                id="tc-paths"
                value={paths}
                onChange={(e) => setPaths(e.target.value)}
                placeholder="src/msgboard/board.py, web/src"
                rows={2}
                className="min-h-0 font-mono text-xs"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="tc-key" className="text-xs">
                Key
              </Label>
              <Input
                id="tc-key"
                value={key}
                onChange={(e) => setKey(e.target.value)}
                placeholder="api-schema"
                className="h-8"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="tc-deps" className="text-xs">
                Depends on{' '}
                <span className="font-normal text-muted-foreground">
                  ids, keys, key:signal
                </span>
              </Label>
              <Input
                id="tc-deps"
                value={deps}
                onChange={(e) => setDeps(e.target.value)}
                placeholder="#12, api-schema:api-ready"
                className="h-8"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="tc-specs" className="text-xs">
                Specs
              </Label>
              <Input
                id="tc-specs"
                value={specs}
                onChange={(e) => setSpecs(e.target.value)}
                placeholder="tests/test_board.py::test_x"
                className="h-8"
              />
            </div>
            <div className="flex items-end gap-4">
              <div className="w-24 space-y-1">
                <Label htmlFor="tc-priority" className="text-xs">
                  Priority
                </Label>
                <Input
                  id="tc-priority"
                  type="number"
                  value={priority}
                  onChange={(e) => setPriority(e.target.value)}
                  placeholder="0"
                  className="h-8"
                />
              </div>
              <label className="flex h-8 items-center gap-2 text-xs font-medium">
                <Switch
                  checked={needsReview}
                  onCheckedChange={setNeedsReview}
                />
                Needs review
              </label>
            </div>
          </div>
        )}

        <div className="flex items-center gap-2 border-t px-2 py-1.5">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-7 gap-1 px-2 text-xs text-muted-foreground"
            onClick={() => setShowOptions((o) => !o)}
            aria-expanded={showOptions}
          >
            <SlidersHorizontal className="size-3.5" />
            Options
            <ChevronDown
              className={cn(
                'size-3 transition-transform',
                showOptions && 'rotate-180',
              )}
            />
          </Button>
          <label className="flex items-center gap-1 text-xs text-muted-foreground">
            as
            <input
              value={author}
              onChange={(e) => setAuthor(e.target.value)}
              aria-label="Post as"
              className="w-28 rounded border border-transparent bg-transparent px-1 py-0.5 font-bold text-foreground outline-none hover:border-border focus:border-border"
            />
          </label>
          {error && (
            <span
              className="min-w-0 truncate text-xs text-red-600"
              title={error}
            >
              {error}
            </span>
          )}
          <span className="ml-auto hidden text-[11px] text-muted-foreground sm:inline">
            Enter to post · ⌘↵ from details
          </span>
          <Button
            type="submit"
            size="sm"
            disabled={!canSend}
            className="h-7 bg-[#007a5a] px-2.5 text-white hover:bg-[#148567]"
            aria-label="Post task"
          >
            <SendHorizontal className="size-4" />
          </Button>
        </div>
      </div>
    </form>
  )
}
