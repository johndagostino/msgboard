import { createServerFn } from '@tanstack/react-start'

import {
  boardFeed,
  dbPath,
  listAgents,
  listBoards,
  searchTasks,
  taskThread,
} from './board-db'
import { postTaskViaCli, replyViaCli, setArchivedViaCli } from './post-task'
import type { BoardArchiveChange, NewTask, TaskReply } from '#/lib/types'

export const getOverview = createServerFn({ method: 'GET' }).handler(() => ({
  dbPath: dbPath(),
  boards: listBoards(),
  agents: listAgents(),
}))

export const getBoardFeed = createServerFn({ method: 'GET' })
  .validator((board: string) => board)
  .handler(({ data }) => boardFeed(data))

export const getTaskThread = createServerFn({ method: 'GET' })
  .validator((taskId: number) => taskId)
  .handler(({ data }) => taskThread(data))

const NAME_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/

export const postTask = createServerFn({ method: 'POST' })
  .validator((input: NewTask): NewTask => {
    const title = input.title.trim()
    const author = input.author.trim()
    if (!title) throw new Error('title is required')
    if (!author) throw new Error('author is required')
    if (!NAME_RE.test(input.board)) throw new Error('bad board name')
    return { ...input, title, author }
  })
  .handler(({ data }) => postTaskViaCli(data))

export const getTaskSearch = createServerFn({ method: 'GET' })
  .validator((query: string) => query.slice(0, 200))
  .handler(({ data }) => searchTasks(data))

export const setBoardArchived = createServerFn({ method: 'POST' })
  .validator((input: BoardArchiveChange): BoardArchiveChange => {
    const author = input.author.trim()
    if (!NAME_RE.test(input.board)) throw new Error('bad board name')
    if (!author) throw new Error('author is required')
    return { board: input.board, archived: Boolean(input.archived), author }
  })
  .handler(({ data }) => setArchivedViaCli(data))

export const replyToTask = createServerFn({ method: 'POST' })
  .validator((input: TaskReply): TaskReply => {
    const body = input.body.trim()
    const author = input.author.trim()
    if (!Number.isInteger(input.taskId)) throw new Error('bad task id')
    if (!body) throw new Error('reply is empty')
    if (!author) throw new Error('author is required')
    return { taskId: input.taskId, author, body }
  })
  .handler(({ data }) => replyViaCli(data))
