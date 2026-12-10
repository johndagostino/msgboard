from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from rich.console import Console

from msgboard.board import Board
from msgboard.watch import connect_readonly, render, snapshot

LEGACY_SCHEMA: str = """
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '', specs TEXT NOT NULL DEFAULT '[]',
    paths TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'open',
    priority INTEGER NOT NULL DEFAULT 0, created_by TEXT NOT NULL,
    claimed_by TEXT, lease_expires REAL, result TEXT,
    created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, author TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note', body TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE agents (
    name TEXT PRIMARY KEY, last_read_id INTEGER NOT NULL DEFAULT 0,
    last_seen_at REAL NOT NULL
);
"""


def _text(snap_render: object) -> str:
    console = Console(record=True, width=160)
    console.print(snap_render)
    return console.export_text()


def test_snapshot_shows_claims_leases_and_blocked_tasks(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db, lease_seconds=300)
    board.create_board("web", "lead", description="frontend work")
    api = board.post_task("lead", "build api", board="web", key="api")["task"]
    ui = board.post_task("lead", "build ui", board="web", depends_on=["api"])["task"]
    board.claim("alice", api["id"])
    board.close()

    snap = snapshot(connect_readonly(db))

    (web,) = snap.boards
    by_id = {t.id: t for t in web.tasks}
    assert web.tasks[0].id == api["id"]
    assert by_id[api["id"]].claimed_by == "alice"
    assert 0 < (by_id[api["id"]].lease_remaining_s or 0) <= 300
    assert by_id[ui["id"]].blocked_by == [api["id"]]
    assert not by_id[ui["id"]].ready
    assert {a["name"]: a["holding"] for a in snap.agents}["alice"] == [api["id"]]

    out = _text(render(snap, str(db)))
    assert "frontend work" in out
    assert "waits on #" in out
    assert "alice" in out


def test_board_filter_and_hide_done(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    board.create_board("other", "lead")
    done = board.post_task("lead", "finished")["task"]
    board.claim("a", done["id"])
    board.complete("a", done["id"], "ok")
    board.post_task("lead", "elsewhere", board="other")
    board.close()
    conn = connect_readonly(db)

    assert [b.name for b in snapshot(conn).boards] == ["main", "other"]
    (main,) = snapshot(conn, board="main", hide_done=True).boards
    assert main.tasks == []
    assert all(p["board"] == "main" for p in snapshot(conn, board="main").posts)


def test_reads_pre_multiboard_database_without_changing_it(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    raw = sqlite3.connect(db)
    raw.executescript(LEGACY_SCHEMA)
    raw.execute(
        "INSERT INTO tasks (title, status, created_by, claimed_by, lease_expires, "
        "created_at, updated_at) VALUES ('old', 'claimed', 'x', 'bob', 2e9, 1, 1)"
    )
    raw.commit()
    raw.close()
    before = db.read_bytes()

    snap = snapshot(connect_readonly(db), now=1.9e9)

    assert snap.boards[0].name == "main"
    assert snap.boards[0].tasks[0].claimed_by == "bob"
    assert db.read_bytes() == before


def test_connection_is_read_only(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    Board(db).close()
    conn = connect_readonly(db)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM tasks")


def test_missing_database_is_not_created(tmp_path: Path) -> None:
    db = tmp_path / "nope.db"
    with pytest.raises(FileNotFoundError):
        connect_readonly(db)
    assert not db.exists()


def test_review_status_and_reviewer_are_shown(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db, lease_seconds=300)
    waiting = board.post_task("lead", "awaiting review", needs_review=True)["task"]
    held = board.post_task("lead", "under review", needs_review=True)["task"]
    for t in (held, waiting):
        board.claim("author", t["id"])
        board.complete("author", t["id"], "ok")
    board.claim_next("rev", role="review")
    board.close()

    snap = snapshot(connect_readonly(db))

    (main,) = snap.boards
    by_id = {t.id: t for t in main.tasks}
    assert by_id[held["id"]].status == "review"
    assert by_id[held["id"]].reviewer == "rev"
    assert 0 < (by_id[held["id"]].lease_remaining_s or 0) <= 300
    assert by_id[waiting["id"]].reviewer is None
    assert {a["name"]: a["reviewing"] for a in snap.agents}["rev"] == [held["id"]]
    out = _text(render(snap, str(db)))
    assert "◎ review" in out
    assert "rev reviewing" in out
    assert "needs a reviewer" in out
    assert f"review #{held['id']}" in out
    assert "review 2" in out


def test_paused_board_shows_banner_and_drain_state(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    t = board.post_task("lead", "in flight")["task"]
    board.claim("w1", t["id"])
    board.pause_board("lead", reason="deploy")
    board.close()

    snap = snapshot(connect_readonly(db))
    (main,) = snap.boards
    assert main.paused
    assert main.in_flight == 1
    out = _text(render(snap, str(db)))
    assert "PAUSED" in out
    assert "deploy" in out
    assert "draining, 1 in flight" in out


def test_signal_waits_and_raised_signals_are_shown(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    api = board.post_task("lead", "build api", key="api")["task"]
    docs = board.post_task("lead", "docs", key="docs")["task"]
    waiting = board.post_task("lead", "client", depends_on=["docs:docs-ready"])["task"]
    freed = board.post_task("lead", "cli", depends_on=["api:api-ready"])["task"]
    board.claim("alice", api["id"])
    board.raise_signal("alice", api["id"], "api-ready", "foo() is in")
    board.close()

    snap = snapshot(connect_readonly(db))

    by_id = {t.id: t for t in snap.boards[0].tasks}
    assert by_id[waiting["id"]].blocked_by_signals == [(docs["id"], "docs-ready")]
    assert not by_id[waiting["id"]].ready
    assert by_id[freed["id"]].ready
    assert by_id[api["id"]].signals == ["api-ready"]
    out = _text(render(snap, str(db)))
    assert f"waits on #{docs['id']}:docs-ready" in out
    assert "⚑ api-ready" in out


def test_snapshot_tolerates_db_without_signal_tables(tmp_path: Path) -> None:
    db = tmp_path / "pre-signals.db"
    board = Board(db)
    api = board.post_task("lead", "api", key="api")["task"]
    ui = board.post_task("lead", "ui", depends_on=["api"])["task"]
    board.close()
    raw = sqlite3.connect(db)
    raw.execute("DROP TABLE signal_deps")
    raw.execute("DROP TABLE task_signals")
    raw.commit()
    raw.close()

    snap = snapshot(connect_readonly(db))

    by_id = {t.id: t for t in snap.boards[0].tasks}
    assert by_id[ui["id"]].blocked_by == [api["id"]]
    assert by_id[api["id"]].signals == []
    assert f"waits on #{api['id']}" in _text(render(snap, str(db)))
