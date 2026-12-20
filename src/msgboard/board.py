"""SQLite-backed message board that agents claim tasks from and post into.

Modelled on the "Usenet" board from Shopify's storefront-renderer rewrite:

- A task is a post naming the specs it will close and the paths it expects
  to change.
- A claim is a lease. It lapses unless the claiming agent keeps posting.
- Claims inform; they never lock files. Claiming a task reports the live
  tasks whose paths overlap, so agents can steer around each other.
- New posts are delivered to agents (each agent has a read cursor), rather
  than agents having to remember to go and fetch them.
"""

from __future__ import annotations

import fnmatch
import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_LEASE_SECONDS: int = 600
DEFAULT_BOARD: str = "main"
ALL_BOARDS: str = "*"
BOARD_NAME_RE: re.Pattern[str] = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TASK_KEY_RE: re.Pattern[str] = BOARD_NAME_RE
SIGNAL_NAME_RE: re.Pattern[str] = BOARD_NAME_RE
PLAN_FIELDS: frozenset[str] = frozenset(
    {"title", "body", "paths", "specs", "priority", "key", "depends_on", "needs_review"}
)
PLAN_FIELDS_LIST: str = ", ".join(sorted(PLAN_FIELDS))
CLAIM_ROLES: frozenset[str] = frozenset({"work", "review"})
# Kinds agents may give their own posts; other kinds are written by the board.
# An 'answer' on a task that is awaiting input also clears the request.
POST_KINDS: frozenset[str] = frozenset(
    {"note", "finding", "question", "blocker", "decision", "answer"}
)
# Post kinds that make up a task's input requests and their answers.
INPUT_KINDS: tuple[str, ...] = ("input_requested", "answer")
WAIT_TASK_STATES: frozenset[str] = frozenset(
    {"done", "ready", "claimable", "changed", "signal", "answered"}
)
WAIT_BOARD_STATES: frozenset[str] = frozenset({"any_ready", "changed", "drained"})
# Waits that exist to find claimable work end early when the board is paused.
WAIT_STOPS_ON_PAUSE: frozenset[str] = frozenset({"any_ready", "ready", "claimable"})
MAX_WAIT_SECONDS: float = 600.0
CLEAR_PAUSE: str = "paused_at = NULL, paused_by = NULL, pause_reason = NULL"
CLEAR_INPUT: str = (
    "input_requested_at = NULL, input_requested_by = NULL, input_question = NULL"
)
MIN_POLL_SECONDS: float = 0.01
WAIT_RENEW_EVERY_S: float = 30.0

# {name} lets the migration build a replacement table to swap in.
# A task in 'review' keeps its author in claimed_by; `reviewer` holds the
# review lease (NULL while it waits for one) and `reviewed_by` the approver.
TASKS_TABLE: str = """
CREATE TABLE IF NOT EXISTS {name} (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    specs         TEXT NOT NULL DEFAULT '[]',
    paths         TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'claimed', 'review', 'done', 'abandoned')),
    priority      INTEGER NOT NULL DEFAULT 0,
    board         TEXT NOT NULL DEFAULT 'main',
    key           TEXT,
    created_by    TEXT NOT NULL,
    claimed_by    TEXT,
    lease_expires REAL,
    result        TEXT,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    needs_review  INTEGER NOT NULL DEFAULT 0,
    reviewer      TEXT,
    reviewed_by   TEXT,
    spawned_from  INTEGER,
    paused_at     REAL,
    paused_by     TEXT,
    pause_reason  TEXT,
    input_requested_at REAL,
    input_requested_by TEXT,
    input_question     TEXT
);
"""
TASK_COLUMNS: tuple[str, ...] = (
    "id",
    "title",
    "body",
    "specs",
    "paths",
    "status",
    "priority",
    "board",
    "key",
    "created_by",
    "claimed_by",
    "lease_expires",
    "result",
    "created_at",
    "updated_at",
    "needs_review",
    "reviewer",
    "reviewed_by",
    "spawned_from",
    "paused_at",
    "paused_by",
    "pause_reason",
    "input_requested_at",
    "input_requested_by",
    "input_question",
)
TASKS_STATUS_INDEX: str = "CREATE INDEX IF NOT EXISTS tasks_status ON tasks (status)"

SCHEMA: str = (
    TASKS_TABLE.format(name="tasks")
    + TASKS_STATUS_INDEX
    + """;

CREATE TABLE IF NOT EXISTS posts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER REFERENCES tasks (id),
    author     TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'note',
    body       TEXT NOT NULL,
    board      TEXT NOT NULL DEFAULT 'main',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_task ON posts (task_id);

CREATE TABLE IF NOT EXISTS agents (
    name         TEXT PRIMARY KEY,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    last_seen_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS boards (
    name         TEXT PRIMARY KEY,
    description  TEXT NOT NULL DEFAULT '',
    created_by   TEXT NOT NULL,
    created_at   REAL NOT NULL,
    paused_at    REAL,
    paused_by    TEXT,
    pause_reason TEXT,
    instructions TEXT NOT NULL DEFAULT '',
    archived_at  REAL,
    archived_by  TEXT
);

-- Inbox read cursor per (agent, board). agents.last_read_id is legacy.
CREATE TABLE IF NOT EXISTS cursors (
    agent        TEXT NOT NULL,
    board        TEXT NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (agent, board)
);

-- Edges of the dependency graph; both ends are on the same board.
CREATE TABLE IF NOT EXISTS task_deps (
    task_id       INTEGER NOT NULL REFERENCES tasks (id),
    depends_on_id INTEGER NOT NULL REFERENCES tasks (id),
    PRIMARY KEY (task_id, depends_on_id)
);
CREATE INDEX IF NOT EXISTS task_deps_upstream ON task_deps (depends_on_id);

-- Milestones a task has announced before it is done.
CREATE TABLE IF NOT EXISTS task_signals (
    task_id   INTEGER NOT NULL REFERENCES tasks (id),
    name      TEXT NOT NULL,
    note      TEXT NOT NULL DEFAULT '',
    raised_by TEXT NOT NULL,
    raised_at REAL NOT NULL,
    PRIMARY KEY (task_id, name)
);

-- Edges satisfied when the upstream task raises `signal` (or is done).
CREATE TABLE IF NOT EXISTS signal_deps (
    task_id       INTEGER NOT NULL REFERENCES tasks (id),
    depends_on_id INTEGER NOT NULL REFERENCES tasks (id),
    signal        TEXT NOT NULL,
    PRIMARY KEY (task_id, depends_on_id, signal)
);
CREATE INDEX IF NOT EXISTS signal_deps_upstream ON signal_deps (depends_on_id);
"""
)

BOARD_INDEXES: str = """
CREATE INDEX IF NOT EXISTS tasks_board_status ON tasks (board, status);
CREATE INDEX IF NOT EXISTS posts_board ON posts (board, id);
CREATE UNIQUE INDEX IF NOT EXISTS tasks_board_key ON tasks (board, key) WHERE key IS NOT NULL;
"""


class BoardError(Exception):
    pass


@dataclass
class Task:
    id: int
    title: str
    body: str
    specs: list[str]
    paths: list[str]
    status: str
    priority: int
    board: str
    created_by: str
    claimed_by: str | None
    lease_expires: float | None
    result: str | None
    created_at: float
    updated_at: float
    lease_remaining_s: int | None = field(default=None)
    key: str | None = field(default=None)
    depends_on: list[int] = field(default_factory=list)
    dependents: list[int] = field(default_factory=list)
    blocked_by: list[dict[str, Any]] = field(default_factory=list)
    ready: bool = field(default=False)
    needs_review: bool = field(default=False)
    reviewer: str | None = field(default=None)
    reviewed_by: str | None = field(default=None)
    signals: list[dict[str, Any]] = field(default_factory=list)
    signal_deps: list[dict[str, Any]] = field(default_factory=list)
    spawned_from: int | None = field(default=None)
    follow_ups: list[int] = field(default_factory=list)
    paused: bool = field(default=False)
    pause: dict[str, Any] | None = field(default=None)
    awaiting_input: bool = field(default=False)
    input_request: dict[str, Any] | None = field(default=None)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Post:
    id: int
    task_id: int | None
    author: str
    kind: str
    body: str
    board: str
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _rowid(cur: sqlite3.Cursor) -> int:
    if cur.lastrowid is None:
        raise BoardError("insert returned no row id")
    return cur.lastrowid


def _norm(path: str) -> str:
    path = path.strip()
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("/")


def paths_overlap(a: str, b: str) -> bool:
    """True when two path specs could touch the same file.

    Handles exact matches, directory containment (``src`` vs ``src/x.rs``)
    and globs on either side (``src/**/*.rs``).
    """
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    if a == b:
        return True
    if b.startswith(a + "/") or a.startswith(b + "/"):
        return True
    if fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a):
        return True
    # Glob vs directory: compare the glob's literal prefix against the dir.
    for glob, other in ((a, b), (b, a)):
        if any(c in glob for c in "*?["):
            literal = glob.split("*")[0].split("?")[0].split("[")[0].rstrip("/")
            if literal and (
                other == literal
                or other.startswith(literal + "/")
                or literal.startswith(other + "/")
            ):
                return True
    return False


def validate_board_name(name: str) -> str:
    if not BOARD_NAME_RE.match(name):
        raise BoardError(
            f"invalid board name {name!r}: use lowercase letters, digits, '-' "
            "or '_', starting with a letter or digit (max 64 chars)"
        )
    return name


def validate_task_key(key: str) -> str:
    if not isinstance(key, str) or not TASK_KEY_RE.match(key):
        raise BoardError(
            f"invalid task key {key!r}: use lowercase letters, digits, '-' "
            "or '_', starting with a letter or digit (max 64 chars)"
        )
    return key


def validate_signal_name(name: str) -> str:
    if not isinstance(name, str) or not SIGNAL_NAME_RE.match(name):
        raise BoardError(
            f"invalid signal name {name!r}: use lowercase letters, digits, '-' "
            "or '_', starting with a letter or digit (max 64 chars)"
        )
    return name


def blocker_label(blocker: dict[str, Any]) -> str:
    """``#3`` for a task-done dependency, ``#3:api-ready`` for a signal one."""
    signal = blocker.get("signal")
    return f"#{blocker['id']}:{signal}" if signal else f"#{blocker['id']}"


def overlapping_paths(mine: list[str], theirs: list[str]) -> list[str]:
    return sorted({t for t in theirs for m in mine if paths_overlap(m, t)})


class Board:
    def __init__(
        self,
        db_path: str | Path,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        clock: Any = time.time,
    ) -> None:
        self.db_path = str(db_path)
        self.lease_seconds = lease_seconds
        self._clock = clock
        # MCP runs sync tools in worker threads that share this connection;
        # serialize transactions so one thread's BEGIN never lands inside
        # another's.
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.db_path, timeout=30, isolation_level=None, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        # WAL lets many agent processes share one board file.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        # Foreign keys go on after migrating: rebuilding the tasks table drops
        # the table posts and task_deps reference, and the pragma can't be
        # changed inside the migration's transaction.
        self._migrate()
        self._conn.execute("PRAGMA foreign_keys=ON")

    def close(self) -> None:
        self._conn.close()

    def _columns(self, table: str) -> set[str]:
        return {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}

    def _migrate(self) -> None:
        """Bring a pre-multiboard DB file up to date; idempotent."""
        with self._tx() as conn:
            if "board" not in self._columns("tasks"):
                conn.execute(
                    "ALTER TABLE tasks ADD COLUMN board TEXT NOT NULL DEFAULT 'main'"
                )
            if "board" not in self._columns("posts"):
                conn.execute(
                    "ALTER TABLE posts ADD COLUMN board TEXT NOT NULL DEFAULT 'main'"
                )
                # Carry the old single-board inbox cursors over to 'main'.
                conn.execute(
                    "INSERT OR IGNORE INTO cursors (agent, board, last_read_id) "
                    "SELECT name, 'main', last_read_id FROM agents"
                )
            if "key" not in self._columns("tasks"):
                conn.execute("ALTER TABLE tasks ADD COLUMN key TEXT")
            board_cols = self._columns("boards")
            for col, kind in (
                ("paused_at", "REAL"),
                ("paused_by", "TEXT"),
                ("pause_reason", "TEXT"),
                ("instructions", "TEXT NOT NULL DEFAULT ''"),
                ("archived_at", "REAL"),
                ("archived_by", "TEXT"),
            ):
                if col not in board_cols:
                    conn.execute(f"ALTER TABLE boards ADD COLUMN {col} {kind}")
            if not self._allows_review(conn):
                self._rebuild_tasks(conn)
            task_cols = self._columns("tasks")
            for col, kind in (
                ("spawned_from", "INTEGER"),
                ("paused_at", "REAL"),
                ("paused_by", "TEXT"),
                ("pause_reason", "TEXT"),
                ("input_requested_at", "REAL"),
                ("input_requested_by", "TEXT"),
                ("input_question", "TEXT"),
            ):
                if col not in task_cols:
                    conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} {kind}")
            for stmt in BOARD_INDEXES.strip().splitlines():
                conn.execute(stmt)
            conn.execute(
                "INSERT OR IGNORE INTO boards (name, description, created_by, "
                "created_at) VALUES (?, '', 'board', ?)",
                (DEFAULT_BOARD, self._now()),
            )

    @staticmethod
    def _allows_review(conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'"
        ).fetchone()
        return row is not None and "'review'" in row["sql"]

    def _rebuild_tasks(self, conn: sqlite3.Connection) -> None:
        """Swap in a tasks table whose status CHECK allows 'review'.

        SQLite can't alter a CHECK constraint, so build the new table, copy
        every row (ids kept, so posts and task_deps stay valid), drop the old
        one, rename, and recreate its indexes. Runs with foreign keys off.
        """
        conn.execute("DROP TABLE IF EXISTS tasks_rebuild")
        conn.execute(TASKS_TABLE.format(name="tasks_rebuild"))
        have = self._columns("tasks")
        cols = ", ".join(c for c in TASK_COLUMNS if c in have)
        conn.execute(f"INSERT INTO tasks_rebuild ({cols}) SELECT {cols} FROM tasks")
        conn.execute("DROP TABLE tasks")
        conn.execute("ALTER TABLE tasks_rebuild RENAME TO tasks")
        conn.execute(TASKS_STATUS_INDEX)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        # IMMEDIATE takes the write lock up front so claim races are serialized.
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _now(self) -> float:
        return float(self._clock())

    def _expire_leases(self, conn: sqlite3.Connection) -> None:
        now = self._now()
        expired = conn.execute(
            "SELECT id, claimed_by, board FROM tasks "
            "WHERE status = 'claimed' AND lease_expires < ?",
            (now,),
        ).fetchall()
        for row in expired:
            conn.execute(
                "UPDATE tasks SET status = 'open', claimed_by = NULL, "
                "lease_expires = NULL, updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            self._add_post(
                conn,
                row["id"],
                "board",
                "lapsed",
                f"lease held by {row['claimed_by']} lapsed",
                row["board"],
            )
        # A lapsed review lease puts the task back in the review queue.
        expired_reviews = conn.execute(
            "SELECT id, reviewer, board FROM tasks WHERE status = 'review' "
            "AND reviewer IS NOT NULL AND lease_expires < ?",
            (now,),
        ).fetchall()
        for row in expired_reviews:
            conn.execute(
                "UPDATE tasks SET reviewer = NULL, lease_expires = NULL, "
                "updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            self._add_post(
                conn,
                row["id"],
                "board",
                "lapsed",
                f"review lease held by {row['reviewer']} lapsed",
                row["board"],
            )

    def _touch_agent(self, conn: sqlite3.Connection, agent: str) -> None:
        conn.execute(
            "INSERT INTO agents (name, last_read_id, last_seen_at) VALUES (?, 0, ?) "
            "ON CONFLICT (name) DO UPDATE SET last_seen_at = excluded.last_seen_at",
            (agent, self._now()),
        )

    def _task(self, row: sqlite3.Row) -> Task:
        lease = row["lease_expires"]
        remaining = (
            max(0, int(lease - self._now()))
            if lease is not None and row["status"] in ("claimed", "review")
            else None
        )
        deps = self._conn.execute(
            "SELECT t.id, t.key, t.title, t.status FROM task_deps d "
            "JOIN tasks t ON t.id = d.depends_on_id WHERE d.task_id = ? "
            "ORDER BY t.id",
            (row["id"],),
        ).fetchall()
        dependents = [
            r[0]
            for r in self._conn.execute(
                "SELECT task_id FROM task_deps WHERE depends_on_id = ? "
                "UNION SELECT task_id FROM signal_deps WHERE depends_on_id = ? "
                "ORDER BY task_id",
                (row["id"], row["id"]),
            )
        ]
        signals = [
            dict(r)
            for r in self._conn.execute(
                "SELECT name, note, raised_by, raised_at FROM task_signals "
                "WHERE task_id = ? ORDER BY raised_at, name",
                (row["id"],),
            )
        ]
        sig_rows = self._signal_dep_rows(self._conn, row["id"])
        follow_ups = [
            r[0]
            for r in self._conn.execute(
                "SELECT id FROM tasks WHERE spawned_from = ? ORDER BY id",
                (row["id"],),
            )
        ]
        blocked_by = [
            {
                "id": d["id"],
                "key": d["key"],
                "title": d["title"],
                "status": d["status"],
                "signal": None,
            }
            for d in deps
            if d["status"] != "done"
        ] + [
            {
                "id": d["id"],
                "key": d["key"],
                "title": d["title"],
                "status": d["status"],
                "signal": d["signal"],
            }
            for d in sig_rows
            if not d["satisfied"]
        ]
        pause = (
            None
            if row["paused_at"] is None
            else {
                "paused_at": row["paused_at"],
                "paused_by": row["paused_by"],
                "reason": row["pause_reason"] or "",
            }
        )
        input_request = (
            None
            if row["input_requested_at"] is None
            else {
                "requested_by": row["input_requested_by"],
                "requested_at": row["input_requested_at"],
                "question": row["input_question"] or "",
            }
        )
        return Task(
            id=row["id"],
            title=row["title"],
            body=row["body"],
            specs=json.loads(row["specs"]),
            paths=json.loads(row["paths"]),
            status=row["status"],
            priority=row["priority"],
            board=row["board"],
            created_by=row["created_by"],
            claimed_by=row["claimed_by"],
            lease_expires=lease,
            result=row["result"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            lease_remaining_s=remaining,
            key=row["key"],
            depends_on=[d["id"] for d in deps],
            dependents=dependents,
            blocked_by=blocked_by,
            ready=row["status"] == "open"
            and not blocked_by
            and pause is None
            and input_request is None,
            needs_review=bool(row["needs_review"]),
            reviewer=row["reviewer"],
            reviewed_by=row["reviewed_by"],
            signals=signals,
            signal_deps=[
                {
                    "id": d["id"],
                    "key": d["key"],
                    "signal": d["signal"],
                    "satisfied": d["satisfied"],
                }
                for d in sig_rows
            ],
            spawned_from=row["spawned_from"],
            follow_ups=follow_ups,
            paused=pause is not None,
            pause=pause,
            awaiting_input=input_request is not None,
            input_request=input_request,
        )

    @staticmethod
    def _signal_dep_rows(
        conn: sqlite3.Connection, task_id: int
    ) -> list[dict[str, Any]]:
        """A task's signal dependencies with the upstream task, whether the
        signal is raised (and its note), and whether the dep is satisfied:
        signal raised or upstream done."""
        rows = conn.execute(
            "SELECT t.id, t.key, t.title, t.status, t.result, d.signal, "
            "s.note AS signal_note, s.name IS NOT NULL AS raised "
            "FROM signal_deps d JOIN tasks t ON t.id = d.depends_on_id "
            "LEFT JOIN task_signals s "
            "ON s.task_id = d.depends_on_id AND s.name = d.signal "
            "WHERE d.task_id = ? ORDER BY t.id, d.signal",
            (task_id,),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["raised"] = bool(item["raised"])
            item["satisfied"] = item["raised"] or item["status"] == "done"
            result.append(item)
        return result

    def _get(self, conn: sqlite3.Connection, task_id: int) -> Task:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise BoardError(f"task {task_id} does not exist")
        return self._task(row)

    def _board_exists(self, conn: sqlite3.Connection, name: str) -> bool:
        row = conn.execute("SELECT 1 FROM boards WHERE name = ?", (name,)).fetchone()
        return row is not None

    def _require_board(self, conn: sqlite3.Connection, name: str) -> None:
        if not self._board_exists(conn, name):
            raise BoardError(f"no board named {name!r}; create it with create_board")

    @staticmethod
    def _pause(conn: sqlite3.Connection, board: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT paused_at, paused_by, pause_reason FROM boards "
            "WHERE name = ? AND paused_at IS NOT NULL",
            (board,),
        ).fetchone()
        if row is None:
            return None
        return {
            "paused_at": row["paused_at"],
            "paused_by": row["paused_by"],
            "reason": row["pause_reason"] or "",
        }

    @staticmethod
    def _in_flight(conn: sqlite3.Connection, board: str) -> int:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE board = ? "
                "AND status IN ('claimed', 'review')",
                (board,),
            ).fetchone()[0]
        )

    @staticmethod
    def _paused_message(board: str, pause: dict[str, Any]) -> str:
        why = f": {pause['reason']}" if pause["reason"] else ""
        return f"board {board!r} is paused by {pause['paused_by']}{why}"

    def _refuse_if_paused(self, conn: sqlite3.Connection, board: str) -> None:
        pause = self._pause(conn, board)
        if pause is not None:
            raise BoardError(
                f"{self._paused_message(board, pause)}; no new claims until "
                "resume_board"
            )

    def _add_post(
        self,
        conn: sqlite3.Connection,
        task_id: int | None,
        author: str,
        kind: str,
        body: str,
        board: str,
    ) -> int:
        cur = conn.execute(
            "INSERT INTO posts (task_id, author, kind, body, board, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, author, kind, body, board, self._now()),
        )
        return _rowid(cur)

    @staticmethod
    def _holds(task: Task, agent: str) -> bool:
        """Whether ``agent`` holds the task's current lease (work or review)."""
        if task.status == "claimed":
            return task.claimed_by == agent
        return task.status == "review" and task.reviewer == agent

    def _renew(self, conn: sqlite3.Connection, task_id: int) -> float:
        expires = self._now() + self.lease_seconds
        conn.execute(
            "UPDATE tasks SET lease_expires = ?, updated_at = ? WHERE id = ?",
            (expires, self._now(), task_id),
        )
        return expires

    def _live_overlaps(
        self,
        conn: sqlite3.Connection,
        paths: list[str],
        exclude_id: int | None,
        board: str,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE board = ? "
            "AND status IN ('open', 'claimed', 'review')",
            (board,),
        ).fetchall()
        hits: list[dict[str, Any]] = []
        for row in rows:
            if row["id"] == exclude_id:
                continue
            task = self._task(row)
            shared = overlapping_paths(paths, task.paths)
            if shared:
                hits.append(
                    {
                        "id": task.id,
                        "title": task.title,
                        "status": task.status,
                        "claimed_by": task.claimed_by,
                        "shared_paths": shared,
                    }
                )
        # Claimed tasks first: those are the ones actively being edited.
        hits.sort(key=lambda h: (h["status"] != "claimed", -len(h["shared_paths"])))
        return hits

    def _resolve_ref(
        self, conn: sqlite3.Connection, ref: int | str, board: str
    ) -> sqlite3.Row:
        """A dependency reference: an id, a string of digits, or a key on
        ``board``."""
        if isinstance(ref, bool) or not isinstance(ref, (int, str)):
            raise BoardError(f"invalid dependency reference {ref!r}")
        if isinstance(ref, int) or ref.isdigit():
            row = conn.execute(
                "SELECT id, board FROM tasks WHERE id = ?", (int(ref),)
            ).fetchone()
            if row is None:
                raise BoardError(f"dependency #{ref} does not exist")
            if row["board"] != board:
                raise BoardError(
                    f"dependency #{ref} is on board {row['board']!r}, not "
                    f"{board!r}; dependencies must be on the same board"
                )
            return row
        row = conn.execute(
            "SELECT id, board FROM tasks WHERE board = ? AND key = ?", (board, ref)
        ).fetchone()
        if row is None:
            raise BoardError(f"no task with key {ref!r} on board {board!r}")
        return row

    def _insert_task(
        self,
        conn: sqlite3.Connection,
        author: str,
        board: str,
        title: str,
        body: str,
        paths: list[str],
        specs: list[str],
        priority: int,
        key: str | None,
        needs_review: bool = False,
        spawned_from: Task | None = None,
    ) -> int:
        if key is not None:
            validate_task_key(key)
            clash = conn.execute(
                "SELECT id FROM tasks WHERE board = ? AND key = ?", (board, key)
            ).fetchone()
            if clash is not None:
                raise BoardError(
                    f"key {key!r} is already used by task #{clash['id']} on "
                    f"board {board!r}"
                )
        now = self._now()
        cur = conn.execute(
            "INSERT INTO tasks (title, body, specs, paths, priority, board, key, "
            "needs_review, spawned_from, created_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                title,
                body,
                json.dumps(specs),
                json.dumps(paths),
                priority,
                board,
                key,
                int(needs_review),
                None if spawned_from is None else spawned_from.id,
                author,
                now,
                now,
            ),
        )
        task_id = _rowid(cur)
        origin = "" if spawned_from is None else f" (follow-up of #{spawned_from.id})"
        self._add_post(
            conn, task_id, author, "task", f"posted task: {title}{origin}", board
        )
        if spawned_from is not None:
            where = "" if board == spawned_from.board else f" on board {board!r}"
            self._add_post(
                conn,
                spawned_from.id,
                author,
                "follow_up",
                f"spawned follow-up #{task_id}{where}: {title}",
                spawned_from.board,
            )
        return task_id

    def _add_deps(
        self,
        conn: sqlite3.Connection,
        task_id: int,
        refs: list[int | str],
        board: str,
    ) -> None:
        for ref in refs:
            base, signal = self._split_ref(ref)
            dep = self._resolve_ref(conn, base, board)
            if signal is None:
                conn.execute(
                    "INSERT OR IGNORE INTO task_deps (task_id, depends_on_id) "
                    "VALUES (?, ?)",
                    (task_id, dep["id"]),
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO signal_deps (task_id, depends_on_id, "
                    "signal) VALUES (?, ?, ?)",
                    (task_id, dep["id"], signal),
                )

    @staticmethod
    def _split_ref(ref: int | str) -> tuple[int | str, str | None]:
        """``'<key or id>:<signal>'`` -> (key or id, signal); any other
        reference means the whole task and has no signal."""
        if isinstance(ref, str) and ":" in ref:
            base, signal = ref.split(":", 1)
            if not base:
                raise BoardError(f"invalid dependency reference {ref!r}")
            return base, validate_signal_name(signal)
        return ref, None

    def _check_cycles(self, conn: sqlite3.Connection, new_ids: list[int]) -> None:
        """Reject cycles among newly posted tasks.

        Existing tasks never depend on new ones, so any cycle runs entirely
        through ``new_ids``.
        """
        new = set(new_ids)
        edges: dict[int, list[int]] = {i: [] for i in new_ids}
        for task_id in new_ids:
            for (dep,) in conn.execute(
                "SELECT depends_on_id FROM task_deps WHERE task_id = ? "
                "UNION SELECT depends_on_id FROM signal_deps WHERE task_id = ? "
                "ORDER BY depends_on_id",
                (task_id, task_id),
            ):
                if dep in new:
                    edges[task_id].append(dep)
        state: dict[int, int] = {}  # 1 = on the DFS stack, 2 = finished
        stack: list[int] = []

        def visit(node: int) -> list[int] | None:
            state[node] = 1
            stack.append(node)
            for nxt in edges[node]:
                if state.get(nxt) == 1:
                    return stack[stack.index(nxt) :] + [nxt]
                if nxt not in state:
                    found = visit(nxt)
                    if found:
                        return found
            stack.pop()
            state[node] = 2
            return None

        for start in new_ids:
            if start in state:
                continue
            cycle = visit(start)
            if cycle:
                names: list[str] = []
                for node in cycle:
                    key = conn.execute(
                        "SELECT key FROM tasks WHERE id = ?", (node,)
                    ).fetchone()["key"]
                    names.append(key or f"#{node}")
                raise BoardError(f"dependency cycle: {' -> '.join(names)}")

    def _dependencies(
        self, conn: sqlite3.Connection, task_id: int
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT t.id, t.key, t.title, t.status, t.result FROM task_deps d "
            "JOIN tasks t ON t.id = d.depends_on_id WHERE d.task_id = ? "
            "ORDER BY t.id",
            (task_id,),
        ).fetchall()
        full: list[dict[str, Any]] = [
            {**dict(r), "signal": None, "signal_note": None, "raised": None}
            for r in rows
        ]
        signal: list[dict[str, Any]] = [
            {
                "id": d["id"],
                "key": d["key"],
                "title": d["title"],
                "status": d["status"],
                "result": d["result"],
                "signal": d["signal"],
                "signal_note": d["signal_note"],
                "raised": d["raised"],
            }
            for d in self._signal_dep_rows(conn, task_id)
        ]
        return full + signal

    @staticmethod
    def _review_notes(conn: sqlite3.Connection, task_id: int) -> list[dict[str, Any]]:
        """Every change request made on a task, oldest first.

        Carried in claim responses so an author reopening a task always gets
        the reviewer's notes, even if an earlier inbox already delivered (and
        so consumed) the 'changes_requested' post.
        """
        rows = conn.execute(
            "SELECT author, body, created_at FROM posts "
            "WHERE task_id = ? AND kind = 'changes_requested' ORDER BY id",
            (task_id,),
        ).fetchall()
        return [
            {"reviewer": r["author"], "notes": r["body"], "at": r["created_at"]}
            for r in rows
        ]

    @staticmethod
    def _input_thread(conn: sqlite3.Connection, task_id: int) -> list[dict[str, Any]]:
        """Every input request made on a task and every answer, oldest first,
        so whoever claims it gets the answers even if they were not the one
        who asked."""
        marks = ", ".join("?" for _ in INPUT_KINDS)
        rows = conn.execute(
            "SELECT kind, author, body, created_at FROM posts "
            f"WHERE task_id = ? AND kind IN ({marks}) ORDER BY id",
            (task_id, *INPUT_KINDS),
        ).fetchall()
        return [
            {
                "kind": r["kind"],
                "author": r["author"],
                "body": r["body"],
                "at": r["created_at"],
            }
            for r in rows
        ]

    @staticmethod
    def _latest_answer(conn: sqlite3.Connection, task_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT author, body, created_at FROM posts WHERE task_id = ? "
            "AND kind = 'answer' ORDER BY id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        return {"author": row["author"], "body": row["body"], "at": row["created_at"]}

    # ---- public API -------------------------------------------------------

    def create_board(
        self,
        name: str,
        created_by: str,
        description: str = "",
        instructions: str = "",
    ) -> dict[str, Any]:
        validate_board_name(name)
        with self._tx() as conn:
            self._touch_agent(conn, created_by)
            if self._board_exists(conn, name):
                raise BoardError(f"board {name!r} already exists")
            now = self._now()
            conn.execute(
                "INSERT INTO boards (name, description, created_by, created_at, "
                "instructions) VALUES (?, ?, ?, ?, ?)",
                (name, description, created_by, now, instructions),
            )
        return {
            "name": name,
            "description": description,
            "instructions": instructions,
            "created_by": created_by,
            "created_at": now,
        }

    def update_board(
        self,
        agent: str,
        board: str,
        description: str | None = None,
        instructions: str | None = None,
    ) -> dict[str, Any]:
        """Change a board's description and/or standing instructions; None
        leaves a field as it is. New instructions are announced with a post."""
        with self._tx() as conn:
            self._touch_agent(conn, agent)
            self._require_board(conn, board)
            if description is not None:
                conn.execute(
                    "UPDATE boards SET description = ? WHERE name = ?",
                    (description, board),
                )
            if instructions is not None:
                conn.execute(
                    "UPDATE boards SET instructions = ? WHERE name = ?",
                    (instructions, board),
                )
                self._add_post(
                    conn,
                    None,
                    agent,
                    "instructions",
                    f"board instructions updated by {agent}: {instructions}"
                    if instructions
                    else f"board instructions cleared by {agent}",
                    board,
                )
            row = conn.execute(
                "SELECT name, description, instructions, created_by, created_at "
                "FROM boards WHERE name = ?",
                (board,),
            ).fetchone()
        return dict(row)

    def get_instructions(self, board: str) -> str:
        """The board's current standing instructions ("" when none)."""
        with self._tx() as conn:
            self._require_board(conn, board)
            return self._instructions(conn, board)

    @staticmethod
    def _instructions(conn: sqlite3.Connection, board: str) -> str:
        row = conn.execute(
            "SELECT instructions FROM boards WHERE name = ?", (board,)
        ).fetchone()
        return str(row["instructions"] or "") if row else ""

    def _board_names(self, conn: sqlite3.Connection, board: str) -> list[str]:
        if board == ALL_BOARDS:
            return [r[0] for r in conn.execute("SELECT name FROM boards ORDER BY name")]
        self._require_board(conn, board)
        return [board]

    def pause_board(
        self, agent: str, board: str = DEFAULT_BOARD, reason: str = ""
    ) -> list[dict[str, Any]]:
        """Stop new claims (work and review) on a board, or every board with
        ``"*"``. Claimed work carries on and can still be completed: the board
        drains. Posts a 'paused' notice so agents hear about it. Pausing an
        already paused board keeps the original pause."""
        with self._tx() as conn:
            self._touch_agent(conn, agent)
            names = self._board_names(conn, board)
            now = self._now()
            for name in names:
                if self._pause(conn, name) is not None:
                    continue
                conn.execute(
                    "UPDATE boards SET paused_at = ?, paused_by = ?, "
                    "pause_reason = ? WHERE name = ?",
                    (now, agent, reason, name),
                )
                why = f": {reason}" if reason else ""
                self._add_post(
                    conn,
                    None,
                    agent,
                    "paused",
                    f"board paused by {agent}{why}. Finish and complete the task "
                    "you hold; don't claim new work until the board is resumed.",
                    name,
                )
            return [self._board_state(conn, name) for name in names]

    def resume_board(
        self, agent: str, board: str = DEFAULT_BOARD
    ) -> list[dict[str, Any]]:
        """Allow claims again on a board (or every board with ``"*"``)."""
        with self._tx() as conn:
            self._touch_agent(conn, agent)
            names = self._board_names(conn, board)
            for name in names:
                if self._pause(conn, name) is None:
                    continue
                conn.execute(
                    "UPDATE boards SET paused_at = NULL, paused_by = NULL, "
                    "pause_reason = NULL WHERE name = ?",
                    (name,),
                )
                self._add_post(
                    conn,
                    None,
                    agent,
                    "resumed",
                    f"board resumed by {agent}; claims are open again",
                    name,
                )
            return [self._board_state(conn, name) for name in names]

    def archive_board(self, agent: str, board: str) -> dict[str, Any]:
        """Hide a finished board from msgboard-watch and the web UI. Refused
        for "main" and while any task on it is claimed or in review. Archiving
        an archived board changes nothing."""
        if board == DEFAULT_BOARD:
            raise BoardError(f"board {DEFAULT_BOARD!r} cannot be archived")
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            self._require_board(conn, board)
            if self._archive(conn, board) is None:
                in_flight = self._in_flight(conn, board)
                if in_flight:
                    raise BoardError(
                        f"board {board!r} has {in_flight} task(s) in flight; "
                        "pause it and let it drain before archiving"
                    )
                conn.execute(
                    "UPDATE boards SET archived_at = ?, archived_by = ? WHERE name = ?",
                    (self._now(), agent, board),
                )
                self._add_post(
                    conn, None, agent, "archived", f"board archived by {agent}", board
                )
            return self._archive_state(conn, board)

    def unarchive_board(self, agent: str, board: str) -> dict[str, Any]:
        """Show an archived board again."""
        with self._tx() as conn:
            self._touch_agent(conn, agent)
            self._require_board(conn, board)
            if self._archive(conn, board) is not None:
                conn.execute(
                    "UPDATE boards SET archived_at = NULL, archived_by = NULL "
                    "WHERE name = ?",
                    (board,),
                )
                self._add_post(
                    conn,
                    None,
                    agent,
                    "unarchived",
                    f"board unarchived by {agent}",
                    board,
                )
            return self._archive_state(conn, board)

    @staticmethod
    def _archive(conn: sqlite3.Connection, board: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT archived_at, archived_by FROM boards WHERE name = ?", (board,)
        ).fetchone()
        if row is None or row["archived_at"] is None:
            return None
        return {"archived_at": row["archived_at"], "archived_by": row["archived_by"]}

    def _archive_state(self, conn: sqlite3.Connection, board: str) -> dict[str, Any]:
        archive = self._archive(conn, board) or {}
        return {
            "name": board,
            "archived": bool(archive),
            "archived_at": archive.get("archived_at"),
            "archived_by": archive.get("archived_by"),
        }

    def _board_state(self, conn: sqlite3.Connection, board: str) -> dict[str, Any]:
        pause = self._pause(conn, board)
        return {
            "name": board,
            "paused": pause is not None,
            "pause": pause,
            "in_flight": self._in_flight(conn, board),
        }

    def board_state(self, board: str = DEFAULT_BOARD) -> dict[str, Any]:
        """Whether a board is paused, and how many tasks are still claimed or
        in review on it (0 = drained)."""
        with self._tx() as conn:
            self._expire_leases(conn)
            self._require_board(conn, board)
            return self._board_state(conn, board)

    def list_boards(self) -> list[dict[str, Any]]:
        with self._tx() as conn:
            self._expire_leases(conn)
            rows = conn.execute(
                "SELECT b.name, b.description, b.instructions, b.created_at, "
                "b.paused_at IS NOT NULL AS paused, b.paused_by, b.pause_reason, "
                "b.archived_at IS NOT NULL AS archived, b.archived_by, "
                "COALESCE(SUM(t.status = 'open'), 0) AS open, "
                "COALESCE(SUM(t.status = 'claimed'), 0) AS claimed, "
                "COALESCE(SUM(t.status = 'review'), 0) AS review, "
                "COALESCE(SUM(t.status = 'done'), 0) AS done, "
                "COALESCE(SUM(t.status = 'abandoned'), 0) AS abandoned, "
                "COALESCE(SUM(t.paused_at IS NOT NULL), 0) AS paused_tasks, "
                "COALESCE(SUM(t.input_requested_at IS NOT NULL), 0) "
                "AS awaiting_input, "
                "COALESCE(SUM(t.status IN ('claimed', 'review')), 0) AS in_flight "
                "FROM boards b LEFT JOIN tasks t ON t.board = b.name "
                "GROUP BY b.name ORDER BY b.name"
            ).fetchall()
        boards = [dict(r) for r in rows]
        for b in boards:
            b["paused"] = bool(b["paused"])
            b["archived"] = bool(b["archived"])
        return boards

    def post_task(
        self,
        author: str,
        title: str,
        body: str = "",
        paths: list[str] | None = None,
        specs: list[str] | None = None,
        priority: int = 0,
        board: str | None = None,
        key: str | None = None,
        depends_on: list[int | str] | None = None,
        needs_review: bool = False,
        from_task: int | None = None,
    ) -> dict[str, Any]:
        """Post a task. ``from_task`` marks it as a follow-up found while
        working that task: it records the link, posts it on the parent, and
        (when ``board`` is omitted) puts the new task on the parent's board."""
        paths = [_norm(p) for p in (paths or []) if _norm(p)]
        specs = specs or []
        with self._tx() as conn:
            parent = None if from_task is None else self._get(conn, from_task)
            if board is None:
                board = DEFAULT_BOARD if parent is None else parent.board
            self._require_board(conn, board)
            self._expire_leases(conn)
            self._touch_agent(conn, author)
            task_id = self._insert_task(
                conn,
                author,
                board,
                title,
                body,
                paths,
                specs,
                priority,
                key,
                needs_review,
                parent,
            )
            self._add_deps(conn, task_id, depends_on or [], board)
            self._check_cycles(conn, [task_id])
            return {
                "task": self._get(conn, task_id).to_dict(),
                "overlapping_tasks": self._live_overlaps(conn, paths, task_id, board),
            }

    def _insert_plan(
        self,
        conn: sqlite3.Connection,
        author: str,
        board: str,
        tasks: list[dict[str, Any]],
        spawned_from: Task | None = None,
        what: str = "plan task",
    ) -> list[int]:
        """Insert tasks whose depends_on may name each other's keys (forward
        references allowed). Raises, rolling back the caller's transaction, on
        a bad field, reference or cycle."""
        if not isinstance(tasks, list):
            raise BoardError(f"{what}s must be a list of task objects")
        ids: list[int] = []
        for n, spec in enumerate(tasks):
            if not isinstance(spec, dict):
                raise BoardError(f"{what} {n} is not an object")
            unknown = set(spec) - PLAN_FIELDS
            if unknown:
                raise BoardError(
                    f"{what} {n} has unknown fields {sorted(unknown)}; "
                    f"allowed: {PLAN_FIELDS_LIST}"
                )
            title = spec.get("title")
            if not isinstance(title, str) or not title.strip():
                raise BoardError(f"{what} {n} needs a title")
            paths = [_norm(p) for p in (spec.get("paths") or []) if _norm(p)]
            ids.append(
                self._insert_task(
                    conn,
                    author,
                    board,
                    title,
                    spec.get("body") or "",
                    paths,
                    list(spec.get("specs") or []),
                    int(spec.get("priority") or 0),
                    spec.get("key"),
                    bool(spec.get("needs_review", False)),
                    spawned_from,
                )
            )
        for task_id, spec in zip(ids, tasks, strict=True):
            self._add_deps(conn, task_id, spec.get("depends_on") or [], board)
        self._check_cycles(conn, ids)
        return ids

    def post_plan(
        self, author: str, tasks: list[dict[str, Any]], board: str = DEFAULT_BOARD
    ) -> dict[str, Any]:
        """Post several tasks at once, all or nothing.

        ``depends_on`` may name keys of other tasks in the plan (forward
        references allowed) or existing tasks on the board.
        """
        if not tasks:
            raise BoardError("a plan needs at least one task")
        with self._tx() as conn:
            self._require_board(conn, board)
            self._expire_leases(conn)
            self._touch_agent(conn, author)
            ids = self._insert_plan(conn, author, board, tasks)
            return {"tasks": [self._get(conn, i).to_dict() for i in ids]}

    def list_tasks(
        self,
        status: str | None = None,
        path: str | None = None,
        limit: int = 50,
        board: str | None = DEFAULT_BOARD,
    ) -> list[dict[str, Any]]:
        """List tasks on one board; ``board=None`` (or ``"*"``) lists all."""
        where: list[str] = []
        params: list[Any] = []
        if board is not None and board != ALL_BOARDS:
            where.append("board = ?")
            params.append(board)
        if status:
            where.append("status = ?")
            params.append(status)
            order = "priority DESC, id"
        else:
            order = (
                "CASE WHEN status = 'claimed' THEN 0 "
                "WHEN status = 'open' AND paused_at IS NULL THEN 1 "
                "WHEN status = 'open' THEN 2 ELSE 3 END, "
                "priority DESC, id"
            )
        clause = f"WHERE {' AND '.join(where)} " if where else ""
        with self._tx() as conn:
            self._expire_leases(conn)
            rows = conn.execute(
                f"SELECT * FROM tasks {clause}ORDER BY {order} LIMIT ?",
                (*params, limit),
            ).fetchall()
        tasks = [self._task(r) for r in rows]
        if path:
            tasks = [t for t in tasks if overlapping_paths([path], t.paths)]
        return [t.to_dict() for t in tasks]

    def get_task(self, task_id: int) -> dict[str, Any]:
        with self._tx() as conn:
            self._expire_leases(conn)
            task = self._get(conn, task_id)
            posts = conn.execute(
                "SELECT * FROM posts WHERE task_id = ? ORDER BY id", (task_id,)
            ).fetchall()
        return {
            "task": task.to_dict(),
            "posts": [Post(**dict(p)).to_dict() for p in posts],
        }

    def check_paths(
        self,
        paths: list[str],
        exclude_task_id: int | None = None,
        board: str = DEFAULT_BOARD,
    ) -> list[dict[str, Any]]:
        with self._tx() as conn:
            self._expire_leases(conn)
            return self._live_overlaps(conn, paths, exclude_task_id, board)

    def claim(self, agent: str, task_id: int, force: bool = False) -> dict[str, Any]:
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if task.status in ("done", "abandoned"):
                raise BoardError(f"task {task_id} is {task.status}")
            if task.status == "review":
                raise BoardError(
                    f"task {task_id} is awaiting review; reviewers take it with "
                    "claim_next_task(role='review')"
                )
            if task.status == "claimed" and task.claimed_by != agent:
                raise BoardError(
                    f"task {task_id} is claimed by {task.claimed_by} "
                    f"(lease {task.lease_remaining_s}s left)"
                )
            blockers = ", ".join(blocker_label(b) for b in task.blocked_by)
            held = task.status == "claimed" and task.claimed_by == agent
            if not held:
                self._refuse_if_paused(conn, task.board)
            if task.pause is not None and not force:
                raise BoardError(
                    f"{self._task_paused_message(task)}; resume_task it first, "
                    "or pass force=True to claim it anyway (that resumes it)"
                )
            if blockers and not force and not held:
                raise BoardError(
                    f"task {task_id} is blocked by {blockers}; "
                    "pass force=True to claim anyway"
                )
            note = f"{agent} claimed task"
            if blockers and force:
                note += f" (forced past unfinished dependencies {blockers})"
            if task.pause is not None:
                note += f" (forced past a pause by {task.pause['paused_by']})"
            now = self._now()
            conn.execute(
                "UPDATE tasks SET status = 'claimed', claimed_by = ?, "
                f"lease_expires = ?, {CLEAR_PAUSE}, updated_at = ? WHERE id = ?",
                (agent, now + self.lease_seconds, now, task_id),
            )
            self._add_post(conn, task_id, agent, "claim", note, task.board)
            task = self._get(conn, task_id)
            return {
                "task": task.to_dict(),
                "lease_seconds": self.lease_seconds,
                "dependencies": self._dependencies(conn, task_id),
                "review_notes": self._review_notes(conn, task_id),
                "input_thread": self._input_thread(conn, task_id),
                "overlapping_tasks": self._live_overlaps(
                    conn, task.paths, task_id, task.board
                ),
                "board_instructions": self._instructions(conn, task.board),
            }

    def _next_ready(
        self, conn: sqlite3.Connection, agent: str, avoid_overlaps: bool, board: str
    ) -> Task | None:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE board = ? AND status = 'open' "
            "ORDER BY priority DESC, id",
            (board,),
        ).fetchall()
        for task in (self._task(r) for r in rows):
            if not task.ready:
                continue
            busy = [
                o
                for o in self._live_overlaps(conn, task.paths, task.id, board)
                if o["status"] == "claimed" and o["claimed_by"] != agent
            ]
            if not busy or not avoid_overlaps:
                return task
        return None

    def claim_next(
        self,
        agent: str,
        avoid_overlaps: bool = True,
        board: str = DEFAULT_BOARD,
        role: str = "work",
    ) -> dict[str, Any] | None:
        """Claim the board's highest-priority open task, preferring ones that
        don't overlap with tasks other agents have claimed on that board.

        role='review' instead takes the oldest task awaiting review that
        ``agent`` did not write, and holds it under a review lease.
        """
        if role not in CLAIM_ROLES:
            raise BoardError(f"invalid role {role!r}; use one of {sorted(CLAIM_ROLES)}")
        if role == "review":
            return self._claim_review(agent, board)
        with self._tx() as conn:
            self._require_board(conn, board)
            self._expire_leases(conn)
            if self._pause(conn, board) is not None:
                return None
            chosen = self._next_ready(conn, agent, avoid_overlaps, board)
        if chosen is None:
            return None
        return self.claim(agent, chosen.id)

    def _claim_review(self, agent: str, board: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            self._require_board(conn, board)
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            if self._pause(conn, board) is not None:
                return None
            row = conn.execute(
                "SELECT * FROM tasks WHERE board = ? AND status = 'review' "
                "AND reviewer IS NULL AND COALESCE(claimed_by, '') != ? "
                "ORDER BY updated_at, id LIMIT 1",
                (board, agent),
            ).fetchone()
            if row is None:
                return None
            task_id: int = row["id"]
            now = self._now()
            conn.execute(
                "UPDATE tasks SET reviewer = ?, lease_expires = ?, updated_at = ? "
                "WHERE id = ?",
                (agent, now + self.lease_seconds, now, task_id),
            )
            self._add_post(
                conn,
                task_id,
                agent,
                "review_claim",
                f"{agent} is reviewing (author {row['claimed_by']})",
                board,
            )
            task = self._get(conn, task_id)
            return {
                "task": task.to_dict(),
                "role": "review",
                "lease_seconds": self.lease_seconds,
                "dependencies": self._dependencies(conn, task_id),
                "review_notes": self._review_notes(conn, task_id),
                "input_thread": self._input_thread(conn, task_id),
                "overlapping_tasks": self._live_overlaps(
                    conn, task.paths, task_id, task.board
                ),
                "board_instructions": self._instructions(conn, task.board),
            }

    def post(
        self,
        agent: str,
        body: str,
        task_id: int | None = None,
        kind: str = "note",
        board: str = DEFAULT_BOARD,
    ) -> dict[str, Any]:
        """Post a message. Posting on a task you hold renews the lease.

        With a task_id the post goes to that task's board, whatever ``board``
        says. ``kind`` is one of POST_KINDS.
        """
        if kind not in POST_KINDS:
            raise BoardError(
                f"invalid post kind {kind!r}; use one of {sorted(POST_KINDS)}"
            )
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            renewed: float | None = None
            answered = False
            if task_id is not None:
                task = self._get(conn, task_id)
                board = task.board
                if self._holds(task, agent):
                    renewed = self._renew(conn, task_id)
                if kind == "answer" and task.input_request is not None:
                    conn.execute(
                        f"UPDATE tasks SET {CLEAR_INPUT}, updated_at = ? WHERE id = ?",
                        (self._now(), task_id),
                    )
                    answered = True
            else:
                self._require_board(conn, board)
            post_id = self._add_post(conn, task_id, agent, kind, body, board)
        result: dict[str, Any] = {"post_id": post_id, "board": board}
        if answered:
            result["answered"] = True
        if renewed is not None:
            result["lease_expires_in_s"] = self.lease_seconds
        elif task_id is not None:
            result["note"] = "you do not hold this task's lease; nothing renewed"
        return result

    def request_input(self, agent: str, task_id: int, question: str) -> dict[str, Any]:
        """Flag a task as waiting for a person's feedback or more information.

        Posts the question as an 'input_requested' post. While the request is
        open the task carries ``input_request`` and, if it is open, is not
        ready, so claim_next skips it. An 'answer' post (from reply, or post
        with kind='answer') clears the request. Asking again while a request
        is open replaces the question. Renews the asker's lease if they hold
        the task.
        """
        if not question.strip():
            raise BoardError("request_input needs a question saying what you need")
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if task.status in ("done", "abandoned"):
                raise BoardError(
                    f"task {task_id} is {task.status}; reopen it or post a "
                    "new task before asking for input"
                )
            if self._holds(task, agent):
                self._renew(conn, task_id)
            now = self._now()
            conn.execute(
                "UPDATE tasks SET input_requested_at = ?, input_requested_by = ?, "
                "input_question = ?, updated_at = ? WHERE id = ?",
                (now, agent, question, now, task_id),
            )
            self._add_post(
                conn, task_id, agent, "input_requested", question, task.board
            )
            return self._get(conn, task_id).to_dict()

    def reply(self, author: str, task_id: int, body: str) -> dict[str, Any]:
        """Reply on a task's thread, as a person would from the web UI. While
        the task is awaiting input the reply is an 'answer' and clears the
        request; otherwise it is a plain note."""
        if not body.strip():
            raise BoardError("a reply needs a body")
        with self._tx() as conn:
            task = self._get(conn, task_id)
        kind = "answer" if task.input_request is not None else "note"
        posted = self.post(author, body, task_id, kind=kind)
        return {**posted, "kind": kind, "task": self.get_task(task_id)["task"]}

    def heartbeat(self, agent: str, task_id: int) -> dict[str, Any]:
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if not self._holds(task, agent):
                raise BoardError(
                    f"you do not hold task {task_id} (status {task.status}, "
                    f"claimed_by {task.claimed_by}, reviewer {task.reviewer}); "
                    "claim it again"
                )
            self._renew(conn, task_id)
        return {"task_id": task_id, "lease_expires_in_s": self.lease_seconds}

    def _finish(
        self,
        agent: str,
        task_id: int,
        status: str,
        kind: str,
        text: str,
        follow_ups: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if task.status in ("done", "abandoned"):
                raise BoardError(f"task {task_id} is already {task.status}")
            if task.status == "claimed" and task.claimed_by != agent:
                raise BoardError(f"task {task_id} is claimed by {task.claimed_by}")
            now = self._now()
            conn.execute(
                "UPDATE tasks SET status = ?, claimed_by = ?, lease_expires = NULL, "
                f"reviewer = NULL, result = ?, {CLEAR_PAUSE}, {CLEAR_INPUT}, "
                "updated_at = ? "
                "WHERE id = ?",
                (status, agent if status == "done" else None, text, now, task_id),
            )
            self._add_post(conn, task_id, agent, kind, text, task.board)
            if follow_ups:
                self._insert_plan(
                    conn, agent, task.board, follow_ups, task, "follow-up"
                )
            self._notify_dependents(conn, task, status, text)
            return self._get(conn, task_id).to_dict()

    def _notify_dependents(
        self, conn: sqlite3.Connection, task: Task, status: str, text: str
    ) -> None:
        label = task.key or task.title
        for dep_id in task.dependents:
            if status == "done":
                self._add_post(
                    conn,
                    dep_id,
                    "board",
                    "unblocked",
                    f"dependency #{task.id} ({label}) done: {text}"
                    f"{self._still_blocked_tail(conn, dep_id)}",
                    task.board,
                )
            elif self._blocked_by_task(conn, dep_id, task.id):
                self._add_post(
                    conn,
                    dep_id,
                    "board",
                    "blocked",
                    f"dependency #{task.id} ({label}) abandoned: {text} "
                    "- needs a decision",
                    task.board,
                )

    def _still_blocked_tail(self, conn: sqlite3.Connection, task_id: int) -> str:
        still = self._get(conn, task_id).blocked_by
        if not still:
            return " - now ready"
        return " - still blocked by " + ", ".join(blocker_label(b) for b in still)

    def _blocked_by_task(
        self, conn: sqlite3.Connection, task_id: int, upstream_id: int
    ) -> bool:
        """Whether ``task_id`` still waits on ``upstream_id`` (a full dep, or
        a signal dep whose signal is not raised)."""
        return any(b["id"] == upstream_id for b in self._get(conn, task_id).blocked_by)

    def raise_signal(
        self, agent: str, task_id: int, name: str, note: str = ""
    ) -> dict[str, Any]:
        """Announce a milestone on a task before it is done, so tasks that
        depend on ``'<key or id>:<name>'`` become ready.

        Only the agent holding the task (claimed by them, or its author while
        it is in review) may raise. Raising again is a no-op that returns the
        existing signal with already_raised=True.
        """
        validate_signal_name(name)
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            holds = task.status in ("claimed", "review") and task.claimed_by == agent
            if not holds:
                raise BoardError(
                    f"you do not hold task {task_id} (status {task.status}, "
                    f"claimed_by {task.claimed_by}); only its holder raises signals"
                )
            existing = conn.execute(
                "SELECT name, note, raised_by, raised_at FROM task_signals "
                "WHERE task_id = ? AND name = ?",
                (task_id, name),
            ).fetchone()
            if existing is not None:
                return {
                    "task": task.to_dict(),
                    "signal": dict(existing),
                    "already_raised": True,
                }
            now = self._now()
            conn.execute(
                "INSERT INTO task_signals (task_id, name, note, raised_by, raised_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (task_id, name, note, agent, now),
            )
            if task.status == "claimed":
                self._renew(conn, task_id)
            self._add_post(
                conn,
                task_id,
                agent,
                "signal",
                f"signal {name} raised: {note}",
                task.board,
            )
            label = task.key or task.title
            waiting = [
                r[0]
                for r in conn.execute(
                    "SELECT task_id FROM signal_deps WHERE depends_on_id = ? "
                    "AND signal = ? ORDER BY task_id",
                    (task_id, name),
                )
            ]
            for dep_id in waiting:
                self._add_post(
                    conn,
                    dep_id,
                    "board",
                    "unblocked",
                    f"dependency #{task_id} ({label}) signal '{name}' raised: {note}"
                    f"{self._still_blocked_tail(conn, dep_id)}",
                    task.board,
                )
            return {
                "task": self._get(conn, task_id).to_dict(),
                "signal": {
                    "name": name,
                    "note": note,
                    "raised_by": agent,
                    "raised_at": now,
                },
                "already_raised": False,
            }

    def complete(
        self,
        agent: str,
        task_id: int,
        result: str,
        follow_ups: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Mark a task done, or for a needs_review task, hand it to review.

        A task going to review keeps its author in claimed_by and stores the
        result; its dependents stay blocked until a reviewer approves.

        ``follow_ups`` (task objects, as in post_plan) are posted on the
        task's board in the same transaction, linked to it via spawned_from.
        """
        with self._tx() as conn:
            self._expire_leases(conn)
            task = self._get(conn, task_id)
        if task.status == "review":
            raise BoardError(
                f"task {task_id} is already awaiting review; a reviewer approves it"
            )
        if not task.needs_review:
            return self._finish(agent, task_id, "done", "done", result, follow_ups)
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if task.status in ("done", "abandoned"):
                raise BoardError(f"task {task_id} is already {task.status}")
            if task.status == "review":
                raise BoardError(f"task {task_id} is already awaiting review")
            if task.status == "claimed" and task.claimed_by != agent:
                raise BoardError(f"task {task_id} is claimed by {task.claimed_by}")
            conn.execute(
                "UPDATE tasks SET status = 'review', claimed_by = ?, "
                "lease_expires = NULL, reviewer = NULL, result = ?, "
                f"{CLEAR_PAUSE}, updated_at = ? WHERE id = ?",
                (agent, result, self._now(), task_id),
            )
            self._add_post(conn, task_id, agent, "review_requested", result, task.board)
            if follow_ups:
                self._insert_plan(
                    conn, agent, task.board, follow_ups, task, "follow-up"
                )
            return self._get(conn, task_id).to_dict()

    def _reviewing(self, conn: sqlite3.Connection, agent: str, task_id: int) -> Task:
        task = self._get(conn, task_id)
        if task.status != "review":
            raise BoardError(f"task {task_id} is {task.status}, not in review")
        if task.reviewer != agent:
            who = task.reviewer or "nobody"
            raise BoardError(
                f"task {task_id} is being reviewed by {who}, not {agent}; take a "
                "review with claim_next_task(role='review')"
            )
        return task

    def approve(self, agent: str, task_id: int, notes: str = "") -> dict[str, Any]:
        """The current reviewer approves: the task is done and its dependents
        hear they are unblocked."""
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._reviewing(conn, agent, task_id)
            conn.execute(
                "UPDATE tasks SET status = 'done', reviewer = NULL, reviewed_by = ?, "
                "lease_expires = NULL, updated_at = ? WHERE id = ?",
                (agent, self._now(), task_id),
            )
            self._add_post(
                conn, task_id, agent, "approved", notes or "approved", task.board
            )
            result = task.result or ""
            self._notify_dependents(
                conn, task, "done", f"{result} (approved by {agent})"
            )
            return self._get(conn, task_id).to_dict()

    def request_changes(self, agent: str, task_id: int, notes: str) -> dict[str, Any]:
        """The current reviewer sends the task back: it reopens for any agent
        (its author is told through the post), with the reviewer's notes."""
        if not notes.strip():
            raise BoardError("request_changes needs notes saying what to change")
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._reviewing(conn, agent, task_id)
            conn.execute(
                "UPDATE tasks SET status = 'open', claimed_by = NULL, reviewer = NULL, "
                "lease_expires = NULL, updated_at = ? WHERE id = ?",
                (self._now(), task_id),
            )
            self._add_post(
                conn,
                task_id,
                agent,
                "changes_requested",
                f"changes requested for {task.claimed_by}: {notes}",
                task.board,
            )
            return self._get(conn, task_id).to_dict()

    def release(
        self, agent: str, task_id: int, reason: str, pause: bool = False
    ) -> dict[str, Any]:
        """Give a task back to the board so another agent can pick it up.

        ``pause=True`` parks it instead: it goes back to open but paused, so
        claim_next hands it to nobody until someone calls resume_task. Use it
        when the task is blocked on something no agent can do (a person must
        act first); ``reason`` becomes the pause reason.
        """
        with self._tx() as conn:
            self._expire_leases(conn)
            task = self._get(conn, task_id)
            if not self._holds(task, agent):
                raise BoardError(f"you do not hold task {task_id}")
            if pause and task.status == "review":
                raise BoardError(
                    f"task {task_id} is in review; release it without pause"
                )
            if pause:
                conn.execute(
                    "UPDATE tasks SET status = 'open', claimed_by = NULL, "
                    "lease_expires = NULL, paused_at = ?, paused_by = ?, "
                    "pause_reason = ?, updated_at = ? WHERE id = ?",
                    (self._now(), agent, reason, self._now(), task_id),
                )
                self._add_post(
                    conn,
                    task_id,
                    agent,
                    "paused",
                    f"released and paused by {agent}: {reason}",
                    task.board,
                )
                return self._get(conn, task_id).to_dict()
            if task.status == "review":
                # Back to the review queue for another reviewer.
                conn.execute(
                    "UPDATE tasks SET reviewer = NULL, lease_expires = NULL, "
                    "updated_at = ? WHERE id = ?",
                    (self._now(), task_id),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET status = 'open', claimed_by = NULL, "
                    "lease_expires = NULL, updated_at = ? WHERE id = ?",
                    (self._now(), task_id),
                )
            self._add_post(conn, task_id, agent, "release", reason, task.board)
            return self._get(conn, task_id).to_dict()

    def abandon(self, agent: str, task_id: int, reason: str) -> dict[str, Any]:
        return self._finish(agent, task_id, "abandoned", "abandon", reason)

    @staticmethod
    def _task_paused_message(task: Task) -> str:
        pause = task.pause or {}
        why = f": {pause['reason']}" if pause.get("reason") else ""
        return f"task {task.id} is paused by {pause.get('paused_by')}{why}"

    def pause_task(self, agent: str, task_id: int, reason: str) -> dict[str, Any]:
        """Hold a task back: it stays open but is not ready, so claim_next
        skips it and claim refuses it without force. For work that is waiting
        on something outside the board (a person, another team, a release).

        An open task can be paused by anyone. A claimed task only by the agent
        holding it, which releases it (same as release(pause=True)). Pausing a
        paused task keeps the original pause.
        """
        if not reason.strip():
            raise BoardError("pause_task needs a reason: what it is waiting on")
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
        if task.status == "claimed":
            if task.claimed_by != agent:
                raise BoardError(
                    f"task {task_id} is claimed by {task.claimed_by}; only they "
                    "can pause it (release_task with pause=true)"
                )
            return self.release(agent, task_id, reason, pause=True)
        if task.status != "open":
            raise BoardError(
                f"task {task_id} is {task.status}; only open or claimed tasks "
                "can be paused"
            )
        with self._tx() as conn:
            task = self._get(conn, task_id)
            if task.status != "open":
                raise BoardError(
                    f"task {task_id} became {task.status} while pausing; try again"
                )
            if task.pause is None:
                now = self._now()
                conn.execute(
                    "UPDATE tasks SET paused_at = ?, paused_by = ?, "
                    "pause_reason = ?, updated_at = ? WHERE id = ?",
                    (now, agent, reason, now, task_id),
                )
                self._add_post(
                    conn,
                    task_id,
                    agent,
                    "paused",
                    f"paused by {agent}: {reason}",
                    task.board,
                )
            return self._get(conn, task_id).to_dict()

    def resume_task(self, agent: str, task_id: int, note: str = "") -> dict[str, Any]:
        """Lift a task's pause so it can be claimed again. Resuming a task
        that is not paused changes nothing."""
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if task.pause is not None:
                conn.execute(
                    f"UPDATE tasks SET {CLEAR_PAUSE}, updated_at = ? WHERE id = ?",
                    (self._now(), task_id),
                )
                text = f"resumed by {agent}"
                if note:
                    text += f": {note}"
                self._add_post(conn, task_id, agent, "resumed", text, task.board)
            return self._get(conn, task_id).to_dict()

    def reopen(
        self, agent: str, task_id: int, reason: str, pause: bool = False
    ) -> dict[str, Any]:
        """Bring an abandoned task back to open, keeping its id, history and
        dependency links. ``pause=True`` reopens it paused, with ``reason`` as
        the pause reason. Dependents waiting on it hear that it is back."""
        if not reason.strip():
            raise BoardError("reopen_task needs a reason")
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if task.status != "abandoned":
                raise BoardError(
                    f"task {task_id} is {task.status}; only abandoned tasks can "
                    "be reopened"
                )
            now = self._now()
            conn.execute(
                "UPDATE tasks SET status = 'open', claimed_by = NULL, "
                "lease_expires = NULL, reviewer = NULL, result = NULL, "
                "paused_at = ?, paused_by = ?, pause_reason = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    now if pause else None,
                    agent if pause else None,
                    reason if pause else None,
                    now,
                    task_id,
                ),
            )
            state = "reopened paused" if pause else "reopened"
            self._add_post(
                conn,
                task_id,
                agent,
                "reopened",
                f"{state} by {agent}: {reason}",
                task.board,
            )
            label = task.key or task.title
            for dep_id in task.dependents:
                if self._blocked_by_task(conn, dep_id, task_id):
                    self._add_post(
                        conn,
                        dep_id,
                        "board",
                        "blocked",
                        f"dependency #{task_id} ({label}) {state}: {reason} "
                        "- waiting on it again",
                        task.board,
                    )
            return self._get(conn, task_id).to_dict()

    def _wait_probe(
        self, agent: str, task_id: int | None, board: str, until: str
    ) -> tuple[Any, Task | None, str | None]:
        """One read of the state a wait watches: a change marker, a task, and
        a pause message if the board being waited on is paused."""
        with self._tx() as conn:
            self._expire_leases(conn)
            if task_id is not None:
                task = self._get(conn, task_id)
                count: int = conn.execute(
                    "SELECT COUNT(*) FROM posts WHERE task_id = ?", (task_id,)
                ).fetchone()[0]
                return (
                    (task.updated_at, count),
                    task,
                    self._pause_note(conn, task.board),
                )
            self._require_board(conn, board)
            paused = self._pause_note(conn, board)
            if until == "any_ready":
                ready = None if paused else self._next_ready(conn, agent, True, board)
                return None, ready, paused
            if until == "drained":
                return self._in_flight(conn, board), None, paused
            max_id: int = conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM posts WHERE board = ?", (board,)
            ).fetchone()[0]
            return max_id, None, paused

    def _answer_for(self, task_id: int) -> dict[str, Any] | None:
        with self._tx() as conn:
            return self._latest_answer(conn, task_id)

    def _pause_note(self, conn: sqlite3.Connection, board: str) -> str | None:
        pause = self._pause(conn, board)
        return None if pause is None else self._paused_message(board, pause)

    def renew_held(self, agent: str) -> list[int]:
        """Renew every lease ``agent`` holds, on any board.

        Only lease_expires moves (not updated_at), so a waiter renewing its own
        task does not count as a change to it.
        """
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            held_where = (
                "(status = 'claimed' AND claimed_by = ?) "
                "OR (status = 'review' AND reviewer = ?)"
            )
            held = [
                r[0]
                for r in conn.execute(
                    f"SELECT id FROM tasks WHERE {held_where}", (agent, agent)
                )
            ]
            conn.execute(
                f"UPDATE tasks SET lease_expires = ? WHERE {held_where}",
                (self._now() + self.lease_seconds, agent, agent),
            )
        return held

    def wait_steps(
        self,
        agent: str,
        *,
        task_id: int | None = None,
        board: str = DEFAULT_BOARD,
        until: str = "done",
        timeout_s: float = 120,
        poll_s: float = 0.5,
        signal: str | None = None,
    ) -> Generator[float, None, dict[str, Any]]:
        """The wait_for loop as a generator, so sync and async callers can
        drive it with their own sleep.

        Validates arguments now; each ``next()`` polls the DB once and yields
        how long to sleep before the next poll. The generator's return value
        is the wait_for result.
        """
        if task_id is not None:
            if until not in WAIT_TASK_STATES:
                raise BoardError(
                    f"invalid until {until!r} for a task wait; use one of "
                    f"{sorted(WAIT_TASK_STATES)}"
                )
        elif until not in WAIT_BOARD_STATES:
            raise BoardError(
                f"invalid until {until!r} for a board wait (no task_id); use one "
                f"of {sorted(WAIT_BOARD_STATES)}"
            )
        if until == "signal":
            if signal is None:
                raise BoardError("until='signal' needs signal=<name>")
            validate_signal_name(signal)
        elif signal is not None:
            raise BoardError(
                f"signal={signal!r} only applies to until='signal', not {until!r}"
            )
        timeout = min(max(float(timeout_s), 0.0), MAX_WAIT_SECONDS)
        poll = max(float(poll_s), MIN_POLL_SECONDS)
        # Fail fast on a missing task or board.
        self._wait_probe(agent, task_id, board, until)
        return self._wait_gen(agent, task_id, board, until, timeout, poll, signal)

    def _wait_gen(
        self,
        agent: str,
        task_id: int | None,
        board: str,
        until: str,
        timeout: float,
        poll: float,
        signal: str | None = None,
    ) -> Generator[float, None, dict[str, Any]]:
        start = self._now()
        baseline, _, _ = self._wait_probe(agent, task_id, board, until)
        renew_every = min(WAIT_RENEW_EVERY_S, self.lease_seconds / 3)
        last_renew = start
        self.renew_held(agent)
        while True:
            marker, task, paused = self._wait_probe(agent, task_id, board, until)
            satisfied = self._wait_satisfied(
                agent, until, baseline, marker, task, signal
            )
            note: str | None = None
            if not satisfied and paused is not None and until in WAIT_STOPS_ON_PAUSE:
                note = f"{paused}; stop picking up work"
            elif (
                not satisfied
                and task_id is not None
                and task is not None
                and until != "changed"
                and task.status in ("done", "abandoned")
            ):
                goal = f"raise {signal!r}" if until == "signal" else f"be {until}"
                if until == "answered":
                    goal = "be answered"
                note = f"task {task_id} is {task.status}; it will never {goal}"
            now = self._now()
            elapsed = now - start
            if satisfied or note is not None or elapsed >= timeout:
                self.renew_held(agent)
                result: dict[str, Any] = {
                    "satisfied": satisfied,
                    "waited_s": round(elapsed, 3),
                    "task": task.to_dict() if task is not None else None,
                }
                if satisfied and until == "answered" and task_id is not None:
                    result["answer"] = self._answer_for(task_id)
                if paused is not None:
                    result["paused"] = True
                if note is not None:
                    result["note"] = note
                elif not satisfied:
                    result["note"] = f"timed out after {round(elapsed, 3)}s"
                return result
            if now - last_renew >= renew_every:
                self.renew_held(agent)
                last_renew = now
            yield max(
                min(poll, timeout - elapsed, last_renew + renew_every - now),
                MIN_POLL_SECONDS,
            )

    @staticmethod
    def _wait_satisfied(
        agent: str,
        until: str,
        baseline: Any,
        marker: Any,
        task: Task | None,
        signal: str | None = None,
    ) -> bool:
        if until == "changed":
            return marker != baseline
        if until == "any_ready":
            return task is not None
        if until == "drained":
            return marker == 0
        if task is None:
            return False
        if until == "done":
            return task.status == "done"
        if until == "ready":
            return task.ready
        if until == "signal":
            return task.status == "done" or any(
                s["name"] == signal for s in task.signals
            )
        if until == "answered":
            return task.input_request is None and task.status not in (
                "done",
                "abandoned",
            )
        # claimable: probing expired lapsed leases, which reopens them.
        return task.ready or (task.status == "claimed" and task.claimed_by == agent)

    def wait_for(
        self,
        agent: str,
        *,
        task_id: int | None = None,
        board: str = DEFAULT_BOARD,
        until: str = "done",
        timeout_s: float = 120,
        poll_s: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        signal: str | None = None,
    ) -> dict[str, Any]:
        """Block until a task (task_id given) or a board reaches a state.

        Task states: done | ready (open and unblocked) | claimable (ready, or
        its lease lapsed) | changed (updated or posted on) | signal (the task
        raised ``signal``, or is done) | answered (no input request is open;
        the result carries the latest ``answer``). Board states:
        any_ready (claim_next would hand this agent a task) | changed (any new
        post) | drained (nothing claimed or in review). Waits for claimable
        work (any_ready, ready, claimable) end early if the board is paused. Returns {"satisfied", "waited_s", "task"}. Renews the leases
        ``agent`` holds while it waits.
        """
        steps = self.wait_steps(
            agent,
            task_id=task_id,
            board=board,
            until=until,
            timeout_s=timeout_s,
            poll_s=poll_s,
            signal=signal,
        )
        while True:
            try:
                delay = next(steps)
            except StopIteration as stop:
                return stop.value
            sleep(delay)

    def unread(
        self, agent: str, limit: int = 50, board: str = DEFAULT_BOARD
    ) -> list[dict[str, Any]]:
        """Posts by others on ``board`` since this agent last read that board;
        advances the agent's cursor for that board only.

        Includes posts on any task in the board, so agents hear about
        neighbours' work.
        """
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            row = conn.execute(
                "SELECT last_read_id FROM cursors WHERE agent = ? AND board = ?",
                (agent, board),
            ).fetchone()
            cursor: int = row["last_read_id"] if row else 0
            rows = conn.execute(
                "SELECT * FROM posts WHERE board = ? AND id > ? AND author != ? "
                "ORDER BY id LIMIT ?",
                (board, cursor, agent, limit),
            ).fetchall()
            if len(rows) < limit:
                new_cursor = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM posts WHERE board = ?",
                    (board,),
                ).fetchone()[0]
            else:
                new_cursor = rows[-1]["id"]
            conn.execute(
                "INSERT INTO cursors (agent, board, last_read_id) VALUES (?, ?, ?) "
                "ON CONFLICT (agent, board) DO UPDATE "
                "SET last_read_id = excluded.last_read_id",
                (agent, board, max(cursor, new_cursor)),
            )
        return [Post(**dict(r)).to_dict() for r in rows]

    def feed(
        self,
        task_id: int | None = None,
        since_id: int = 0,
        limit: int = 50,
        board: str | None = None,
    ) -> list[dict[str, Any]]:
        """Recent posts, oldest first; ``board=None`` (or ``"*"``) means all."""
        where: list[str] = ["id > ?"]
        params: list[Any] = [since_id]
        if task_id is not None:
            where.append("task_id = ?")
            params.append(task_id)
        if board is not None and board != ALL_BOARDS:
            where.append("board = ?")
            params.append(board)
        rows = self._conn.execute(
            f"SELECT * FROM posts WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [Post(**dict(r)).to_dict() for r in reversed(rows)]

    def agents(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT a.name, a.last_seen_at, "
            "(SELECT GROUP_CONCAT(id) FROM tasks t WHERE t.claimed_by = a.name "
            " AND t.status = 'claimed') AS holding, "
            "(SELECT GROUP_CONCAT(id) FROM tasks t WHERE t.reviewer = a.name "
            " AND t.status = 'review') AS reviewing "
            "FROM agents a ORDER BY a.last_seen_at DESC"
        ).fetchall()

        def ids(raw: str | None) -> list[int]:
            return [int(x) for x in raw.split(",")] if raw else []

        return [
            {
                "name": r["name"],
                "last_seen_s_ago": int(self._now() - r["last_seen_at"]),
                "holding": ids(r["holding"]),
                "reviewing": ids(r["reviewing"]),
            }
            for r in rows
        ]
