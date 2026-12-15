import { describe, expect, it } from 'vitest'

import { describeEvent, isEvent } from './event-row'
import type { Post } from '#/lib/types'

function post(kind: string, body: string, author = 'w4'): Post {
  return {
    id: 1,
    taskId: 2,
    taskTitle: null,
    author,
    kind,
    body,
    board: 'main',
    createdAt: 0,
  }
}

describe('isEvent', () => {
  it('treats board bookkeeping as events and content posts as messages', () => {
    for (const kind of [
      'claim',
      'release',
      'lapsed',
      'signal',
      'unblocked',
      'task',
    ]) {
      expect(isEvent(post(kind, ''))).toBe(true)
    }
    for (const kind of [
      'note',
      'done',
      'finding',
      'decision',
      'question',
      'approved',
    ]) {
      expect(isEvent(post(kind, ''))).toBe(false)
    }
  })
})

describe('describeEvent', () => {
  it('shows a task pause with its reason as detail', () => {
    const view = describeEvent(
      post('paused', 'released and paused by w4: region disabled'),
    )
    expect(view).toMatchObject({
      summary: 'released and paused by w4',
      detail: 'region disabled',
    })
  })

  it('treats a reopen as an event and keeps its reason', () => {
    const reopen = post('reopened', 'reopened paused by lead: still needed')
    expect(isEvent(reopen)).toBe(true)
    expect(describeEvent(reopen)).toMatchObject({
      summary: 'reopened paused by lead',
      detail: 'still needed',
    })
  })

  it('drops the generated claim text', () => {
    const view = describeEvent(post('claim', 'w4 claimed task'))
    expect(view).toMatchObject({
      actor: 'w4',
      summary: 'claimed this task',
      detail: undefined,
    })
  })

  it('keeps the release reason as detail', () => {
    const view = describeEvent(post('release', 'Private EKS API unreachable'))
    expect(view).toMatchObject({
      actor: 'w4',
      summary: 'released this task',
      detail: 'Private EKS API unreachable',
    })
  })

  it('names the agent whose lease lapsed, not the board', () => {
    const view = describeEvent(
      post('lapsed', 'lease held by w4 lapsed', 'board'),
    )
    expect(view).toMatchObject({ actor: 'w4', summary: "'s lease lapsed" })
  })

  it('points a follow-up task at its origin', () => {
    const view = describeEvent(
      post('task', 'posted task: Fix it (follow-up of #63)'),
    )
    expect(view.summary).toBe('posted this task as a follow-up of #63')
  })

  it('splits a signal into its name and note', () => {
    const view = describeEvent(
      post('signal', 'signal api-ready raised: use Board.foo()'),
    )
    expect(view).toMatchObject({
      summary: 'raised signal **api-ready**',
      detail: 'use Board.foo()',
    })
  })

  it('shows board-generated dependency notices without an actor', () => {
    const view = describeEvent(
      post(
        'blocked',
        'dependency #40 (migrate) abandoned: logs are deleted',
        'board',
      ),
    )
    expect(view).toMatchObject({
      actor: null,
      summary: 'dependency #40 (migrate) abandoned',
      detail: 'logs are deleted',
    })
  })
})
