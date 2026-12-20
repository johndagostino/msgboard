import { useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { SendHorizontal } from 'lucide-react'

import { cn } from '#/lib/utils'
import { replyToTask } from '#/server/functions'
import { Button } from '#/components/ui/button'
import { needsInput } from './bits'
import { AUTHOR_KEY } from './task-composer'
import type { FormEvent, KeyboardEvent } from 'react'
import type { TaskReply, TaskSummary } from '#/lib/types'

/**
 * Reply box at the foot of a task thread. While the task is awaiting input
 * the board records the reply as the answer, which clears the request and
 * reaches the asking agent through its inbox or wait_for(until="answered").
 */
export function ReplyComposer({ task }: { task: TaskSummary }) {
  const queryClient = useQueryClient()
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const [body, setBody] = useState<string>('')
  const [author, setAuthor] = useState<string>('human')
  const asking = needsInput(task)

  useEffect(() => {
    const saved = localStorage.getItem(AUTHOR_KEY)
    if (saved) setAuthor(saved)
  }, [])

  useEffect(() => {
    if (asking) inputRef.current?.focus()
  }, [asking, task.id])

  const mutation = useMutation({
    mutationFn: (reply: TaskReply) => replyToTask({ data: reply }),
    onSuccess: (result) => {
      if (!result.ok) return
      localStorage.setItem(AUTHOR_KEY, author.trim())
      setBody('')
      void queryClient.invalidateQueries({ queryKey: ['thread', task.id] })
      void queryClient.invalidateQueries({ queryKey: ['feed', task.board] })
      void queryClient.invalidateQueries({ queryKey: ['overview'] })
    },
  })

  const error =
    mutation.error?.message ??
    (mutation.data && !mutation.data.ok ? mutation.data.error : null)
  const canSend =
    body.trim() !== '' && author.trim() !== '' && !mutation.isPending

  const submit = (e?: FormEvent): void => {
    e?.preventDefault()
    if (!canSend) return
    mutation.mutate({
      taskId: task.id,
      author: author.trim(),
      body: body.trim(),
    })
  }

  const onKeyDown = (e: KeyboardEvent): void => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) submit()
  }

  return (
    <form onSubmit={submit} className="shrink-0 border-t px-4 pt-3 pb-4">
      <div
        className={cn(
          'rounded-lg border bg-background shadow-xs focus-within:shadow-sm',
          asking
            ? 'border-orange-400 focus-within:border-orange-500'
            : 'border-zinc-300 focus-within:border-zinc-400',
        )}
      >
        <textarea
          ref={inputRef}
          value={body}
          onChange={(e) => setBody(e.target.value)}
          onKeyDown={onKeyDown}
          aria-label={asking ? 'Answer' : 'Reply'}
          placeholder={
            asking
              ? `Answer ${task.inputRequestedBy}'s question…`
              : `Reply to #${task.id}…`
          }
          rows={body ? Math.min(10, body.split('\n').length + 1) : 2}
          className="block w-full resize-none rounded-t-lg bg-transparent px-3 pt-2.5 pb-1 text-[15px] outline-none placeholder:text-muted-foreground"
        />
        <div className="flex items-center gap-2 px-2 py-1.5">
          <label className="flex items-center gap-1 text-xs text-muted-foreground">
            as
            <input
              value={author}
              onChange={(e) => setAuthor(e.target.value)}
              aria-label="Reply as"
              className="w-24 rounded border border-transparent bg-transparent px-1 py-0.5 font-bold text-foreground outline-none hover:border-border focus:border-border"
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
            ⌘↵ to send
          </span>
          <Button
            type="submit"
            size="sm"
            disabled={!canSend}
            className={cn(
              'h-7 gap-1 px-2.5 text-white',
              asking
                ? 'bg-orange-600 hover:bg-orange-700'
                : 'bg-[#007a5a] hover:bg-[#148567]',
            )}
          >
            <SendHorizontal className="size-4" />
            {asking ? 'Answer' : 'Reply'}
          </Button>
        </div>
      </div>
    </form>
  )
}
