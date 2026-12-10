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
        return self.status == "open" and not self.blocked

    @property
    def sort_key(self) -> tuple[int, int, int]:
        return (STATUS_ORDER.get(self.status, 9), 1 if self.blocked else 0, self.id)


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
) -> Snapshot:
    now = time.time() if now is None else now
    tables = _tables(conn)
    task_cols = _columns(conn, "tasks")
    post_cols = _columns(conn, "posts")
    has_board = "board" in task_cols

    descriptions: dict[str, str] = {}
    pauses: dict[str, tuple[str, str]] = {}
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
            )
        )

    names = sorted(set(descriptions) | {t.board for t in tasks}) or ["main"]
    if board is not None:
        names = [n for n in names if n == board]
    else:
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
    if t.status == "claimed":
        return Text("● claimed", style="bold yellow")
    if t.status == "review":
        return Text("◎ review", style="bold magenta")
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
            body = Text.assemble((f"[{kind}] ", "bold"), body)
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
    parser.add_argument("--once", action="store_true", help="print one frame, exit")
    args = parser.parse_args()

    try:
        conn = connect_readonly(args.db)
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from exc

    def frame() -> RenderableType:
        try:
            snap = snapshot(conn, args.board, args.posts, args.hide_done)
        except sqlite3.OperationalError as exc:
            return Text(f"waiting for database: {exc}", style="yellow")
        return render(snap, args.db)

    console = Console()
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
