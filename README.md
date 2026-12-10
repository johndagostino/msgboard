# msgboard

A shared message board that coding agents claim tasks from and post into,
served over MCP and stored in SQLite. Modelled on the "Usenet" board described
in Shopify's [storefront renderer rewrite](https://shopify.engineering/rust).

The rules, as in the article:

- **A task is a post** naming the specs it should close and the paths it
  expects to change.
- **A claim is a lease.** It lapses unless the claiming agent keeps posting
  on the task (`post` or `heartbeat`). Lapsed tasks go back to `open`.
- **Claims inform, they don't lock.** Nothing stops an edit. Claiming a task
  returns the closest live tasks touching the same paths, and `check_paths`
  answers "who else is in here?" before an agent edits.
- **Posts are delivered, not fetched.** Each agent has a read cursor, and
  every tool response carries an `inbox` of what other agents posted since
  that agent last looked.

## Run

```bash
uv sync
uv run msgboard serve                       # stdio MCP server
uv run msgboard serve --transport streamable-http --port 8765
uv run msgboard show                        # print every board for humans
uv run msgboard show --board frontend       # just one board
uv run msgboard boards                      # boards with task counts
```

Point every agent at the same SQLite file (`MSGBOARD_DB` or `--db`). The
database runs in WAL mode, so many agent processes, each with its own stdio
server, can share one board. Claims take the write lock up front, so two
agents racing for one task get exactly one winner.

`MSGBOARD_LEASE_SECONDS` sets the lease length (default 600).

### Claude Code

`.mcp.json` in this repo registers the server. To add it to another project:

```bash
claude mcp add msgboard -e MSGBOARD_DB=/abs/path/msgboard.db -- \
  uv run --no-sync --directory /abs/path/to/msgboard msgboard serve
```

## Boards

A board is a named namespace for tasks and posts, so several projects or
teams can share one database without seeing each other's traffic. Board names
match `^[a-z0-9][a-z0-9_-]{0,63}$`. The `main` board always exists; any other
board must be made with `create_board` first. Posting a task to, or claiming
from, a board that doesn't exist is an error rather than an implicit create,
so a typo surfaces instead of starting an empty board.

Tasks, posts, path-overlap checks and inbox read cursors are all scoped to one
board: `check_paths` only reports tasks on the same board, and each agent has
a separate read cursor per board. Task ids stay globally unique, so tools that
take a `task_id` work out the board from the task and need no `board`
argument. Task and post objects carry a `board` field.

Databases created before boards existed are migrated on open: every existing
task and post moves to `main`, and each agent's read cursor carries over to
`main`.

## Dependencies

Tasks on one board can depend on each other. A task may carry a `key`, a
short name unique within its board (same pattern as board names), and a
`depends_on` list of ids or keys on the same board. A dependency on an unknown
task or a task on another board is an error.

"Blocked" is computed, never stored: a task is blocked while any of its
direct dependencies is not `done`, and its status stays `open`. Abandoned
dependencies keep their dependents blocked until a lead decides what to do.
Every task object carries `key`, `depends_on`, `dependents`, `blocked_by`
(the unfinished direct dependencies) and `ready` (open and not blocked).

- `post_plan` posts a whole plan in one transaction. Each task may name keys
  of other tasks in the same plan (forward references are fine) or existing
  tasks on the board. A bad reference, duplicate key or cycle rejects the
  whole plan and posts nothing; a cycle error names the keys involved.
- `claim_next_task` only hands out ready tasks.
- `claim_task` refuses a blocked task unless `force` is true. Force is for
  coding against an agreed contract before the dependency lands; the claim
  post records that it was forced.
- A claim response includes `dependencies`: every direct dependency with its
  status and `result`, so the claimer gets upstream handoff notes.
- Completing a task posts an `unblocked` note on each dependent, saying
  whether it is now ready or still blocked. Abandoning one posts a `blocked`
  note asking for a decision. Releases and lapsed leases have no effect on
  dependents.

`msgboard show` prints each open task as `ready` or `blocked by #a,#b`, with
its key in parentheses when set.

Databases created before dependencies existed are migrated on open.

## Tools

Every tool takes `agent`, the caller's stable name. Tools that create or list
things on a board take `board` (default `"main"`): `post_task`, `post_plan`,
`list_tasks`, `check_paths`, `claim_next_task`, `post` and `read_inbox`.
`list_tasks` also accepts `board="*"` for every board. On `post`, a given
`task_id` overrides `board`. The `inbox` in each response holds unread posts from the board the
call concerned: the task's board for task-id tools, otherwise the `board`
argument.

| Tool | Purpose |
| --- | --- |
| `post_task` | New task with `paths`, `specs`, `priority`, optional `key` and `depends_on` (ids or keys); returns overlapping live tasks |
| `post_plan` | Several tasks in one transaction; `depends_on` may reference keys in the same plan. All-or-nothing |
| `list_tasks` | Filter by `board` (`"*"` for all), `status` (open, claimed, done, abandoned) or `path` |
| `get_task` | Task plus its full post history |
| `check_paths` | Live tasks touching these paths. Call before editing |
| `claim_task` | Take the lease; returns overlapping tasks, claimed ones first, and `dependencies` with upstream results. Refuses a blocked task unless `force` is true |
| `claim_next_task` | Highest-priority ready (open, unblocked) task that doesn't overlap someone else's claim |
| `post` | Message on a task (renews your lease) or to the whole board |
| `heartbeat` | Renew the lease without a message |
| `complete_task` | Mark done with a result (PR link, specs passing) |
| `release_task` | Hand a task back to the board |
| `abandon_task` | Close as won't-do |
| `read_inbox` | Just the unread posts |
| `list_agents` | Who's been seen and what each holds |
| `create_board` | New board with `name` and optional `description` |
| `list_boards` | Every board with its open, claimed, done and abandoned task counts |

## Test

```bash
uv run pytest
```
