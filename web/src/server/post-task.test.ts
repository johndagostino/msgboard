import { beforeAll, describe, expect, it } from 'vitest'

import { postTaskViaCli, replyViaCli, setArchivedViaCli } from './post-task'
import { listBoards, taskThread } from './board-db'
import { REPO, buildBoard, runPython } from '#/test/board-fixture'

let db: string
let upstream: number

beforeAll(() => {
  db = buildBoard(
    'b.create_board("web", "lead")\nb.post_task("lead", "Up", board="web", key="up")',
  )
  upstream = 1
  process.env.MSGBOARD_DB = db
  process.env.MSGBOARD_REPO = REPO
})

describe('postTaskViaCli', () => {
  it('posts through the msgboard CLI with keys and dependencies resolved', async () => {
    const result = await postTaskViaCli({
      author: 'human',
      board: 'web',
      title: 'From the browser',
      body: 'details',
      paths: ['web/src'],
      key: 'browser',
      depends_on: ['up'],
      needs_review: true,
    })

    expect(result).toMatchObject({ ok: true, board: 'web' })
    if (!result.ok) return
    const thread = taskThread(result.id)
    expect(thread?.task).toMatchObject({
      title: 'From the browser',
      createdBy: 'human',
      key: 'browser',
      paths: ['web/src'],
      needsReview: true,
      dependsOn: [upstream],
      waitsOn: [`#${upstream}`],
    })
    expect(thread?.posts[0]).toMatchObject({ kind: 'task', author: 'human' })
  })

  it('returns the board error instead of throwing', async () => {
    const dup = await postTaskViaCli({
      author: 'human',
      board: 'web',
      title: 'Again',
      key: 'up',
    })
    expect(dup.ok).toBe(false)
    if (!dup.ok) expect(dup.error).toMatch(/key 'up' is already used/)

    const missing = await postTaskViaCli({
      author: 'human',
      board: 'nope',
      title: 'x',
    })
    expect(missing).toMatchObject({
      ok: false,
      error: expect.stringContaining('nope'),
    })
  })
})

describe('setArchivedViaCli', () => {
  it('archives and unarchives a board as the given author', async () => {
    const archived = await setArchivedViaCli({
      board: 'web',
      archived: true,
      author: 'ui-user',
    })
    expect(archived).toEqual({ ok: true })
    expect(listBoards().find((b) => b.name === 'web')?.archivedBy).toBe(
      'ui-user',
    )

    expect(
      await setArchivedViaCli({ board: 'web', archived: false, author: 'x' }),
    ).toEqual({ ok: true })
    expect(listBoards().find((b) => b.name === 'web')?.archivedBy).toBeNull()
  })

  it('returns the refusal for main', async () => {
    const result = await setArchivedViaCli({
      board: 'main',
      archived: true,
      author: 'human',
    })
    expect(result).toMatchObject({
      ok: false,
      error: expect.stringContaining('cannot be archived'),
    })
  })
})

describe('replyViaCli', () => {
  it('answers an open input request, then posts plain notes', async () => {
    const posted = await postTaskViaCli({
      author: 'lead',
      board: 'web',
      title: 'Asks a person',
    })
    if (!posted.ok) throw new Error(posted.error)
    runPython(db, `b.request_input("w1", ${posted.id}, "Which region?")`)

    const answer = await replyViaCli({
      taskId: posted.id,
      author: 'sam',
      body: 'ap-southeast-2\nand keep it private',
    })
    expect(answer).toMatchObject({ ok: true, kind: 'answer' })
    const thread = taskThread(posted.id)
    expect(thread?.task.inputRequestedBy).toBeNull()
    expect(thread?.posts.at(-1)).toMatchObject({
      author: 'sam',
      kind: 'answer',
      body: 'ap-southeast-2\nand keep it private',
    })

    expect(
      await replyViaCli({ taskId: posted.id, author: 'sam', body: 'thanks' }),
    ).toMatchObject({ ok: true, kind: 'note' })
  })

  it('returns the board error for a missing task', async () => {
    expect(
      await replyViaCli({ taskId: 999_999, author: 'sam', body: 'hi' }),
    ).toMatchObject({ ok: false, error: expect.stringContaining('999999') })
  })
})
