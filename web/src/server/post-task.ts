/**
 * Posting goes through the msgboard CLI (`msgboard post-task`) rather than
 * SQL from here, so keys, dependencies, cycle checks and the 'task' post are
 * handled by the same Board code the MCP server uses.
 */
import { execFile } from 'node:child_process'
import path from 'node:path'

import { dbPath } from './board-db.ts'
import type {
  BoardArchiveChange,
  BoardArchiveResult,
  NewTask,
  PostTaskResult,
  TaskReply,
  TaskReplyResult,
} from '../lib/types.ts'

function cliCommand(): [string, Array<string>] {
  const custom = process.env.MSGBOARD_CLI
  if (custom) {
    const [cmd, ...args] = custom.split(' ').filter(Boolean)
    return [cmd, args]
  }
  const repo = process.env.MSGBOARD_REPO ?? path.resolve(process.cwd(), '..')
  return ['uv', ['run', '--no-sync', '--directory', repo, 'msgboard']]
}

type CliOutput = { err: Error | null; stdout: string; stderr: string }

function runCli(args: Array<string>, input?: string): Promise<CliOutput> {
  const [cmd, baseArgs] = cliCommand()
  return new Promise((resolve) => {
    const child = execFile(
      cmd,
      [...baseArgs, '--db', dbPath(), ...args],
      { timeout: 30_000 },
      (err, stdout, stderr) => resolve({ err, stdout, stderr }),
    )
    child.stdin?.end(input)
  })
}

export async function postTaskViaCli(task: NewTask): Promise<PostTaskResult> {
  const { err, stdout, stderr } = await runCli(
    ['post-task'],
    JSON.stringify(task),
  )
  try {
    const out = JSON.parse(stdout) as
      { error: string } | { task: { id: number; board: string } }
    if ('error' in out) return { ok: false, error: out.error }
    return { ok: true, id: out.task.id, board: out.task.board }
  } catch {
    return {
      ok: false,
      error: (stderr || err?.message || 'msgboard post-task failed').trim(),
    }
  }
}

/** Archive or unarchive a board via `msgboard archive|unarchive`. */
export async function setArchivedViaCli(
  change: BoardArchiveChange,
): Promise<BoardArchiveResult> {
  const cmd = change.archived ? 'archive' : 'unarchive'
  const { err, stderr } = await runCli([
    cmd,
    change.board,
    '--as',
    change.author,
  ])
  if (!err) return { ok: true }
  return { ok: false, error: (stderr || err.message).trim() }
}

/**
 * Reply on a task's thread via `msgboard reply`. While the task is awaiting
 * input the board records the reply as an answer and clears the request.
 */
export async function replyViaCli(reply: TaskReply): Promise<TaskReplyResult> {
  const { err, stdout, stderr } = await runCli(
    ['reply', String(reply.taskId), '-', '--as', reply.author],
    reply.body,
  )
  try {
    const out = JSON.parse(stdout) as
      { error: string } | { kind: 'answer' | 'note'; post_id: number }
    if ('error' in out) return { ok: false, error: out.error }
    return { ok: true, kind: out.kind, postId: out.post_id }
  } catch {
    return {
      ok: false,
      error: (stderr || err?.message || 'msgboard reply failed').trim(),
    }
  }
}
