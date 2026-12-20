/**
 * Read-only access to a msgboard SQLite database.
 *
 * Like msgboard-watch, this opens the file read-only and reads it with plain
 * SQL, so a browser watching a live board can never migrate its schema under
 * a running MCP server.
 */
import { existsSync } from 'node:fs'
import path from 'node:path'
import { DatabaseSync } from 'node:sqlite'

import type {
  AgentSummary,
  BoardFeed,
  BoardSummary,
  FeedItem,
  Post,
  SignalInfo,
  TaskStatus,
  TaskSummary,
  TaskThread,
} from '../lib/types.ts'

type Row = Record<string, unknown>

let cached: { path: string; db: DatabaseSync } | null = null

export function dbPath(): string {
  const fromEnv = process.env.MSGBOARD_DB
  if (fromEnv) return path.resolve(fromEnv)
  return path.resolve(process.cwd(), '..', 'msgboard.db')
}

export function openDb(): DatabaseSync {
  const p = dbPath()
  if (cached?.path === p) return cached.db
  if (!existsSync(p)) {
    throw new Error(`no board database at ${p} (set MSGBOARD_DB)`)
  }
  const db = new DatabaseSync(p, { readOnly: true, timeout: 5000 })
  cached = { path: p, db }
  return db
}

function all(
  sql: string,
  ...params: Array<string | number | null>
): Array<Row> {
  return openDb()
    .prepare(sql)
    .all(...params)
}

function get(
  sql: string,
  ...params: Array<string | number | null>
): Row | undefined {
  return openDb()
    .prepare(sql)
    .get(...params)
}

function jsonList(raw: unknown): Array<string> {
  if (typeof raw !== 'string') return []
  try {
    const value: unknown = JSON.parse(raw)
    return Array.isArray(value) ? value.map(String) : []
  } catch {
    return []
  }
}

const str = (v: unknown): string | null => (v == null ? null : String(v))
const num = (v: unknown): number | null => (v == null ? null : Number(v))

export function dataVersion(): number {
  return Number(get('PRAGMA data_version')?.data_version ?? 0)
}

export function maxPostId(): number {
  return Number(get('SELECT COALESCE(MAX(id), 0) AS m FROM posts')?.m ?? 0)
}

export function maxTaskUpdate(): number {
  return Number(
    get('SELECT COALESCE(MAX(updated_at), 0) AS m FROM tasks')?.m ?? 0,
  )
}

function toPost(r: Row): Post {
  return {
    id: Number(r.id),
    taskId: num(r.task_id),
    taskTitle: str(r.task_title),
    author: String(r.author),
    kind: String(r.kind ?? 'note'),
    body: String(r.body),
    board: String(r.board ?? 'main'),
    createdAt: Number(r.created_at),
  }
}

type Graph = {
  blocked: Map<number, Array<number>>
  blockedSignals: Map<number, Array<[number, string]>>
  deps: Map<number, Array<number>>
  raised: Map<number, Array<string>>
}

function push<TKey, TValue>(
  m: Map<TKey, Array<TValue>>,
  k: TKey,
  v: TValue,
): void {
  const list = m.get(k)
  if (list) list.push(v)
  else m.set(k, [v])
}

function loadGraph(): Graph {
  const g: Graph = {
    blocked: new Map(),
    blockedSignals: new Map(),
    deps: new Map(),
    raised: new Map(),
  }
  for (const r of all(
    'SELECT d.task_id, d.depends_on_id, t.status FROM task_deps d ' +
      'JOIN tasks t ON t.id = d.depends_on_id ORDER BY d.depends_on_id',
  )) {
    push(g.deps, Number(r.task_id), Number(r.depends_on_id))
    if (r.status !== 'done') {
      push(g.blocked, Number(r.task_id), Number(r.depends_on_id))
    }
  }
  for (const r of all(
    'SELECT task_id, name FROM task_signals ORDER BY raised_at, name',
  )) {
    push(g.raised, Number(r.task_id), String(r.name))
  }
  for (const r of all(
    'SELECT d.task_id, d.depends_on_id, d.signal FROM signal_deps d ' +
      "JOIN tasks t ON t.id = d.depends_on_id WHERE t.status != 'done' " +
      'ORDER BY d.depends_on_id, d.signal',
  )) {
    const up = Number(r.depends_on_id)
    const sig = String(r.signal)
    push(g.deps, Number(r.task_id), up)
    if (g.raised.get(up)?.includes(sig)) continue
    push(g.blockedSignals, Number(r.task_id), [up, sig])
  }
  return g
}

type ReplyStats = { count: number; last: number | null; authors: Array<string> }

function replyStats(
  where: string,
  ...params: Array<string | number>
): Map<number, ReplyStats> {
  const stats = new Map<number, ReplyStats>()
  for (const r of all(
    `SELECT task_id, COUNT(*) AS n, MAX(created_at) AS last, ` +
      `GROUP_CONCAT(DISTINCT author) AS authors FROM posts ` +
      `WHERE task_id IS NOT NULL ${where} GROUP BY task_id`,
    ...params,
  )) {
    stats.set(Number(r.task_id), {
      count: Number(r.n),
      last: num(r.last),
      authors: String(r.authors ?? '')
        .split(',')
        .filter(Boolean),
    })
  }
  return stats
}

function toTask(r: Row, g: Graph, stats: Map<number, ReplyStats>): TaskSummary {
  const id = Number(r.id)
  const status = String(r.status) as TaskStatus
  const blocked = g.blocked.get(id) ?? []
  const blockedSignals = g.blockedSignals.get(id) ?? []
  const waits: Array<[number, string]> = [
    ...blocked.map((i): [number, string] => [i, `#${i}`]),
    ...blockedSignals.map(([i, s]): [number, string] => [i, `#${i}:${s}`]),
  ].sort((a, b) => a[0] - b[0])
  const s = stats.get(id)
  const live = status !== 'done' && status !== 'abandoned'
  return {
    id,
    board: String(r.board ?? 'main'),
    key: str(r.key),
    title: String(r.title),
    body: String(r.body ?? ''),
    status,
    priority: Number(r.priority ?? 0),
    createdBy: String(r.created_by),
    claimedBy: str(r.claimed_by),
    reviewer: str(r.reviewer),
    reviewedBy: str(r.reviewed_by),
    needsReview: Boolean(r.needs_review),
    leaseExpires:
      status === 'claimed' || status === 'review' ? num(r.lease_expires) : null,
    createdAt: Number(r.created_at),
    updatedAt: Number(r.updated_at),
    paths: jsonList(r.paths),
    specs: jsonList(r.specs),
    result: str(r.result),
    spawnedFrom: num(r.spawned_from),
    pausedBy:
      status === 'open' && r.paused_at != null
        ? String(r.paused_by ?? '?')
        : null,
    pauseReason:
      status === 'open' && r.paused_at != null
        ? String(r.pause_reason ?? '')
        : '',
    // SELECT * rows from databases older than input requests lack the columns.
    inputRequestedBy:
      live && r.input_requested_at != null
        ? String(r.input_requested_by ?? '?')
        : null,
    inputQuestion:
      live && r.input_requested_at != null
        ? String(r.input_question ?? '')
        : '',
    dependsOn: [...new Set(g.deps.get(id) ?? [])],
    waitsOn: status === 'open' ? waits.map(([, label]) => label) : [],
    signals: g.raised.get(id) ?? [],
    replyCount: s?.count ?? 0,
    lastReplyAt: s?.last ?? null,
    participants: s?.authors ?? [],
  }
}

export function listBoards(): Array<BoardSummary> {
  const boards = new Map<string, BoardSummary>()
  const blank = (name: string): BoardSummary => ({
    name,
    description: '',
    instructions: '',
    pausedBy: null,
    pauseReason: '',
    archivedBy: null,
    needsInput: 0,
    counts: {},
    lastPostId: 0,
    lastActivityAt: null,
  })
  for (const r of all('SELECT * FROM boards ORDER BY name')) {
    const b = blank(String(r.name))
    b.description = String(r.description ?? '')
    b.instructions = String(r.instructions ?? '')
    if (r.paused_at != null) {
      b.pausedBy = String(r.paused_by ?? '?')
      b.pauseReason = String(r.pause_reason ?? '')
    }
    if (r.archived_at != null) b.archivedBy = String(r.archived_by ?? '?')
    boards.set(b.name, b)
  }
  const g = loadGraph()
  // SELECT * so databases older than task pausing (no paused_at) still load.
  for (const r of all('SELECT * FROM tasks')) {
    const name = String(r.board)
    const b = boards.get(name) ?? blank(name)
    boards.set(name, b)
    const id = Number(r.id)
    const isBlocked =
      r.status === 'open' &&
      ((g.blocked.get(id)?.length ?? 0) > 0 ||
        (g.blockedSignals.get(id)?.length ?? 0) > 0)
    const awaitingInput = r.input_requested_at != null
    if (awaitingInput) b.needsInput += 1
    const isPaused = r.status === 'open' && r.paused_at != null
    const label = isPaused
      ? 'paused'
      : isBlocked
        ? 'blocked'
        : (String(r.status) as TaskStatus)
    // An open task awaiting input is not ready; needsInput counts it.
    if (label === 'open' && awaitingInput) continue
    b.counts[label] = (b.counts[label] ?? 0) + 1
  }
  for (const r of all(
    'SELECT board, MAX(id) AS last_id, MAX(created_at) AS last_at FROM posts GROUP BY board',
  )) {
    const b = boards.get(String(r.board))
    if (!b) continue
    b.lastPostId = Number(r.last_id)
    b.lastActivityAt = num(r.last_at)
  }
  if (!boards.has('main')) boards.set('main', blank('main'))
  return [...boards.values()].sort((a, b) =>
    a.name === 'main'
      ? -1
      : b.name === 'main'
        ? 1
        : a.name.localeCompare(b.name),
  )
}

/** Names of archived boards; empty on databases older than archiving. */
export function archivedBoards(): Array<string> {
  const cols = all('PRAGMA table_info(boards)').map((r) => String(r.name))
  if (!cols.includes('archived_at')) return []
  return all(
    'SELECT name FROM boards WHERE archived_at IS NOT NULL ORDER BY name',
  ).map((r) => String(r.name))
}

export function listAgents(): Array<AgentSummary> {
  const holding = new Map<string, Array<number>>()
  const reviewing = new Map<string, Array<number>>()
  for (const r of all(
    "SELECT id, status, claimed_by, reviewer FROM tasks WHERE status IN ('claimed', 'review')",
  )) {
    if (r.status === 'claimed' && r.claimed_by)
      push(holding, String(r.claimed_by), Number(r.id))
    if (r.status === 'review' && r.reviewer)
      push(reviewing, String(r.reviewer), Number(r.id))
  }
  return all(
    'SELECT name, last_seen_at FROM agents ORDER BY last_seen_at DESC',
  ).map((r) => ({
    name: String(r.name),
    lastSeenAt: Number(r.last_seen_at),
    holding: holding.get(String(r.name)) ?? [],
    reviewing: reviewing.get(String(r.name)) ?? [],
  }))
}

export function boardFeed(board: string, postLimit = 300): BoardFeed {
  const g = loadGraph()
  const stats = replyStats('AND board = ?', board)
  const tasks = all(
    'SELECT * FROM tasks WHERE board = ? ORDER BY created_at',
    board,
  ).map((r) => toTask(r, g, stats))
  const posts = all(
    'SELECT * FROM posts WHERE board = ? AND task_id IS NULL ORDER BY id DESC LIMIT ?',
    board,
    postLimit,
  )
    .reverse()
    .map(toPost)
  const items: Array<FeedItem> = [
    ...tasks.map((task): FeedItem => ({
      type: 'task',
      at: task.createdAt,
      task,
    })),
    ...posts.map((post): FeedItem => ({
      type: 'post',
      at: post.createdAt,
      post,
    })),
  ].sort((a, b) => a.at - b.at)
  return {
    board: listBoards().find((b) => b.name === board) ?? null,
    items,
    tasks,
  }
}

export function taskThread(taskId: number): TaskThread | null {
  const row = get('SELECT * FROM tasks WHERE id = ?', taskId)
  if (!row) return null
  const task = toTask(row, loadGraph(), replyStats('AND task_id = ?', taskId))
  const signals: Array<SignalInfo> = all(
    'SELECT * FROM task_signals WHERE task_id = ? ORDER BY raised_at',
    taskId,
  ).map((r) => ({
    name: String(r.name),
    note: String(r.note ?? ''),
    raisedBy: String(r.raised_by),
    raisedAt: Number(r.raised_at),
  }))
  const dependents = all(
    'SELECT task_id FROM task_deps WHERE depends_on_id = ? ' +
      'UNION SELECT task_id FROM signal_deps WHERE depends_on_id = ? ORDER BY task_id',
    taskId,
    taskId,
  ).map((r) => Number(r.task_id))
  const followUps = all(
    'SELECT id FROM tasks WHERE spawned_from = ? ORDER BY id',
    taskId,
  ).map((r) => Number(r.id))
  const posts = all(
    'SELECT p.*, t.title AS task_title FROM posts p LEFT JOIN tasks t ON t.id = p.task_id ' +
      'WHERE p.task_id = ? ORDER BY p.id',
    taskId,
  ).map(toPost)
  return { task, signals, dependents, followUps, posts }
}

export function postsAfter(afterId: number, limit = 500): Array<Post> {
  return all(
    'SELECT p.*, t.title AS task_title FROM posts p LEFT JOIN tasks t ON t.id = p.task_id ' +
      'WHERE p.id > ? ORDER BY p.id LIMIT ?',
    afterId,
    limit,
  ).map(toPost)
}

/**
 * One line per task covering everything the UI shows about it. Lease renewals
 * from the hook do not bump updated_at, so diffing these is how a change to
 * any task is spotted.
 */
export function taskFingerprints(): Map<
  number,
  { board: string; print: string }
> {
  const prints = new Map<number, { board: string; print: string }>()
  for (const r of all(
    'SELECT id, board, status, claimed_by, reviewer, lease_expires, updated_at FROM tasks',
  )) {
    prints.set(Number(r.id), {
      board: String(r.board),
      print: [
        r.status,
        r.claimed_by,
        r.reviewer,
        r.lease_expires,
        r.updated_at,
      ].join('|'),
    })
  }
  return prints
}

const SEARCH_STATUS_RANK =
  "CASE status WHEN 'claimed' THEN 0 WHEN 'review' THEN 1 WHEN 'open' THEN 2 " +
  "WHEN 'done' THEN 3 ELSE 4 END"

function likeTerm(term: string): string {
  return `%${term.toLowerCase().replace(/[\\%_]/g, (c) => `\\${c}`)}%`
}

/**
 * Tasks on every board matching all words of `query` in their title, key,
 * body, paths or result. A bare number (`63` or `#63`) puts that task first.
 * Live work ranks above finished work. Archived boards are searched only by
 * task number.
 */
export function searchTasks(query: string, limit = 25): Array<TaskSummary> {
  const q = query.trim()
  const idMatch = /^#?(\d+)$/.exec(q)
  const terms = idMatch ? [] : q.split(/\s+/).filter(Boolean)
  const haystack =
    "LOWER(title || ' ' || COALESCE(key, '') || ' ' || body || ' ' || paths || ' ' || COALESCE(result, ''))"
  const where = terms.map(() => `${haystack} LIKE ? ESCAPE '\\'`)
  const params: Array<string | number> = terms.map(likeTerm)
  let order = `${SEARCH_STATUS_RANK}, updated_at DESC`
  if (idMatch) {
    where.push('(id = ? OR CAST(id AS TEXT) LIKE ?)')
    params.push(Number(idMatch[1]), `${idMatch[1]}%`)
    order = `id != ${Number(idMatch[1])}, ${order}`
  } else {
    const hidden = archivedBoards()
    if (hidden.length) {
      where.push(`board NOT IN (${hidden.map(() => '?').join(',')})`)
      params.push(...hidden)
    }
  }
  const rows = all(
    `SELECT * FROM tasks ${where.length ? `WHERE ${where.join(' AND ')}` : ''} ` +
      `ORDER BY ${order} LIMIT ?`,
    ...params,
    limit,
  )
  if (!rows.length) return []
  const g = loadGraph()
  const ids = rows.map((r) => Number(r.id))
  const stats = replyStats(
    `AND task_id IN (${ids.map(() => '?').join(',')})`,
    ...ids,
  )
  return rows.map((r) => toTask(r, g, stats))
}
