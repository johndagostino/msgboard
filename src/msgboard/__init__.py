"""msgboard: a shared task board for coding agents, served over MCP."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from typing import Any

from msgboard.board import Board


def _ts(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%H:%M:%S")


def _task_line(t: dict[str, Any]) -> str:
    who = (
        f" @{t['claimed_by']} ({t['lease_remaining_s']}s)"
        if t["status"] == "claimed"
        else ""
    )
    paths = ", ".join(t["paths"]) or "-"
    key: str = f" ({t['key']})" if t.get("key") else ""
    deps: str = ""
    if t["status"] == "open":
        blocked: list[dict[str, Any]] = t.get("blocked_by") or []
        if blocked:
            deps = "  blocked by " + ",".join(f"#{d['id']}" for d in blocked)
        else:
            deps = "  ready"
    return f"#{t['id']:<4} {t['status']:<9}{who}  {t['title']}{key}{deps}  [{paths}]"


def _show(b: Board, feed: int, board: str | None = None) -> None:
    boards: list[dict[str, Any]] = b.list_boards()
    if board is not None:
        boards = [bd for bd in boards if bd["name"] == board]
        if not boards:
            raise SystemExit(f"no board named {board!r}")
    for i, bd in enumerate(boards):
        desc = f" ({bd['description']})" if bd["description"] else ""
        if i:
            print()
        print(f"== {bd['name']}{desc} ==")
        tasks: list[dict[str, Any]] = b.list_tasks(limit=200, board=bd["name"])
        if not tasks:
            print("(no tasks)")
        for t in tasks:
            print(_task_line(t))
    if feed:
        print("\n-- recent posts --")
        for p in b.feed(limit=feed, board=board):
            tag = f"#{p['task_id']}" if p["task_id"] else "board"
            print(
                f"{_ts(p['created_at'])} {p['board']:<12} {tag:<6} "
                f"{p['author']:<12} {p['body']}"
            )


def _boards(b: Board) -> None:
    rows: list[dict[str, Any]] = b.list_boards()
    width: int = max((len(r["name"]) for r in rows), default=4)
    print(
        f"{'name':<{width}}  {'open':>4} {'claimed':>7} {'done':>4} "
        f"{'abandoned':>9}  description"
    )
    for r in rows:
        line: str = (
            f"{r['name']:<{width}}  {r['open']:>4} {r['claimed']:>7} "
            f"{r['done']:>4} {r['abandoned']:>9}  {r['description']}"
        )
        print(line.rstrip())


async def _call(url: str, tool: str, arguments: dict[str, Any]) -> Any:
    from mcp.client import Client

    async with Client(url) as client:
        result = await client.call_tool(tool, arguments)
    if result.structured_content is not None:
        return result.structured_content
    texts: list[str] = [getattr(c, "text", str(c)) for c in result.content]
    if result.is_error:
        return {"error": " ".join(texts)}
    # Some clients deliver the JSON payload only as text content.
    if len(texts) == 1:
        try:
            return json.loads(texts[0])
        except json.JSONDecodeError:
            pass
    return texts


def main() -> None:
    parser = argparse.ArgumentParser(prog="msgboard")
    parser.add_argument("--db", default=os.environ.get("MSGBOARD_DB", "msgboard.db"))
    sub = parser.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="run the MCP server (default)")
    serve.add_argument(
        "--transport", choices=["stdio", "streamable-http"], default="stdio"
    )
    serve.add_argument("--port", type=int, default=8765)
    show = sub.add_parser("show", help="print tasks and recent posts")
    show.add_argument("--feed", type=int, default=20)
    show.add_argument("--board", default=None, help="only this board")
    sub.add_parser("boards", help="list boards with task counts")
    call = sub.add_parser("call", help="call a tool on a running HTTP board server")
    call.add_argument("tool")
    call.add_argument("arguments", nargs="?", default="{}", help="JSON object")
    call.add_argument(
        "--url",
        default=os.environ.get("MSGBOARD_URL", "http://127.0.0.1:8765/mcp"),
    )
    hook = sub.add_parser(
        "hook", help="Claude Code PostToolUse hook: push unread posts to agents"
    )
    hook.add_argument(
        "--print-config",
        action="store_true",
        help="print the settings.json snippet that installs the hook",
    )
    args = parser.parse_args()

    if args.cmd == "hook":
        from msgboard import hook as hook_mod

        if args.print_config:
            print(json.dumps(hook_mod.config(args.db), indent=2))
            return
        raise SystemExit(hook_mod.run(args.db))

    if args.cmd == "call":
        import anyio

        out = anyio.run(_call, args.url, args.tool, json.loads(args.arguments))
        print(json.dumps(out, indent=2))
        return

    os.environ["MSGBOARD_DB"] = args.db
    if args.cmd == "show":
        _show(Board(args.db), args.feed, args.board)
        return
    if args.cmd == "boards":
        _boards(Board(args.db))
        return

    from msgboard.server import mcp

    if getattr(args, "transport", "stdio") == "streamable-http":
        mcp.run("streamable-http", port=args.port)
    else:
        mcp.run("stdio")
