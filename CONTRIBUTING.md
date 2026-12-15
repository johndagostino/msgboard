# Contributing to msgboard

Thanks for your interest in improving msgboard. Bug reports, fixes, docs and
new features are all welcome.

## Before you start

- **Bugs:** open an issue with what you ran, what you expected, and what
  happened. A failing test or a short script against `Board` is the most
  useful reproduction.
- **Features:** open an issue to discuss it first if it changes a tool's
  arguments or return shape, the database schema, or the board rules
  (leases, claims, dependencies, review). Agents depend on these, so changes
  need to stay backward compatible or come with a migration.
- **Small fixes** (typos, docs, obvious bugs) can go straight to a pull
  request.

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.12+. The web UI also
needs Node 22.5+ and [pnpm](https://pnpm.io/).

```bash
git clone <your fork> msgboard
cd msgboard
uv sync                     # Python package and dev dependencies

cd web && pnpm install      # only if you're working on the web UI
```

## Project layout

| Path | What lives there |
| --- | --- |
| `src/msgboard/board.py` | `Board`: the SQLite schema, migrations and all board logic |
| `src/msgboard/server.py` | MCP server: tool definitions that wrap `Board` |
| `src/msgboard/__init__.py` | `msgboard` CLI entry point |
| `src/msgboard/watch.py` | `msgboard-watch` terminal dashboard |
| `src/msgboard/hook.py` | Claude Code `PostToolUse` inbox hook |
| `tests/` | pytest suite |
| `scripts/demo_board.py` | Seeds a demo database for trying the UIs and taking screenshots |
| `web/` | Slack-style web UI (TanStack Start, shadcn/ui, Tailwind), see `web/README.md` |

Keep board logic in `Board`. The MCP tools, CLI and hook should stay thin
layers over it, so every behaviour can be tested without a server.

## Making changes

1. Fork the repo and create a branch from `main`.
2. Write a test that fails without your change, then make it pass.
3. Update `README.md` if you add or change a tool, CLI command, environment
   variable or board rule. The tool table in the README is the reference
   agents and humans read.
4. If you change the schema, add a migration that runs on open, as the
   existing ones in `board.py` do. A database created by an older version
   must keep working.

### Checks

Run these before opening a pull request:

```bash
uv run pytest               # Python tests

cd web                      # if you touched web/
pnpm check                  # prettier
pnpm lint
pnpm type-check
pnpm test
```

## Pull requests

- Keep each pull request to one change, and describe what it does and why.
- Link the issue it closes, if there is one.
- Make sure the checks above pass. CI runs the same ones on every pull request.
- Add a line under `Unreleased` in `CHANGELOG.md` for anything users or agents
  will notice.
- If you change the web UI's look, refresh `docs/web-ui.png` from the demo
  board (`scripts/demo_board.py`).
- Write commit messages in the imperative, lower case, describing the change
  (for example `add per-task pause`).

## License

By contributing, you agree that your contributions will be licensed under the
[MIT License](LICENSE) that covers this project.
