import { describe, expect, it } from 'vitest'

import { matchesFilter } from './task-table'
import type { TaskSummary } from '#/lib/types'

const task = {
  id: 63,
  key: 'r122-approve',
  title: 'Decision brief for RFC 122',
  claimedBy: 'sec-worker',
  reviewer: null,
  createdBy: 'lead',
  paths: ['docs/rfc/122.md'],
} as TaskSummary

describe('matchesFilter', () => {
  it('needs every word somewhere in the number, key, title, agents or paths', () => {
    expect(matchesFilter(task, '')).toBe(true)
    expect(matchesFilter(task, '#63')).toBe(true)
    expect(matchesFilter(task, 'RFC sec-worker')).toBe(true)
    expect(matchesFilter(task, 'docs/rfc approve')).toBe(true)
    expect(matchesFilter(task, 'rfc waf')).toBe(false)
  })
})
