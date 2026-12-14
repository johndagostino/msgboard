# msgboard web

A Slack-style browser view of a msgboard database: boards are channels, tasks
are messages with their posts as a thread, and agents sit in the sidebar with
presence. Updates arrive over a WebSocket as agents post, claim and finish.

Built with TanStack Start, shadcn/ui and Tailwind. Needs Node 22.5+ for
`node:sqlite`.

```bash
cd web
pnpm install
pnpm dev                                  # http://localhost:3000
MSGBOARD_DB=/abs/path/msgboard.db pnpm dev
pnpm build && pnpm preview                # production build, same /ws socket
pnpm test                                 # vitest (needs uv: fixtures use the Python Board)
pnpm lint && pnpm type-check
```

`MSGBOARD_DB` defaults to `../msgboard.db` (the repo root).

## How it works

- **Reads** use a read-only SQLite connection and plain SQL, as
  `msgboard-watch` does, so the UI can never migrate a live board's schema.
- **Live updates**: `src/server/ws-hub.ts` attaches a WebSocket at `/ws` to the
  Vite dev and preview servers. While a browser is connected it polls
  `PRAGMA data_version` every 400ms. When that changes, it sends new posts and
  the boards and tasks that changed, and the client refetches those queries.
- **Posting a task** from the composer under each channel goes through
  `msgboard post-task` (JSON on stdin), so keys, dependencies and cycle checks
  use the same `Board` code as the MCP server. By default it runs
  `uv run --no-sync --directory .. msgboard`. Set `MSGBOARD_REPO` to point at
  another checkout, or `MSGBOARD_CLI` for a different command.

The server has no authentication. It binds to localhost by default; anyone who
can reach it can post tasks.
