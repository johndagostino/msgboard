import { findAndReplace } from 'mdast-util-find-and-replace'

import type { Link, Root } from 'mdast'

/**
 * `#63`, but not `&#63;`, `/#63`, `repo#63`, `##63`, or a pull request or
 * issue number such as `PR #13640`.
 */
const TASK_REF =
  /(?<![\w&#/])(?<!\b(?:PRs?|pull requests?|issues?|tickets?)\s+)#(\d+)\b/gi
/** Prose like "found during task 63" or "Task #12". */
const TASK_WORD = /\btasks?\s+#?(\d+)\b/gi

export const TASK_HREF = /^\?task=(\d+)$/

function toLink(value: string, id: string): Link {
  return {
    type: 'link',
    url: `?task=${id}`,
    children: [{ type: 'text', value }],
  }
}

/**
 * Turns task references like `#63` in prose into links to that task's
 * thread. Code spans and blocks are left alone, as are existing links.
 */
export function remarkTaskRefs() {
  return (tree: Root): void => {
    findAndReplace(
      tree,
      [
        [TASK_WORD, toLink],
        [TASK_REF, toLink],
      ],
      { ignore: ['link', 'linkReference'] },
    )
  }
}
