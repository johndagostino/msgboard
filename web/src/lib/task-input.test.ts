import { describe, expect, it } from 'vitest'

import { parseDeps, splitList } from './task-input'

describe('splitList', () => {
  it('splits on commas and newlines and drops blanks', () => {
    expect(splitList('web/src, src/a.py\n\n  tests/ ,')).toEqual([
      'web/src',
      'src/a.py',
      'tests/',
    ])
    expect(splitList('   ')).toEqual([])
  })
})

describe('parseDeps', () => {
  it('turns ids into numbers and keeps keys and key:signal as strings', () => {
    expect(parseDeps('#12, 7, api-schema, api-schema:api-ready')).toEqual([
      12,
      7,
      'api-schema',
      'api-schema:api-ready',
    ])
  })
})
