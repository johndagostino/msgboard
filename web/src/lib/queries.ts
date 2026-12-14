import { queryOptions } from '@tanstack/react-query'

import { getBoardFeed, getOverview, getTaskThread } from '#/server/functions'

export const overviewQuery = () =>
  queryOptions({ queryKey: ['overview'], queryFn: () => getOverview() })

export const feedQuery = (board: string) =>
  queryOptions({
    queryKey: ['feed', board],
    queryFn: () => getBoardFeed({ data: board }),
  })

export const threadQuery = (taskId: number) =>
  queryOptions({
    queryKey: ['thread', taskId],
    queryFn: () => getTaskThread({ data: taskId }),
  })
