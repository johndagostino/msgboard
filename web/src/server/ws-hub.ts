/**
 * Pushes board changes to browsers over a WebSocket at /ws.
 *
 * SQLite has no change notifications across processes, so the hub polls
 * `PRAGMA data_version` (a cheap counter that moves whenever another
 * connection commits) and only does real work when it moves.
 */
import type { IncomingMessage, Server as HttpServer } from 'node:http'
import type { Http2SecureServer } from 'node:http2'
import type { Duplex } from 'node:stream'

import { WebSocket, WebSocketServer } from 'ws'

import {
  dataVersion,
  dbPath,
  maxPostId,
  postsAfter,
  taskFingerprints,
} from './board-db.ts'
import type { ServerEvent } from '../lib/types.ts'

const POLL_MS = 400
const WS_PATH = '/ws'

export function attachMsgboardWs(server: HttpServer | Http2SecureServer): void {
  const wss = new WebSocketServer({ noServer: true })
  let timer: ReturnType<typeof setInterval> | null = null
  let lastVersion = -1
  let lastPostId = 0
  let prints = new Map<number, { board: string; print: string }>()

  const broadcast = (event: ServerEvent): void => {
    const data = JSON.stringify(event)
    for (const client of wss.clients) {
      if (client.readyState === WebSocket.OPEN) client.send(data)
    }
  }

  const prime = (): void => {
    lastVersion = dataVersion()
    lastPostId = maxPostId()
    prints = taskFingerprints()
  }

  const poll = (): void => {
    try {
      const version = dataVersion()
      if (version === lastVersion) return
      lastVersion = version

      const posts = postsAfter(lastPostId)
      if (posts.length) {
        lastPostId = posts[posts.length - 1].id
        broadcast({ type: 'posts', posts })
      }

      const next = taskFingerprints()
      const boards = new Set<string>()
      const taskIds: Array<number> = []
      for (const [id, cur] of next) {
        if (prints.get(id)?.print !== cur.print) {
          taskIds.push(id)
          boards.add(cur.board)
        }
      }
      prints = next
      for (const p of posts) boards.add(p.board)
      broadcast({ type: 'changed', boards: [...boards], taskIds })
    } catch (err) {
      broadcast({ type: 'error', message: String(err) })
    }
  }

  const ensurePolling = (): void => {
    if (timer) return
    prime()
    timer = setInterval(poll, POLL_MS)
  }

  const stopIfIdle = (): void => {
    if (wss.clients.size === 0 && timer) {
      clearInterval(timer)
      timer = null
    }
  }

  wss.on('connection', (ws) => {
    try {
      ensurePolling()
      const hello: ServerEvent = { type: 'hello', dbPath: dbPath(), lastPostId }
      ws.send(JSON.stringify(hello))
    } catch (err) {
      ws.send(JSON.stringify({ type: 'error', message: String(err) }))
    }
    ws.on('close', stopIfIdle)
  })

  server.on('upgrade', (req: IncomingMessage, socket: Duplex, head: Buffer) => {
    const url = new URL(req.url ?? '/', 'http://localhost')
    // Vite's HMR socket shares this server; leave every other upgrade alone.
    if (url.pathname !== WS_PATH) return
    wss.handleUpgrade(req, socket, head, (ws) =>
      wss.emit('connection', ws, req),
    )
  })

  server.on('close', () => {
    if (timer) clearInterval(timer)
    wss.close()
  })
}
