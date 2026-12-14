/**
 * Posting goes through the msgboard CLI (`msgboard post-task`) rather than
 * SQL from here, so keys, dependencies, cycle checks and the 'task' post are
 * handled by the same Board code the MCP server uses.
 */
import { execFile } from 'node:child_process'
import path from 'node:path'

import { dbPath } from './board-db.ts'
import type { NewTask, PostTaskResult } from '../lib/types.ts'

function cliCommand(): [string, Array<string>] {
  const custom = process.env.MSGBOARD_CLI
  if (custom) {
    const [cmd, ...args] = custom.split(' ').filter(Boolean)
    return [cmd, args]
  }
  const repo = process.env.MSGBOARD_REPO ?? path.resolve(process.cwd(), '..')
  return ['uv', ['run', '--no-sync', '--directory', repo, 'msgboard']]
}

export function postTaskViaCli(task: NewTask): Promise<PostTaskResult> {
  const [cmd, baseArgs] = cliCommand()
  const args = [...baseArgs, '--db', dbPath(), 'post-task']
  return new Promise((resolve) => {
    const child = execFile(
      cmd,
      args,
      { timeout: 30_000 },
      (err, stdout, stderr) => {
        try {
          const out = JSON.parse(stdout) as
            { error: string } | { task: { id: number; board: string } }
          if ('error' in out) resolve({ ok: false, error: out.error })
          else resolve({ ok: true, id: out.task.id, board: out.task.board })
        } catch {
          resolve({
            ok: false,
            error: (
              stderr ||
              err?.message ||
              'msgboard post-task failed'
            ).trim(),
          })
        }
      },
    )
    child.stdin?.end(JSON.stringify(task))
  })
}
