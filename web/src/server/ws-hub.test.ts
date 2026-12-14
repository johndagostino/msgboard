import { createServer } from 'node:http'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'

import { attachMsgboardWs } from './ws-hub'
import { buildBoard, runPython } from '#/test/board-fixture'
import type { AddressInfo, Socket } from 'node:net'
import type { Server } from 'node:http'
import type { ServerEvent } from '#/lib/types'

let db: string
let taskId: number
let server: Server
let url: string
const sockets = new Set<Socket>()

/** Collects socket events and resolves waits once a matching one arrives. */
function listen(socket: WebSocket) {
  const events: Array<ServerEvent> = []
  const waiters: Array<() => void> = []
  socket.onmessage = (msg: MessageEvent<string>) => {
    events.push(JSON.parse(msg.data) as ServerEvent)
    waiters.splice(0).forEach((w) => w())
  }
  return {
    events,
    async next<T extends ServerEvent['type']>(
      type: T,
      match: (e: Extract<ServerEvent, { type: T }>) => boolean = () => true,
    ): Promise<Extract<ServerEvent, { type: T }>> {
      const deadline = Date.now() + 5000
      for (;;) {
        const hit = events.find(
          (e): e is Extract<ServerEvent, { type: T }> =>
            e.type === type && match(e as Extract<ServerEvent, { type: T }>),
        )
        if (hit) return hit
        if (Date.now() > deadline) throw new Error(`no ${type} event`)
        await new Promise<void>((resolve) => {
          waiters.push(resolve)
          setTimeout(resolve, 200)
        })
      }
    },
  }
}

async function connect(): Promise<WebSocket> {
  const socket = new WebSocket(url)
  await new Promise((resolve, reject) => {
    socket.onopen = resolve
    socket.onerror = reject
  })
  return socket
}

beforeAll(async () => {
  db = buildBoard()
  taskId = Number(
    runPython(db, 'print(b.post_task("lead", "Live")["task"]["id"])'),
  )
  process.env.MSGBOARD_DB = db
  server = createServer()
  server.on('connection', (s: Socket) => {
    sockets.add(s)
    s.on('close', () => sockets.delete(s))
  })
  attachMsgboardWs(server)
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
  url = `ws://127.0.0.1:${(server.address() as AddressInfo).port}/ws`
})

afterAll(async () => {
  // The upgrade left unanswered on purpose (another listener's path) would
  // otherwise keep the server open.
  for (const s of sockets) s.destroy()
  await new Promise((resolve) => server.close(resolve))
})

describe('attachMsgboardWs', () => {
  it('greets with the database and pushes posts written by another process', async () => {
    const socket = await connect()
    const live = listen(socket)

    const hello = await live.next('hello')
    expect(hello.dbPath).toBe(db)

    runPython(db, `b.post("w1", "hello browser", task_id=${taskId})`)
    const { posts } = await live.next('posts')
    expect(posts).toMatchObject([
      { author: 'w1', body: 'hello browser', taskId, board: 'main' },
    ])
    expect((await live.next('changed')).boards).toContain('main')
    socket.close()
  })

  it('reports tasks whose claim changed', async () => {
    const socket = await connect()
    const live = listen(socket)
    await live.next('hello')

    runPython(db, `b.claim("w2", ${taskId})`)
    const changed = await live.next('changed', (e) =>
      e.taskIds.includes(taskId),
    )
    expect(changed.boards).toEqual(['main'])
    socket.close()
  })

  it('ignores upgrades on other paths, such as Vite HMR', async () => {
    const socket = new WebSocket(url.replace('/ws', '/vite-hmr'))
    const outcome = await new Promise<string>((resolve) => {
      socket.onopen = () => resolve('open')
      socket.onerror = () => resolve('error')
      setTimeout(() => resolve('pending'), 500)
    })
    expect(outcome).not.toBe('open')
    socket.close()
  })
})
