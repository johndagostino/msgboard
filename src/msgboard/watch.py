"""Live terminal dashboard for a msgboard database.

Opens the database read-only and reads it with plain SQL rather than the
Board class, so watching a live board can never migrate its schema under a
running server. Columns and tables added by newer versions (boards, keys,
dependencies, review, ready signals) are used when present and skipped when not.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich import box
from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.markup import escape
from rich.padding import Padding
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

STATUS_ORDER: dict[str, int] = {
    "claimed": 0,
    "review": 1,
    "open": 2,
    "done": 3,
    "abandoned": 4,
}
KIND_STYLES: dict[str, str] = {
    "changes_requested": "bold red",
    "approved": "bold green",
    "review_requested": "bold magenta",
    "review_claim": "magenta",
    "done": "green",
    "abandon": "red",
    "blocked": "red",
    "unblocked": "green",
    "signal": "cyan",
    "claim": "yellow",
    "release": "yellow",
    "paused": "bold yellow",
    "resumed": "green",
    "reopened": "blue",
    "task": "blue",
    "follow_up": "blue",
    "finding": "cyan",
    "decision": "blue",
    "question": "bold black on yellow",
    "blocker": "bold white on red",
    "input_requested": "bold black on yellow",
    "answer": "bold green",
}
AUTHOR_COLORS: list[str] = [
    "cyan",
    "magenta",
    "green",
    "yellow",
    "blue",
    "bright_red",
    "bright_cyan",
    "bright_magenta",
]


@dataclass
class TaskView:
    id: int
    board: str
    title: str
    status: str
    key: str | None
    claimed_by: str | None
    lease_remaining_s: int | None
    blocked_by: list[int] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    reviewer: str | None = None
    # Unmet signal dependencies as (upstream id, signal name).
    blocked_by_signals: list[tuple[int, str]] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    spawned_from: int | None = None
    # (paused_by, reason) while the task is parked.
    pause: tuple[str, str] | None = None
    # (requested_by, question) while the task waits for a person's input.
    input_request: tuple[str, str] | None = None

    @property
    def blocked(self) -> bool:
        return self.status == "open" and bool(
            self.blocked_by or self.blocked_by_signals
        )

    @property
    def waits_on(self) -> list[str]:
        """Labels of what a task waits on: ``#3`` or ``#5:api-ready``."""
        labels = [(i, f"#{i}") for i in self.blocked_by]
        labels += [(i, f"#{i}:{sig}") for i, sig in self.blocked_by_signals]
        return [label for _, label in sorted(labels)]

    @property
    def ready(self) -> bool:
        return (
            self.status == "open"
            and not self.blocked
            and self.pause is None
            and self.input_request is None
        )

    @property
    def sort_key(self) -> tuple[int, int, int]:
        held = 2 if self.pause is not None else 1 if self.blocked else 0
        return (STATUS_ORDER.get(self.status, 9), held, self.id)


@dataclass
class BoardView:
    name: str
    description: str
    tasks: list[TaskView]
    paused_by: str | None = None
    pause_reason: str = ""

    @property
    def paused(self) -> bool:
        return self.paused_by is not None

    @property
    def in_flight(self) -> int:
        return sum(1 for t in self.tasks if t.status in ("claimed", "review"))


@dataclass
class Snapshot:
    taken_at: float
    boards: list[BoardView]
    posts: list[dict[str, Any]]
    agents: list[dict[str, Any]]


def connect_readonly(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"no board database at {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {r["name"] for r in rows}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def snapshot(
    conn: sqlite3.Connection,
    board: str | None = None,
    post_limit: int = 15,
    hide_done: bool = False,
    now: float | None = None,
    show_archived: bool = False,
) -> Snapshot:
    """Boards, recent posts and agents. Archived boards and their posts are
    left out unless ``show_archived`` or ``board`` names one."""
    now = time.time() if now is None else now
    tables = _tables(conn)
    task_cols = _columns(conn, "tasks")
    post_cols = _columns(conn, "posts")
    has_board = "board" in task_cols

    descriptions: dict[str, str] = {}
    pauses: dict[str, tuple[str, str]] = {}
    archived: set[str] = set() if show_archived else archived_boards(conn)
    if "boards" in tables:
        has_pause = "paused_at" in _columns(conn, "boards")
        for r in conn.execute("SELECT * FROM boards ORDER BY name"):
            descriptions[r["name"]] = r["description"]
            if has_pause and r["paused_at"] is not None:
                pauses[r["name"]] = (r["paused_by"] or "?", r["pause_reason"] or "")

    blocked: dict[int, list[int]] = {}
    if "task_deps" in tables:
        for r in conn.execute(
            "SELECT d.task_id, d.depends_on_id FROM task_deps d "
            "JOIN tasks t ON t.id = d.depends_on_id WHERE t.status != 'done' "
            "ORDER BY d.depends_on_id"
        ):
            blocked.setdefault(r["task_id"], []).append(r["depends_on_id"])

    raised: dict[int, list[str]] = {}
    if "task_signals" in tables:
        for r in conn.execute(
            "SELECT task_id, name FROM task_signals ORDER BY raised_at, name"
        ):
            raised.setdefault(r["task_id"], []).append(r["name"])

    blocked_signals: dict[int, list[tuple[int, str]]] = {}
    if "signal_deps" in tables:
        for r in conn.execute(
            "SELECT d.task_id, d.depends_on_id, d.signal FROM signal_deps d "
            "JOIN tasks t ON t.id = d.depends_on_id WHERE t.status != 'done' "
            "ORDER BY d.depends_on_id, d.signal"
        ):
            if r["signal"] in raised.get(r["depends_on_id"], []):
                continue
            blocked_signals.setdefault(r["task_id"], []).append(
                (r["depends_on_id"], r["signal"])
            )

    tasks: list[TaskView] = []
    for r in conn.execute("SELECT * FROM tasks"):
        lease = r["lease_expires"]
        remaining = (
            max(0, int(lease - now))
            if lease is not None and r["status"] in ("claimed", "review")
            else None
        )
        tasks.append(
            TaskView(
                id=r["id"],
                board=r["board"] if has_board else "main",
                title=r["title"],
                status=r["status"],
                key=r["key"] if "key" in task_cols else None,
                claimed_by=r["claimed_by"],
                lease_remaining_s=remaining,
                blocked_by=blocked.get(r["id"], []),
                paths=_json_list(r["paths"]),
                reviewer=r["reviewer"] if "reviewer" in task_cols else None,
                blocked_by_signals=blocked_signals.get(r["id"], []),
                signals=raised.get(r["id"], []),
                spawned_from=(
                    r["spawned_from"] if "spawned_from" in task_cols else None
                ),
                pause=(
                    (r["paused_by"] or "?", r["pause_reason"] or "")
                    if "paused_at" in task_cols and r["paused_at"] is not None
                    else None
                ),
                input_request=(
                    (r["input_requested_by"] or "?", r["input_question"] or "")
                    if "input_requested_at" in task_cols
                    and r["input_requested_at"] is not None
                    else None
                ),
            )
        )

    names = sorted(set(descriptions) | {t.board for t in tasks}) or ["main"]
    if board is not None:
        names = [n for n in names if n == board]
    else:
        names = [n for n in names if n not in archived] or ["main"]
        busy = {t.board for t in tasks}
        names = [n for n in names if n in busy] or names
    boards = [
        BoardView(
            name=n,
            description=descriptions.get(n, ""),
            paused_by=pauses[n][0] if n in pauses else None,
            pause_reason=pauses[n][1] if n in pauses else "",
            tasks=sorted(
                (
                    t
                    for t in tasks
                    if t.board == n and not (hide_done and t.status == "done")
                ),
                key=lambda t: t.sort_key,
            ),
        )
        for n in names
    ]

    where = ""
    params: tuple[Any, ...] = ()
    if board is not None and "board" in post_cols:
        where, params = "WHERE board = ? ", (board,)
    elif archived and "board" in post_cols:
        where = f"WHERE board NOT IN ({','.join('?' * len(archived))}) "
        params = tuple(sorted(archived))
    posts = [
        dict(r)
        for r in conn.execute(
            f"SELECT * FROM posts {where}ORDER BY id DESC LIMIT ?",
            (*params, post_limit),
        )
    ]

    holding: dict[str, list[int]] = {}
    reviewing: dict[str, list[int]] = {}
    for t in tasks:
        if t.status == "claimed" and t.claimed_by:
            holding.setdefault(t.claimed_by, []).append(t.id)
        if t.status == "review" and t.reviewer:
            reviewing.setdefault(t.reviewer, []).append(t.id)
    agents = [
        {
            "name": r["name"],
            "last_seen_s_ago": max(0, int(now - r["last_seen_at"])),
            "holding": holding.get(r["name"], []),
            "reviewing": reviewing.get(r["name"], []),
        }
        for r in conn.execute("SELECT * FROM agents ORDER BY last_seen_at DESC")
    ]
    return Snapshot(taken_at=now, boards=boards, posts=posts, agents=agents)


def archived_boards(conn: sqlite3.Connection) -> set[str]:
    if "archived_at" not in _columns(conn, "boards"):
        return set()
    rows = conn.execute("SELECT name FROM boards WHERE archived_at IS NOT NULL")
    return {r["name"] for r in rows}


def _json_list(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def author_style(name: str) -> str:
    if name == "board":
        return "dim italic"
    return AUTHOR_COLORS[zlib.crc32(name.encode()) % len(AUTHOR_COLORS)]


def _status_cell(t: TaskView) -> Text:
    if t.input_request is not None:
        return Text("? input", style="bold black on yellow")
    if t.status == "claimed":
        return Text("● claimed", style="bold yellow")
    if t.status == "review":
        return Text("◎ review", style="bold magenta")
    if t.pause is not None and t.status == "open":
        return Text("⏸ paused", style="bold yellow")
    if t.blocked:
        return Text("◌ blocked", style="red")
    if t.status == "open":
        return Text("○ ready", style="bold green")
    if t.status == "done":
        return Text("✓ done", style="dim green")
    return Text("✗ abandoned", style="dim red")


def _lease_cell(t: TaskView) -> Text:
    if t.lease_remaining_s is None:
        return Text("")
    s = t.lease_remaining_s
    style = "red" if s < 60 else "yellow" if s < 180 else "green"
    return Text(f"{s // 60}:{s % 60:02d}", style=style)


def _who_cell(t: TaskView) -> Text:
    if t.input_request is not None:
        by, question = t.input_request
        return Text.assemble((by, author_style(by)), (f": {question}", "yellow"))
    if t.pause is not None and t.status == "open":
        by, reason = t.pause
        return Text(f"{by}: {reason}" if reason else f"by {by}", "yellow")
    if t.blocked:
        return Text("waits on " + ", ".join(t.waits_on), "red")
    if t.status == "review":
        if t.reviewer:
            return Text.assemble(
                (t.reviewer, author_style(t.reviewer)), (" reviewing", "magenta")
            )
        return Text("needs a reviewer", style="magenta")
    if t.claimed_by:
        return Text(t.claimed_by, style=author_style(t.claimed_by))
    return Text("")


def render_board(view: BoardView) -> Panel:
    table = Table(box=box.SIMPLE_HEAD, expand=True, pad_edge=False)
    table.add_column("#", justify="right", style="bold", width=4)
    table.add_column("status", width=11)
    table.add_column("agent / waiting on", width=22, overflow="ellipsis")
    table.add_column("lease", justify="right", width=6)
    table.add_column("task", ratio=1, overflow="ellipsis", no_wrap=True)
    for t in view.tasks:
        title = Text()
        if t.key:
            title.append(f"{t.key} ", style="bold cyan")
        title.append(t.title, style="dim" if t.status in ("done", "abandoned") else "")
        for sig in t.signals:
            title.append(f" ⚑ {sig}", style="dim")
        if t.spawned_from:
            title.append(f" ↳#{t.spawned_from}", style="dim")
        table.add_row(str(t.id), _status_cell(t), _who_cell(t), _lease_cell(t), title)
    if not view.tasks:
        table.add_row("", Text("(no tasks)", style="dim"), "", "", "")
    counts: dict[str, int] = {}
    for t in view.tasks:
        label = "blocked" if t.blocked else t.status
        counts[label] = counts.get(label, 0) + 1
    summary = "  ".join(f"{k} {v}" for k, v in sorted(counts.items()))
    desc = f" [dim]{view.description}[/]" if view.description else ""
    title = f"[bold]{view.name}[/]{desc}"
    border = "blue"
    if view.paused:
        why = f": {escape(view.pause_reason)}" if view.pause_reason else ""
        drain = f"draining, {view.in_flight} in flight" if view.in_flight else "drained"
        title += (
            f"  [bold red]⏸ PAUSED[/] [red]by {escape(view.paused_by or '?')}"
            f"{why} ({drain})[/]"
        )
        border = "red"
    return Panel(
        table,
        title=title,
        subtitle=f"[dim]{summary}[/]" if summary else None,
        border_style=border,
    )


def render_posts(posts: list[dict[str, Any]]) -> Panel:
    table = Table.grid(padding=(0, 1), expand=True)
    table.add_column(style="dim", no_wrap=True)
    table.add_column(no_wrap=True)
    table.add_column(no_wrap=True)
    table.add_column(ratio=1, overflow="ellipsis", no_wrap=True)
    for p in reversed(posts):
        ts = dt.datetime.fromtimestamp(p["created_at"]).strftime("%H:%M:%S")
        where = f"#{p['task_id']}" if p["task_id"] else p.get("board", "board")
        kind = p.get("kind", "note")
        body = Text(p["body"].replace("\n", " "))
        if kind != "note":
            tag = (f"[{kind}]", KIND_STYLES.get(kind, "bold"))
            body = Text.assemble(tag, " ", body)
        table.add_row(
            ts, Text(where, "bold"), Text(p["author"], author_style(p["author"])), body
        )
    return Panel(table, title="recent posts", border_style="magenta")


def render_agents(agents: list[dict[str, Any]]) -> Panel:
    table = Table.grid(padding=(0, 1))
    table.add_column(no_wrap=True)
    table.add_column(no_wrap=True)
    table.add_column(no_wrap=True, style="dim")
    for a in agents:
        held = [f"#{i}" for i in a["holding"]]
        held += [f"review #{i}" for i in a.get("reviewing", [])]
        holding = ", ".join(held) or "-"
        seen = a["last_seen_s_ago"]
        name_style = author_style(a["name"]) if seen < 300 else "dim"
        table.add_row(Text(a["name"], name_style), holding, f"{seen}s ago")
    return Panel(table, title="agents", border_style="green")


@dataclass
class TaskThread:
    task: dict[str, Any]
    view: TaskView
    posts: list[dict[str, Any]]


def task_thread(
    conn: sqlite3.Connection, task_id: int, now: float | None = None
) -> TaskThread | None:
    """One task with every post made on it, oldest first."""
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return None
    task = dict(row)
    snap = snapshot(conn, board=task.get("board"), post_limit=0, now=now)
    view = next(t for b in snap.boards for t in b.tasks if t.id == task_id)
    posts = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM posts WHERE task_id = ? ORDER BY id", (task_id,)
        )
    ]
    return TaskThread(task=task, view=view, posts=posts)


def posts_after(
    conn: sqlite3.Connection,
    after_id: int,
    board: str | None = None,
    task_id: int | None = None,
    limit: int | None = None,
    show_archived: bool = False,
) -> list[dict[str, Any]]:
    """Posts newer than ``after_id``, oldest first, with their task's title.

    With ``limit``, only the newest ``limit`` of them. Posts on archived
    boards are left out unless ``show_archived``, ``board`` or ``task_id``
    asks for them.
    """
    clauses = ["p.id > ?"]
    params: list[Any] = [after_id]
    has_board = "board" in _columns(conn, "posts")
    if board is not None and has_board:
        clauses.append("p.board = ?")
        params.append(board)
    elif has_board and task_id is None and not show_archived:
        hidden = sorted(archived_boards(conn))
        if hidden:
            clauses.append(f"p.board NOT IN ({','.join('?' * len(hidden))})")
            params.extend(hidden)
    if task_id is not None:
        clauses.append("p.task_id = ?")
        params.append(task_id)
    sql = (
        "SELECT p.*, t.title AS task_title FROM posts p "
        "LEFT JOIN tasks t ON t.id = p.task_id "
        f"WHERE {' AND '.join(clauses)} ORDER BY p.id DESC"
    )
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return list(reversed([dict(r) for r in conn.execute(sql, params)]))


def render_post(post: dict[str, Any], show_task: bool = True) -> RenderableType:
    """One post in full: a header line, then the whole body, wrapped."""
    stamp = dt.datetime.fromtimestamp(post["created_at"]).strftime("%H:%M:%S")
    kind = post.get("kind", "note")
    header = Text.assemble((stamp, "dim"), " ")
    if show_task:
        if post["task_id"]:
            header.append(f"#{post['task_id']}", "bold")
            if post.get("task_title"):
                header.append(f" {post['task_title']}", "dim")
        else:
            header.append(post.get("board", "board"), "bold")
        header.append("  ")
    header.append(post["author"], author_style(post["author"]))
    if kind != "note":
        header.append(f"  [{kind}]", KIND_STYLES.get(kind, "bold"))
    return Group(header, Padding(Text(post["body"]), (0, 0, 0, 2)))


def _task_details(thread: TaskThread) -> Panel:
    t, view = thread.task, thread.view
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim", no_wrap=True)
    grid.add_column(ratio=1)
    status = _status_cell(view)
    who = _who_cell(view)
    if who.plain:
        status.append("  ").append_text(who)
    lease = _lease_cell(view)
    if lease.plain:
        status.append("  lease ", style="dim").append_text(lease)
    grid.add_row("status", status)
    grid.add_row("board", Text(view.board))
    grid.add_row("posted by", Text(t["created_by"], author_style(t["created_by"])))
    if t.get("reviewed_by"):
        grid.add_row("approved by", Text(t["reviewed_by"]))
    if view.paths:
        grid.add_row("paths", Text(", ".join(view.paths)))
    specs = _json_list(t.get("specs"))
    if specs:
        grid.add_row("specs", Text(", ".join(specs)))
    if view.signals:
        grid.add_row("signals", Text(", ".join(view.signals), "cyan"))
    if t.get("body"):
        grid.add_row("", "")
        grid.add_row("body", Text(t["body"]))
    if t.get("result"):
        grid.add_row("result", Text(t["result"]))
    if view.spawned_from:
        grid.add_row("follow-up of", Text(f"#{view.spawned_from}"))
    title = Text.assemble((f"#{view.id} ", "bold"))
    if view.key:
        title.append(f"{view.key} ", "bold cyan")
    title.append(view.title, "bold")
    return Panel(grid, title=title, title_align="left", border_style="blue")


def render_task(
    thread: TaskThread, console: Console | None = None, height: int | None = None
) -> RenderableType:
    """A task's details, then its whole thread.

    Given a console and a height, keeps only the newest posts that fit, so a
    full-screen view shows the latest of a long thread.
    """
    details = _task_details(thread)
    posts = [render_post(p, show_task=False) for p in thread.posts]
    hidden = 0
    if console is not None and height is not None and posts:
        opts = console.options.update(width=console.width - 4)
        used = len(console.render_lines(details, console.options)) + 3
        budget = max(0, height - used)
        kept: list[RenderableType] = []
        for r in reversed(posts):
            lines = len(console.render_lines(r, opts)) + 1
            if lines > budget and kept:
                break
            budget -= lines
            kept.append(r)
        hidden = len(posts) - len(kept)
        posts = list(reversed(kept))
    items: list[RenderableType] = []
    if hidden:
        items.append(
            Text(f"… {hidden} earlier posts (use --follow to scroll)", "dim italic")
        )
    for i, r in enumerate(posts):
        if i:
            items.append(Text(""))
        items.append(r)
    if not items:
        items.append(Text("(no posts yet)", style="dim"))
    thread_panel = Panel(
        Group(*items),
        title=f"thread ({len(thread.posts)} posts)",
        title_align="left",
        border_style="magenta",
    )
    return Group(details, thread_panel)


def follow(
    conn: sqlite3.Connection,
    console: Console,
    board: str | None = None,
    task_id: int | None = None,
    backlog: int = 15,
    interval: float = 1.0,
    max_polls: int | None = None,
    show_archived: bool = False,
) -> None:
    """Print posts in full as they arrive, like ``tail -f``.

    Starts with the newest ``backlog`` posts (a task's whole thread when
    following one task). ``max_polls`` bounds the loop for tests.
    """
    limit = None if task_id is not None else backlog
    last_id = 0
    polls = 0
    while True:
        try:
            posts = posts_after(conn, last_id, board, task_id, limit, show_archived)
        except sqlite3.OperationalError:
            posts = []
        for p in posts:
            console.print(render_post(p, show_task=task_id is None))
            console.print()
            last_id = p["id"]
        if last_id == 0 and limit is not None:
            row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM posts").fetchone()
            last_id = row[0]
        limit = None
        polls += 1
        if max_polls is not None and polls >= max_polls:
            return
        time.sleep(interval)


def render(snap: Snapshot, db_path: str) -> RenderableType:
    stamp = dt.datetime.fromtimestamp(snap.taken_at).strftime("%H:%M:%S")
    header = Text.assemble(
        ("msgboard ", "bold"),
        (db_path, "dim"),
        "  ",
        (stamp, "dim"),
        "  ",
        ("ctrl-c to quit", "dim italic"),
    )
    footer = Table.grid(expand=True, padding=(0, 1))
    footer.add_column(ratio=1)
    footer.add_column(ratio=3)
    footer.add_row(render_agents(snap.agents), render_posts(snap.posts))
    return Group(header, *(render_board(b) for b in snap.boards), footer)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="msgboard-watch", description="Live dashboard for a msgboard database."
    )
    parser.add_argument("--db", default=os.environ.get("MSGBOARD_DB", "msgboard.db"))
    parser.add_argument("--board", help="only this board")
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--posts", type=int, default=15, help="recent posts shown")
    parser.add_argument("--hide-done", action="store_true")
    parser.add_argument(
        "--archived", action="store_true", help="include archived boards"
    )
    parser.add_argument(
        "--task", type=int, help="show one task and its whole comment thread"
    )
    parser.add_argument(
        "--follow",
        action="store_true",
        help="print each post in full as it arrives (with --task: that task only)",
    )
    parser.add_argument("--once", action="store_true", help="print one frame, exit")
    args = parser.parse_args()

    try:
        conn = connect_readonly(args.db)
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from exc

    console = Console()
    if args.task is not None and task_thread(conn, args.task) is None:
        raise SystemExit(f"no task #{args.task}")
    if args.follow:
        try:
            follow(
                conn,
                console,
                args.board,
                args.task,
                args.posts,
                args.interval,
                show_archived=args.archived,
            )
        except KeyboardInterrupt:
            pass
        return

    def frame() -> RenderableType:
        try:
            if args.task is not None:
                thread = task_thread(conn, args.task)
                if thread is None:
                    return Text(f"task #{args.task} is gone", style="yellow")
                height = None if args.once else console.height - 1
                return Group(
                    Text.assemble(
                        ("msgboard ", "bold"),
                        (args.db, "dim"),
                        "  ",
                        ("ctrl-c to quit", "dim italic"),
                    ),
                    render_task(thread, console, height),
                )
            snap = snapshot(
                conn,
                args.board,
                args.posts,
                args.hide_done,
                show_archived=args.archived,
            )
        except sqlite3.OperationalError as exc:
            return Text(f"waiting for database: {exc}", style="yellow")
        return render(snap, args.db)

    if args.once:
        console.print(frame())
        return
    with Live(frame(), console=console, screen=True, auto_refresh=False) as live:
        try:
            while True:
                time.sleep(args.interval)
                live.update(frame(), refresh=True)
        except KeyboardInterrupt:
            pass
