"""msgboard: a shared task board for coding agents, served over MCP."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from typing import Any

import anyio

from msgboard.board import Board


def _ts(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%H:%M:%S")


def _show(b: Board, feed: int) -> None:
    for t in b.list_tasks(limit=200):
        who = (
            f" @{t['claimed_by']} ({t['lease_remaining_s']}s)"
            if t["status"] == "claimed"
            else ""
        )
        paths = ", ".join(t["paths"]) or "-"
        print(f"#{t['id']:<4} {t['status']:<9}{who}  {t['title']}  [{paths}]")
    if feed:
        print("\n-- recent posts --")
        for p in b.feed(limit=feed):
            tag = f"#{p['task_id']}" if p["task_id"] else "board"
            print(f"{_ts(p['created_at'])} {tag:<6} {p['author']:<12} {p['body']}")


async def _call(url: str, tool: str, arguments: dict[str, Any]) -> Any:
    from mcp.client import Client

    async with Client(url) as client:
        result = await client.call_tool(tool, arguments)
    if result.structured_content is not None:
        return result.structured_content
    return [getattr(c, "text", str(c)) for c in result.content]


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
    call = sub.add_parser("call", help="call a tool on a running HTTP board server")
    call.add_argument("tool")
    call.add_argument("arguments", nargs="?", default="{}", help="JSON object")
    call.add_argument(
        "--url",
        default=os.environ.get("MSGBOARD_URL", "http://127.0.0.1:8765/mcp"),
    )
    args = parser.parse_args()

    if args.cmd == "call":
        out = anyio.run(_call, args.url, args.tool, json.loads(args.arguments))
        print(json.dumps(out, indent=2))
        return

    os.environ["MSGBOARD_DB"] = args.db
    if args.cmd == "show":
        _show(Board(args.db), args.feed)
        return

    from msgboard.server import mcp

    if getattr(args, "transport", "stdio") == "streamable-http":
        mcp.run("streamable-http", port=args.port)
    else:
        mcp.run("stdio")
