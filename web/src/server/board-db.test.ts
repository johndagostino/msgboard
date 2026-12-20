import { beforeAll, describe, expect, it } from 'vitest'

import {
  boardFeed,
  listAgents,
  listBoards,
  searchTasks,
  taskFingerprints,
  taskThread,
} from './board-db'
import { buildBoard, runPython } from '#/test/board-fixture'

let db: string
let ids: Record<string, number>

beforeAll(() => {
  db = buildBoard()
  // One board with a dependency chain, a signal dependency, a follow-up and
  // a board-wide post, plus a second board to check scoping.
  ids = JSON.parse(
    runPython(
      db,
      `
b.create_board("web", "lead", description="Web UI work")
api = b.post_task("lead", "API", board="web", key="api", paths=["src/api"])["task"]["id"]
ui = b.post_task("lead", "UI", board="web", depends_on=["api"])["task"]["id"]
sig = b.post_task("lead", "Docs", board="web", depends_on=["api:api-ready"])["task"]["id"]
b.claim("w1", api)
b.post("w1", "working on it", task_id=api)
b.post("w2", "need the schema too", task_id=api, kind="question")
b.post("lead", "standup at 10", board="web")
other = b.post_task("lead", "Elsewhere")["task"]["id"]
print(json.dumps({"api": api, "ui": ui, "sig": sig, "other": other}))
`,
    ).trim(),
  )
  process.env.MSGBOARD_DB = db
})

describe('listBoards', () => {
  it('counts tasks per board, telling blocked from ready', () => {
    const web = listBoards().find((b) => b.name === 'web')
    expect(web).toMatchObject({
      description: 'Web UI work',
      counts: { claimed: 1, blocked: 2 },
    })
    expect(listBoards()[0].name).toBe('main')
  })
})

describe('boardFeed', () => {
  it('lists the board tasks with replies and unmet dependencies', () => {
    const feed = boardFeed('web')
    const byId = new Map(feed.tasks.map((t) => [t.id, t]))

    expect(feed.tasks.map((t) => t.id)).not.toContain(ids.other)
    expect(byId.get(ids.api)).toMatchObject({
      status: 'claimed',
      claimedBy: 'w1',
      key: 'api',
      paths: ['src/api'],
      participants: expect.arrayContaining(['w1', 'w2']),
    })
    expect(byId.get(ids.api)?.leaseExpires).toBeGreaterThan(Date.now() / 1000)
    expect(byId.get(ids.ui)?.waitsOn).toEqual([`#${ids.api}`])
    expect(byId.get(ids.sig)?.waitsOn).toEqual([`#${ids.api}:api-ready`])
  })

  it('mixes board-wide posts into the timeline but not thread replies', () => {
    const posts = boardFeed('web').items.flatMap((i) =>
      i.type === 'post' ? [i.post] : [],
    )
    expect(posts.map((p) => p.body)).toEqual(['standup at 10'])
  })
})

describe('taskThread', () => {
  it('returns the posts in order with dependents', () => {
    const thread = taskThread(ids.api)
    expect(thread?.posts.map((p) => [p.author, p.kind])).toEqual([
      ['lead', 'task'],
      ['w1', 'claim'],
      ['w1', 'note'],
      ['w2', 'question'],
    ])
    expect(thread?.dependents).toEqual([ids.ui, ids.sig])
    expect(taskThread(999_999)).toBeNull()
  })

  it('clears a signal dependency once the signal is raised', () => {
    runPython(
      db,
      `b.raise_signal("w1", ${ids.api}, "api-ready", "use GET /api")`,
    )
    expect(taskThread(ids.sig)?.task.waitsOn).toEqual([])
    expect(taskThread(ids.api)?.signals).toMatchObject([
      { name: 'api-ready', note: 'use GET /api' },
    ])
  })

  it('links a follow-up back to the task it came from', () => {
    const fu = Number(
      runPython(
        db,
        `print(b.post_task("w1", "Found a bug", from_task=${ids.api})["task"]["id"])`,
      ),
    )
    expect(taskThread(fu)?.task.spawnedFrom).toBe(ids.api)
    expect(taskThread(ids.api)?.followUps).toContain(fu)
  })
})

describe('listAgents', () => {
  it('reports what each agent holds', () => {
    expect(listAgents().find((a) => a.name === 'w1')?.holding).toContain(
      ids.api,
    )
  })
})

describe('taskFingerprints', () => {
  it('changes when the hook renews a lease without touching updated_at', () => {
    const before = taskFingerprints().get(ids.api)?.print
    // The same statement the inbox hook runs to renew held leases.
    runPython(
      db,
      `import sqlite3
c = sqlite3.connect(${JSON.stringify(db)})
c.execute("UPDATE tasks SET lease_expires = lease_expires + 60 WHERE id = ?", (${ids.api},))
c.commit()`,
    )
    expect(taskFingerprints().get(ids.api)?.print).not.toBe(before)
  })
})

describe('archived boards', () => {
  it('are flagged in listBoards and left out of search', () => {
    const id = Number(
      runPython(
        db,
        `b.create_board("old", "lead")
print(b.post_task("lead", "Archived needle", board="old")["task"]["id"])
b.archive_board("lead", "old")`,
      ),
    )
    const old = listBoards().find((b) => b.name === 'old')
    expect(old?.archivedBy).toBe('lead')
    expect(listBoards().find((b) => b.name === 'web')?.archivedBy).toBeNull()
    expect(searchTasks('needle')).toEqual([])
    expect(searchTasks(`#${id}`)[0]?.id).toBe(id)
  })
})

describe('paused tasks', () => {
  it('carry who paused them and why, and count as paused, not ready', () => {
    const id = Number(
      runPython(
        db,
        `b.create_board("parked", "lead")
t = b.post_task("lead", "Needs a region", board="parked")["task"]["id"]
b.post_task("lead", "Runnable", board="parked")
b.pause_task("lead", t, "region disabled")
print(t)`,
      ),
    )
    const parked = listBoards().find((b) => b.name === 'parked')
    expect(parked?.counts).toEqual({ open: 1, paused: 1 })
    const task = boardFeed('parked').tasks.find((t) => t.id === id)
    expect(task).toMatchObject({
      status: 'open',
      pausedBy: 'lead',
      pauseReason: 'region disabled',
    })
    expect(boardFeed('web').tasks.every((t) => t.pausedBy === null)).toBe(true)
  })
})

describe('tasks awaiting input', () => {
  it('carry the question and count as needing input, not ready', () => {
    const id = Number(
      runPython(
        db,
        `b.create_board("ask", "lead")
t = b.post_task("lead", "Pick a region", board="ask")["task"]["id"]
b.post_task("lead", "Runnable", board="ask")
b.request_input("w1", t, "Which region?")
print(t)`,
      ),
    )
    const ask = listBoards().find((b) => b.name === 'ask')
    expect(ask?.needsInput).toBe(1)
    expect(ask?.counts).toEqual({ open: 1 })
    expect(taskThread(id)?.task).toMatchObject({
      inputRequestedBy: 'w1',
      inputQuestion: 'Which region?',
    })
    expect(taskThread(id)?.posts.at(-1)).toMatchObject({
      kind: 'input_requested',
      body: 'Which region?',
    })

    runPython(db, `b.reply("human", ${id}, "ap-southeast-2")`)
    expect(taskThread(id)?.task.inputRequestedBy).toBeNull()
    expect(listBoards().find((b) => b.name === 'ask')?.needsInput).toBe(0)
  })
})
