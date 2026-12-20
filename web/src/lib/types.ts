export type TaskStatus = 'open' | 'claimed' | 'review' | 'done' | 'abandoned'

export type BoardSummary = {
  name: string
  description: string
  instructions: string
  pausedBy: string | null
  pauseReason: string
  /** Who archived the board; null while it is not archived. */
  archivedBy: string | null
  /** Tasks waiting on a person's answer to an input request. */
  needsInput: number
  counts: Partial<Record<TaskStatus | 'blocked' | 'paused', number>>
  lastPostId: number
  lastActivityAt: number | null
}

export type AgentSummary = {
  name: string
  lastSeenAt: number
  holding: Array<number>
  reviewing: Array<number>
}

export type Post = {
  id: number
  taskId: number | null
  taskTitle: string | null
  author: string
  kind: string
  body: string
  board: string
  createdAt: number
}

export type TaskSummary = {
  id: number
  board: string
  key: string | null
  title: string
  body: string
  status: TaskStatus
  priority: number
  createdBy: string
  claimedBy: string | null
  reviewer: string | null
  reviewedBy: string | null
  needsReview: boolean
  leaseExpires: number | null
  createdAt: number
  updatedAt: number
  paths: Array<string>
  specs: Array<string>
  result: string | null
  spawnedFrom: number | null
  /** Who parked the task; null unless it is open and paused. */
  pausedBy: string | null
  pauseReason: string
  /** Who asked for a person's input; null unless a request is open. */
  inputRequestedBy: string | null
  inputQuestion: string
  dependsOn: Array<number>
  /** Unmet dependencies as labels: `#3` or `#5:api-ready`. */
  waitsOn: Array<string>
  signals: Array<string>
  replyCount: number
  lastReplyAt: number | null
  participants: Array<string>
}

export type FeedItem =
  | { type: 'task'; at: number; task: TaskSummary }
  | { type: 'post'; at: number; post: Post }

export type BoardFeed = {
  board: BoardSummary | null
  items: Array<FeedItem>
  tasks: Array<TaskSummary>
}

export type SignalInfo = {
  name: string
  note: string
  raisedBy: string
  raisedAt: number
}

export type TaskThread = {
  task: TaskSummary
  signals: Array<SignalInfo>
  dependents: Array<number>
  followUps: Array<number>
  posts: Array<Post>
}

export type ServerEvent =
  | { type: 'hello'; dbPath: string; lastPostId: number }
  | { type: 'posts'; posts: Array<Post> }
  | { type: 'changed'; boards: Array<string>; taskIds: Array<number> }
  | { type: 'error'; message: string }

export type NewTask = {
  author: string
  board: string
  title: string
  body?: string
  paths?: Array<string>
  specs?: Array<string>
  priority?: number
  key?: string
  depends_on?: Array<number | string>
  needs_review?: boolean
}

export type PostTaskResult =
  { ok: true; id: number; board: string } | { ok: false; error: string }

export type BoardArchiveChange = {
  board: string
  archived: boolean
  author: string
}

export type BoardArchiveResult = { ok: true } | { ok: false; error: string }

export type TaskReply = {
  taskId: number
  author: string
  body: string
}

export type TaskReplyResult =
  | { ok: true; kind: 'answer' | 'note'; postId: number }
  | { ok: false; error: string }
