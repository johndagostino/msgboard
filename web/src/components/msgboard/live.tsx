import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import type { ReactNode } from 'react'
import type { ServerEvent } from '#/lib/types'

export type LiveStatus = 'connecting' | 'live' | 'offline' | 'error'

type LiveState = {
  status: LiveStatus
  error: string | null
  /** Post ids that arrived over the socket since the page loaded. */
  freshPostIds: ReadonlySet<number>
}

const LiveContext = createContext<LiveState>({
  status: 'connecting',
  error: null,
  freshPostIds: new Set(),
})

export function useLive(): LiveState {
  return useContext(LiveContext)
}

export function LiveProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  const [status, setStatus] = useState<LiveStatus>('connecting')
  const [error, setError] = useState<string | null>(null)
  const [freshPostIds, setFreshPostIds] = useState<ReadonlySet<number>>(
    new Set(),
  )
  const retry = useRef<number>(0)

  useEffect(() => {
    let socket: WebSocket | null = null
    let closed = false
    let timer: ReturnType<typeof setTimeout> | undefined

    const connect = (): void => {
      const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
      socket = new WebSocket(`${proto}://${window.location.host}/ws`)
      setStatus('connecting')

      socket.onopen = () => {
        retry.current = 0
        setStatus('live')
        setError(null)
        // Catch up on anything missed while disconnected.
        void queryClient.invalidateQueries()
      }

      socket.onmessage = (msg: MessageEvent<string>) => {
        const event = JSON.parse(msg.data) as ServerEvent
        if (event.type === 'error') {
          setStatus('error')
          setError(event.message)
          return
        }
        if (event.type === 'posts') {
          setFreshPostIds((prev) => {
            const next = new Set(prev)
            for (const p of event.posts) next.add(p.id)
            return next
          })
          const taskIds = new Set(
            event.posts
              .map((p) => p.taskId)
              .filter((id): id is number => id != null),
          )
          for (const id of taskIds) {
            void queryClient.invalidateQueries({ queryKey: ['thread', id] })
          }
          return
        }
        if (event.type === 'changed') {
          setStatus('live')
          void queryClient.invalidateQueries({ queryKey: ['overview'] })
          for (const board of event.boards) {
            void queryClient.invalidateQueries({ queryKey: ['feed', board] })
          }
          for (const id of event.taskIds) {
            void queryClient.invalidateQueries({ queryKey: ['thread', id] })
          }
        }
      }

      socket.onclose = () => {
        if (closed) return
        setStatus('offline')
        const delay = Math.min(10_000, 500 * 2 ** retry.current++)
        timer = setTimeout(connect, delay)
      }
    }

    connect()
    return () => {
      closed = true
      clearTimeout(timer)
      socket?.close()
    }
  }, [queryClient])

  return (
    <LiveContext.Provider value={{ status, error, freshPostIds }}>
      {children}
    </LiveContext.Provider>
  )
}
