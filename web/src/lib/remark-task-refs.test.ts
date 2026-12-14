import { describe, expect, it } from 'vitest'
import { unified } from 'unified'
import remarkParse from 'remark-parse'

import { TASK_HREF, remarkTaskRefs } from './remark-task-refs'
import type { Link, Root } from 'mdast'
import type { Node, Parent } from 'unist'

function links(markdown: string): Array<[string, string]> {
  const processor = unified().use(remarkParse).use(remarkTaskRefs)
  const tree = processor.runSync(processor.parse(markdown)) as Root
  const found: Array<[string, string]> = []
  const walk = (node: Node): void => {
    if (node.type === 'link') {
      const link = node as Link
      const text = link.children
        .map((c) => ('value' in c ? c.value : ''))
        .join('')
      found.push([text, link.url])
    }
    if ('children' in node) (node as Parent).children.forEach(walk)
  }
  walk(tree)
  return found
}

describe('remarkTaskRefs', () => {
  it('links #N references to the task', () => {
    expect(links('posted task: SSE secret (follow-up of #63)')).toEqual([
      ['#63', '?task=63'],
    ])
    expect(links('Absorbs #142. See #12, #13')).toEqual([
      ['#142', '?task=142'],
      ['#12', '?task=12'],
      ['#13', '?task=13'],
    ])
  })

  it('links "task N" prose without double-linking "Task #N"', () => {
    expect(links('Found during r122-approve (task 63).')).toEqual([
      ['task 63', '?task=63'],
    ])
    expect(links('Task #7 is done')).toEqual([['Task #7', '?task=7']])
  })

  it('leaves pull request and issue numbers alone', () => {
    expect(links('PR #13640 and pull request #5, issue #9, ticket #3')).toEqual(
      [],
    )
  })

  it('leaves code, existing links, entities and repo refs alone', () => {
    expect(links('run `git log #12` then\n\n```\n#13\n```')).toEqual([])
    expect(links('[see #14](https://example.com)')).toEqual([
      ['see #14', 'https://example.com'],
    ])
    expect(links('org/repo#15 and repo#16 and a##17')).toEqual([])
  })

  it('exposes a matcher for the hrefs it makes', () => {
    expect(TASK_HREF.exec('?task=63')?.[1]).toBe('63')
    expect(TASK_HREF.exec('https://example.com/?task=63')).toBeNull()
  })
})
