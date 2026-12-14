/**
 * Builds real msgboard databases for tests by driving the Python Board class,
 * so the web code is tested against the schema and rows the MCP server
 * actually writes.
 */
import { execFileSync } from 'node:child_process'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'

export const REPO: string = path.resolve(import.meta.dirname, '..', '..', '..')

/**
 * Runs Python with `b` bound to a Board on `db`. Whatever the script prints
 * is returned, so it can hand back ids.
 */
export function runPython(db: string, script: string): string {
  const program = `import json\nfrom msgboard.board import Board\nb = Board(${JSON.stringify(db)})\n${script}`
  return execFileSync(
    'uv',
    ['run', '--no-sync', '--directory', REPO, 'python', '-c', program],
    {
      encoding: 'utf8',
      env: { ...process.env, MSGBOARD_DB: db },
    },
  )
}

/** A fresh database in its own temp dir, set up by `script`. */
export function buildBoard(script = ''): string {
  const db = path.join(
    mkdtempSync(path.join(tmpdir(), 'msgboard-web-')),
    'board.db',
  )
  runPython(db, script)
  return db
}
