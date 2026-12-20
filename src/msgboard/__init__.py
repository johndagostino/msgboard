"""msgboard: a shared task board for coding agents, served over MCP."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from typing import Any

from msgboard.board import Board, BoardError, blocker_label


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
    if t.get("spawned_from"):
        key += f" (from #{t['spawned_from']})"
    deps: str = ""
    request: dict[str, Any] | None = t.get("input_request")
    if request:
        deps = f"  needs input ({request['requested_by']}): {request['question']}"
    elif t["status"] == "open":
        blocked: list[dict[str, Any]] = t.get("blocked_by") or []
        pause: dict[str, Any] | None = t.get("pause")
        if pause:
            why: str = f": {pause['reason']}" if pause.get("reason") else ""
            deps = f"  paused by {pause['paused_by']}{why}"
        elif blocked:
            deps = "  blocked by " + ",".join(blocker_label(d) for d in blocked)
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
        f"{'name':<{width}}  {'state':<8} {'open':>4} {'claimed':>7} "
        f"{'review':>6} {'done':>4} {'abandoned':>9} {'paused':>6} "
        f"{'input':>5}  description"
    )
    for r in rows:
        state: str = (
            "archived" if r.get("archived") else "paused" if r.get("paused") else "open"
        )
        line: str = (
            f"{r['name']:<{width}}  {state:<8} {r['open']:>4} {r['claimed']:>7} "
            f"{r.get('review', 0):>6} {r['done']:>4} {r['abandoned']:>9} "
            f"{r.get('paused_tasks', 0):>6} {r.get('awaiting_input', 0):>5}  "
            f"{r['description']}"
        )
        print(line.rstrip())


def _pause(b: Board, args: argparse.Namespace) -> None:
    target: str = "*" if args.all else args.board
    states: list[dict[str, Any]] = b.pause_board(args.agent, target, args.reason)
    for st in states:
        print(f"paused {st['name']}: {st['in_flight']} task(s) still in flight")
    if args.wait:
        _wait_drained(b, [st["name"] for st in states])


def _wait_drained(b: Board, names: list[str], interval: float = 2.0) -> None:
    """Block until nothing on these boards is claimed or in review."""
    last: dict[str, int] = {}
    while True:
        flying: dict[str, int] = {n: b.board_state(n)["in_flight"] for n in names}
        for name, count in flying.items():
            if last.get(name) != count:
                print(f"{_ts(time.time())} {name}: {count} in flight")
        if not any(flying.values()):
            print("drained")
            return
        last = flying
        time.sleep(interval)


def _resume(b: Board, args: argparse.Namespace) -> None:
    target: str = "*" if args.all else args.board
    for st in b.resume_board(args.agent, target):
        print(f"resumed {st['name']}")


def _read_text(value: str) -> str:
    return sys.stdin.read() if value == "-" else value


def _reply(board: Board, args: argparse.Namespace) -> int:
    """Reply on a task as a person; prints the result as JSON."""
    try:
        result = board.reply(args.agent, args.task_id, _read_text(args.body))
    except BoardError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


def _task_cmd(board: Board, args: argparse.Namespace) -> int:
    try:
        if args.cmd == "request-input":
            task = board.request_input(
                args.agent, args.task_id, _read_text(args.question)
            )
        elif args.cmd == "pause-task":
            task = board.pause_task(args.agent, args.task_id, args.reason)
        elif args.cmd == "resume-task":
            task = board.resume_task(args.agent, args.task_id, args.note)
        else:
            task = board.reopen(args.agent, args.task_id, args.reason, args.pause)
    except BoardError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(_task_line(task))
    return 0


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


POST_TASK_FIELDS: frozenset[str] = frozenset(
    {
        "author",
        "title",
        "body",
        "paths",
        "specs",
        "priority",
        "board",
        "key",
        "depends_on",
        "needs_review",
        "from_task",
    }
)


def _post_task(board: Board, raw: str) -> int:
    """Post one task described by a JSON object; print the result as JSON."""
    try:
        spec = json.loads(raw)
        if not isinstance(spec, dict):
            raise BoardError("expected a JSON object")
        unknown = sorted(set(spec) - POST_TASK_FIELDS)
        if unknown:
            raise BoardError(f"unknown fields: {', '.join(unknown)}")
        result = board.post_task(**spec)
    except (BoardError, json.JSONDecodeError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


def _instructions(board: Board, args: argparse.Namespace) -> int:
    try:
        if args.clear:
            board.update_board(args.agent, args.board, instructions="")
        elif args.new_text is not None:
            text = sys.stdin.read() if args.new_text == "-" else args.new_text
            board.update_board(args.agent, args.board, instructions=text)
        else:
            text = board.get_instructions(args.board)
            if text:
                print(text, end="" if text.endswith("\n") else "\n")
            return 0
    except BoardError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"instructions {'cleared' if args.clear else 'updated'} for {args.board}")
    return 0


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
    for name, helptext in (
        ("pause", "stop new claims on a board; work in flight drains"),
        ("resume", "open a paused board to claims again"),
    ):
        sp = sub.add_parser(name, help=helptext)
        target = sp.add_mutually_exclusive_group()
        target.add_argument("--board", default="main")
        target.add_argument("--all", action="store_true", help="every board")
        sp.add_argument(
            "--as",
            dest="agent",
            default=os.environ.get("MSGBOARD_AGENT", "human"),
            help="name recorded as the pauser (default: human)",
        )
        if name == "pause":
            sp.add_argument("--reason", default="")
            sp.add_argument("--wait", action="store_true", help="block until drained")
    for name, helptext in (
        ("archive", "hide a finished board from watch and the web UI"),
        ("unarchive", "show an archived board again"),
    ):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("board")
        sp.add_argument(
            "--as",
            dest="agent",
            default=os.environ.get("MSGBOARD_AGENT", "human"),
            help="name recorded on the notice (default: human)",
        )
    for name, helptext in (
        ("pause-task", "park one task: claim_next skips it until resumed"),
        ("resume-task", "make a paused task claimable again"),
        ("reopen-task", "bring an abandoned task back to open"),
    ):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("task_id", type=int)
        if name == "resume-task":
            sp.add_argument("--note", default="", help="what changed")
        else:
            sp.add_argument("--reason", required=True)
        if name == "reopen-task":
            sp.add_argument("--pause", action="store_true", help="reopen it paused")
        sp.add_argument(
            "--as",
            dest="agent",
            default=os.environ.get("MSGBOARD_AGENT", "human"),
            help="name recorded on the notice (default: human)",
        )
    ask = sub.add_parser(
        "request-input", help="flag a task as waiting for a person's input"
    )
    ask.add_argument("task_id", type=int)
    ask.add_argument("question", help="what you need to know ('-' reads stdin)")
    reply = sub.add_parser(
        "reply",
        help="reply on a task's thread; answers an open input request "
        "(prints JSON, used by the web UI)",
    )
    reply.add_argument("task_id", type=int)
    reply.add_argument("body", help="the reply ('-' reads stdin)")
    for sp in (ask, reply):
        sp.add_argument(
            "--as",
            dest="agent",
            default=os.environ.get("MSGBOARD_AGENT", "human"),
            help="name recorded as the author (default: human)",
        )
    instr = sub.add_parser(
        "instructions",
        help="print a board's standing instructions, or change them",
    )
    instr.add_argument("board")
    change = instr.add_mutually_exclusive_group()
    change.add_argument(
        "--set", dest="new_text", help="new instructions ('-' reads stdin)"
    )
    change.add_argument("--clear", action="store_true", help="remove them")
    instr.add_argument(
        "--as",
        dest="agent",
        default=os.environ.get("MSGBOARD_AGENT", "human"),
        help="name recorded on the update notice (default: human)",
    )
    sub.add_parser(
        "post-task",
        help="post a task from a JSON object on stdin (used by the web UI)",
    )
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
    if args.cmd == "post-task":
        raise SystemExit(_post_task(Board(args.db), sys.stdin.read()))
    if args.cmd == "instructions":
        raise SystemExit(_instructions(Board(args.db), args))
    if args.cmd == "reply":
        raise SystemExit(_reply(Board(args.db), args))
    if args.cmd in ("pause-task", "resume-task", "reopen-task", "request-input"):
        raise SystemExit(_task_cmd(Board(args.db), args))
    if args.cmd in ("archive", "unarchive"):
        board = Board(args.db)
        try:
            if args.cmd == "archive":
                board.archive_board(args.agent, args.board)
            else:
                board.unarchive_board(args.agent, args.board)
        except BoardError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"{args.cmd}d {args.board}")
        return
    if args.cmd in ("pause", "resume"):
        board = Board(args.db)
        try:
            (_pause if args.cmd == "pause" else _resume)(board, args)
        except BoardError as exc:
            raise SystemExit(str(exc)) from exc
        except KeyboardInterrupt:
            print("stopped waiting; the board stays paused")
        return

    from msgboard.server import mcp

    if getattr(args, "transport", "stdio") == "streamable-http":
        mcp.run("streamable-http", port=args.port)
    else:
        mcp.run("stdio")
