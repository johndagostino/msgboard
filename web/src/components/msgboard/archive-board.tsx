import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Archive, ArchiveRestore } from 'lucide-react'

import { setBoardArchived } from '#/server/functions'
import { Button } from '#/components/ui/button'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '#/components/ui/dialog'
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '#/components/ui/tooltip'
import { AUTHOR_KEY } from './task-composer'
import type { BoardArchiveResult } from '#/lib/types'

function useSetArchived(board: string) {
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: (archived: boolean): Promise<BoardArchiveResult> =>
      setBoardArchived({
        data: {
          board,
          archived,
          author: localStorage.getItem(AUTHOR_KEY) ?? 'human',
        },
      }),
    onSuccess: (result) => {
      if (!result.ok) return
      void queryClient.invalidateQueries({ queryKey: ['overview'] })
      void queryClient.invalidateQueries({ queryKey: ['feed', board] })
    },
  })
  const error =
    mutation.error?.message ??
    (mutation.data && !mutation.data.ok ? mutation.data.error : null)
  return { mutation, error }
}

/**
 * Header action: archive the channel after a confirmation dialog. Disabled
 * while work is in flight.
 */
export function ArchiveButton({
  board,
  inFlight,
}: {
  board: string
  inFlight: number
}) {
  const [open, setOpen] = useState<boolean>(false)
  const { mutation, error } = useSetArchived(board)
  const blocked = inFlight > 0

  const onOpenChange = (next: boolean): void => {
    if (mutation.isPending) return
    if (next) mutation.reset()
    setOpen(next)
  }
  const confirm = (): void => {
    mutation.mutate(true, {
      onSuccess: (result) => {
        if (result.ok) setOpen(false)
      },
    })
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <Tooltip>
        <TooltipTrigger asChild>
          <span tabIndex={blocked ? 0 : undefined}>
            <Button
              variant="ghost"
              size="icon"
              className="size-8"
              disabled={blocked}
              onClick={() => onOpenChange(true)}
              aria-label="Archive channel"
            >
              <Archive className="size-4" />
            </Button>
          </span>
        </TooltipTrigger>
        <TooltipContent side="bottom">
          {blocked
            ? `Can't archive: ${inFlight} task(s) in flight. Pause and let it drain first.`
            : 'Archive channel'}
        </TooltipContent>
      </Tooltip>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Archive #{board}?</DialogTitle>
          <DialogDescription>
            The channel is hidden from the channel list and from msgboard-watch.
            Its tasks and messages are kept, and you can unarchive it from its
            page at any time.
          </DialogDescription>
        </DialogHeader>
        {error && <p className="text-sm text-red-600">{error}</p>}
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline" disabled={mutation.isPending}>
              Cancel
            </Button>
          </DialogClose>
          <Button onClick={confirm} disabled={mutation.isPending} autoFocus>
            <Archive className="size-4" />
            {mutation.isPending ? 'Archiving…' : 'Archive'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** Banner action on an archived channel: bring it back. */
export function UnarchiveButton({ board }: { board: string }) {
  const { mutation, error } = useSetArchived(board)
  return (
    <span className="ml-auto flex shrink-0 items-center gap-2">
      {error && <span className="text-xs text-red-600">{error}</span>}
      <Button
        variant="outline"
        size="sm"
        className="h-7"
        disabled={mutation.isPending}
        onClick={() => mutation.mutate(false)}
      >
        <ArchiveRestore className="size-4" />
        Unarchive
      </Button>
    </span>
  )
}
