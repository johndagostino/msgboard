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
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_LEASE_SECONDS: int = 600

SCHEMA: str = """
CREATE TABLE IF NOT EXISTS tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    specs         TEXT NOT NULL DEFAULT '[]',
    paths         TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'claimed', 'done', 'abandoned')),
    priority      INTEGER NOT NULL DEFAULT 0,
    created_by    TEXT NOT NULL,
    claimed_by    TEXT,
    lease_expires REAL,
    result        TEXT,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks (status);

CREATE TABLE IF NOT EXISTS posts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER REFERENCES tasks (id),
    author     TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'note',
    body       TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_task ON posts (task_id);

CREATE TABLE IF NOT EXISTS agents (
    name         TEXT PRIMARY KEY,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    last_seen_at REAL NOT NULL
);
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
    created_by: str
    claimed_by: str | None
    lease_expires: float | None
    result: str | None
    created_at: float
    updated_at: float
    lease_remaining_s: int | None = field(default=None)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Post:
    id: int
    task_id: int | None
    author: str
    kind: str
    body: str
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
        self._conn = sqlite3.connect(
            self.db_path, timeout=30, isolation_level=None, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        # WAL lets many agent processes share one board file.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        # IMMEDIATE takes the write lock up front so claim races are serialized.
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
            "SELECT id, claimed_by FROM tasks "
            "WHERE status = 'claimed' AND lease_expires < ?",
            (now,),
        ).fetchall()
        for row in expired:
            conn.execute(
                "UPDATE tasks SET status = 'open', claimed_by = NULL, "
                "lease_expires = NULL, updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            conn.execute(
                "INSERT INTO posts (task_id, author, kind, body, created_at) "
                "VALUES (?, 'board', 'lapsed', ?, ?)",
                (row["id"], f"lease held by {row['claimed_by']} lapsed", now),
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
            if lease is not None and row["status"] == "claimed"
            else None
        )
        return Task(
            id=row["id"],
            title=row["title"],
            body=row["body"],
            specs=json.loads(row["specs"]),
            paths=json.loads(row["paths"]),
            status=row["status"],
            priority=row["priority"],
            created_by=row["created_by"],
            claimed_by=row["claimed_by"],
            lease_expires=lease,
            result=row["result"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            lease_remaining_s=remaining,
        )

    def _get(self, conn: sqlite3.Connection, task_id: int) -> Task:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise BoardError(f"task {task_id} does not exist")
        return self._task(row)

    def _add_post(
        self,
        conn: sqlite3.Connection,
        task_id: int | None,
        author: str,
        kind: str,
        body: str,
    ) -> int:
        cur = conn.execute(
            "INSERT INTO posts (task_id, author, kind, body, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (task_id, author, kind, body, self._now()),
        )
        return _rowid(cur)

    def _renew(self, conn: sqlite3.Connection, task_id: int) -> float:
        expires = self._now() + self.lease_seconds
        conn.execute(
            "UPDATE tasks SET lease_expires = ?, updated_at = ? WHERE id = ?",
            (expires, self._now(), task_id),
        )
        return expires

    def _live_overlaps(
        self, conn: sqlite3.Connection, paths: list[str], exclude_id: int | None
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status IN ('open', 'claimed')"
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

    # ---- public API -------------------------------------------------------

    def post_task(
        self,
        author: str,
        title: str,
        body: str = "",
        paths: list[str] | None = None,
        specs: list[str] | None = None,
        priority: int = 0,
    ) -> dict[str, Any]:
        paths = [_norm(p) for p in (paths or []) if _norm(p)]
        specs = specs or []
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, author)
            now = self._now()
            cur = conn.execute(
                "INSERT INTO tasks (title, body, specs, paths, priority, created_by, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    title,
                    body,
                    json.dumps(specs),
                    json.dumps(paths),
                    priority,
                    author,
                    now,
                    now,
                ),
            )
            task_id = _rowid(cur)
            self._add_post(conn, task_id, author, "task", f"posted task: {title}")
            return {
                "task": self._get(conn, task_id).to_dict(),
                "overlapping_tasks": self._live_overlaps(conn, paths, task_id),
            }

    def list_tasks(
        self,
        status: str | None = None,
        path: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with self._tx() as conn:
            self._expire_leases(conn)
            if status:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status = ? "
                    "ORDER BY priority DESC, id LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY "
                    "CASE status WHEN 'claimed' THEN 0 WHEN 'open' THEN 1 ELSE 2 END, "
                    "priority DESC, id LIMIT ?",
                    (limit,),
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
        self, paths: list[str], exclude_task_id: int | None = None
    ) -> list[dict[str, Any]]:
        with self._tx() as conn:
            self._expire_leases(conn)
            return self._live_overlaps(conn, paths, exclude_task_id)

    def claim(self, agent: str, task_id: int) -> dict[str, Any]:
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if task.status in ("done", "abandoned"):
                raise BoardError(f"task {task_id} is {task.status}")
            if task.status == "claimed" and task.claimed_by != agent:
                raise BoardError(
                    f"task {task_id} is claimed by {task.claimed_by} "
                    f"(lease {task.lease_remaining_s}s left)"
                )
            now = self._now()
            conn.execute(
                "UPDATE tasks SET status = 'claimed', claimed_by = ?, "
                "lease_expires = ?, updated_at = ? WHERE id = ?",
                (agent, now + self.lease_seconds, now, task_id),
            )
            self._add_post(conn, task_id, agent, "claim", f"{agent} claimed task")
            task = self._get(conn, task_id)
            return {
                "task": task.to_dict(),
                "lease_seconds": self.lease_seconds,
                "overlapping_tasks": self._live_overlaps(conn, task.paths, task_id),
            }

    def claim_next(
        self, agent: str, avoid_overlaps: bool = True
    ) -> dict[str, Any] | None:
        """Claim the highest-priority open task, preferring ones that don't
        overlap with tasks other agents have claimed."""
        with self._tx() as conn:
            self._expire_leases(conn)
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status = 'open' ORDER BY priority DESC, id"
            ).fetchall()
            candidates = [self._task(r) for r in rows]
            chosen: Task | None = None
            for task in candidates:
                busy = [
                    o
                    for o in self._live_overlaps(conn, task.paths, task.id)
                    if o["status"] == "claimed" and o["claimed_by"] != agent
                ]
                if not busy or not avoid_overlaps:
                    chosen = task
                    break
            if chosen is None and candidates and not avoid_overlaps:
                chosen = candidates[0]
        if chosen is None:
            return None
        return self.claim(agent, chosen.id)

    def post(
        self, agent: str, body: str, task_id: int | None = None, kind: str = "note"
    ) -> dict[str, Any]:
        """Post a message. Posting on a task you hold renews the lease."""
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            renewed: float | None = None
            if task_id is not None:
                task = self._get(conn, task_id)
                if task.status == "claimed" and task.claimed_by == agent:
                    renewed = self._renew(conn, task_id)
            post_id = self._add_post(conn, task_id, agent, kind, body)
        result: dict[str, Any] = {"post_id": post_id}
        if renewed is not None:
            result["lease_expires_in_s"] = self.lease_seconds
        elif task_id is not None:
            result["note"] = "you do not hold this task's lease; nothing renewed"
        return result

    def heartbeat(self, agent: str, task_id: int) -> dict[str, Any]:
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            task = self._get(conn, task_id)
            if task.status != "claimed" or task.claimed_by != agent:
                raise BoardError(
                    f"you do not hold task {task_id} (status {task.status}, "
                    f"claimed_by {task.claimed_by}); claim it again"
                )
            self._renew(conn, task_id)
        return {"task_id": task_id, "lease_expires_in_s": self.lease_seconds}

    def _finish(
        self, agent: str, task_id: int, status: str, kind: str, text: str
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
                "result = ?, updated_at = ? WHERE id = ?",
                (status, agent if status == "done" else None, text, now, task_id),
            )
            self._add_post(conn, task_id, agent, kind, text)
            return self._get(conn, task_id).to_dict()

    def complete(self, agent: str, task_id: int, result: str) -> dict[str, Any]:
        return self._finish(agent, task_id, "done", "done", result)

    def release(self, agent: str, task_id: int, reason: str) -> dict[str, Any]:
        """Give a task back to the board so another agent can pick it up."""
        with self._tx() as conn:
            self._expire_leases(conn)
            task = self._get(conn, task_id)
            if task.status != "claimed" or task.claimed_by != agent:
                raise BoardError(f"you do not hold task {task_id}")
            conn.execute(
                "UPDATE tasks SET status = 'open', claimed_by = NULL, "
                "lease_expires = NULL, updated_at = ? WHERE id = ?",
                (self._now(), task_id),
            )
            self._add_post(conn, task_id, agent, "release", reason)
            return self._get(conn, task_id).to_dict()

    def abandon(self, agent: str, task_id: int, reason: str) -> dict[str, Any]:
        return self._finish(agent, task_id, "abandoned", "abandon", reason)

    def unread(self, agent: str, limit: int = 50) -> list[dict[str, Any]]:
        """Posts by others since this agent last read; advances the cursor.

        Includes posts on any task, so agents hear about neighbours' work.
        """
        with self._tx() as conn:
            self._expire_leases(conn)
            self._touch_agent(conn, agent)
            cursor = conn.execute(
                "SELECT last_read_id FROM agents WHERE name = ?", (agent,)
            ).fetchone()["last_read_id"]
            rows = conn.execute(
                "SELECT * FROM posts WHERE id > ? AND author != ? ORDER BY id LIMIT ?",
                (cursor, agent, limit),
            ).fetchall()
            if len(rows) < limit:
                new_cursor = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM posts"
                ).fetchone()[0]
            else:
                new_cursor = rows[-1]["id"]
            conn.execute(
                "UPDATE agents SET last_read_id = ? WHERE name = ?",
                (new_cursor, agent),
            )
        return [Post(**dict(r)).to_dict() for r in rows]

    def feed(
        self, task_id: int | None = None, since_id: int = 0, limit: int = 50
    ) -> list[dict[str, Any]]:
        if task_id is None:
            rows = self._conn.execute(
                "SELECT * FROM posts WHERE id > ? ORDER BY id DESC LIMIT ?",
                (since_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM posts WHERE task_id = ? AND id > ? "
                "ORDER BY id DESC LIMIT ?",
                (task_id, since_id, limit),
            ).fetchall()
        return [Post(**dict(r)).to_dict() for r in reversed(rows)]

    def agents(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT a.name, a.last_seen_at, "
            "(SELECT GROUP_CONCAT(id) FROM tasks t WHERE t.claimed_by = a.name "
            " AND t.status = 'claimed') AS holding "
            "FROM agents a ORDER BY a.last_seen_at DESC"
        ).fetchall()
        return [
            {
                "name": r["name"],
                "last_seen_s_ago": int(self._now() - r["last_seen_at"]),
                "holding": [int(x) for x in r["holding"].split(",")]
                if r["holding"]
                else [],
            }
            for r in rows
        ]
