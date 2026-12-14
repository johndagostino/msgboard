import { beforeAll, describe, expect, it } from 'vitest'

import { searchTasks } from './board-db'
import { buildBoard, runPython } from '#/test/board-fixture'

let ids: Record<string, number>

beforeAll(() => {
  const db = buildBoard()
  ids = JSON.parse(
    runPython(
      db,
      `
b.create_board("security", "lead")
redis = b.post_task("lead", "SSE task leaks Valkey AUTH token", board="security",
    key="sse-redis", body="REDIS_URL is plaintext in the ECS environment",
    paths=["infra/production-fargate/main.tf"])["task"]["id"]
waf = b.post_task("lead", "WAF rate limits", board="security", key="waf")["task"]["id"]
done = b.post_task("lead", "Rotate the Valkey token")["task"]["id"]
b.claim("w1", done)
b.complete("w1", done, "rotated 100% of tokens")
pct = b.post_task("lead", "Literal 100% match")["task"]["id"]
print(json.dumps({"redis": redis, "waf": waf, "done": done, "pct": pct}))
`,
    ).trim(),
  )
  process.env.MSGBOARD_DB = db
})

const found = (q: string): Array<number> => searchTasks(q).map((t) => t.id)

describe('searchTasks', () => {
  it('finds a task by number, with or without #', () => {
    expect(found(`#${ids.waf}`)[0]).toBe(ids.waf)
    expect(found(String(ids.waf))[0]).toBe(ids.waf)
  })

  it('matches every word across title, key, body and paths, ignoring case', () => {
    expect(found('valkey auth')).toEqual([ids.redis])
    expect(found('sse-redis')).toEqual([ids.redis])
    expect(found('redis_url plaintext')).toEqual([ids.redis])
    expect(found('production-fargate')).toEqual([ids.redis])
    expect(found('valkey nothing-like-this')).toEqual([])
  })

  it('searches every board and puts open work before done work', () => {
    const results = searchTasks('valkey')
    expect(results.map((t) => t.id)).toEqual([ids.redis, ids.done])
    expect(results.map((t) => t.board)).toEqual(['security', 'main'])
  })

  it('treats % and _ as literal characters', () => {
    expect(found('100%')).toEqual([ids.pct, ids.done])
    expect(found('redis_url')).toEqual([ids.redis])
    expect(found('redis%url')).toEqual([])
  })

  it('lists active tasks first when the query is empty', () => {
    const results = searchTasks('')
    expect(results.at(-1)?.id).toBe(ids.done)
    expect(results).toHaveLength(4)
  })
})
