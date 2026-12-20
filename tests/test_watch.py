from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from rich.console import Console

from msgboard.board import Board
from msgboard.watch import (
    connect_readonly,
    follow,
    posts_after,
    render,
    render_task,
    snapshot,
    task_thread,
)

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


def _thread_board(db: Path) -> tuple[int, str]:
    board = Board(db, lease_seconds=300)
    long_note = "first line of a long note\n" + " ".join(["word"] * 80) + " TAIL-END"
    t = board.post_task(
        "lead", "build api", body="make the api", needs_review=True, key="api"
    )["task"]
    board.claim("alice", t["id"])
    board.post("alice", long_note, task_id=t["id"])
    board.complete("alice", t["id"], "api done, see PR 7")
    board.claim_next("rev", role="review")
    board.request_changes("rev", t["id"], "please add tests for the error path")
    board.close()
    return t["id"], long_note


def test_task_thread_shows_every_post_in_full(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    task_id, long_note = _thread_board(db)

    thread = task_thread(connect_readonly(db), task_id)

    assert thread is not None
    kinds = [p["kind"] for p in thread.posts]
    assert kinds[0] == "task"
    assert "review_requested" in kinds
    assert kinds[-1] == "changes_requested"
    assert any(p["body"] == long_note for p in thread.posts)
    out = _text(render_task(thread))
    assert "make the api" in out
    assert "TAIL-END" in out
    assert "first line of a long note" in out
    assert "[changes_requested]" in out
    assert "please add tests for the error path" in out
    assert "api done, see PR 7" in out


def test_task_thread_missing_task(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    Board(db).close()
    assert task_thread(connect_readonly(db), 99) is None


def test_task_view_trims_to_newest_posts_that_fit(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    t = board.post_task("lead", "chatty")["task"]
    for i in range(40):
        board.post("w", f"note number {i}", task_id=t["id"])
    board.close()
    thread = task_thread(connect_readonly(db), t["id"])
    assert thread is not None
    console = Console(record=True, width=100, height=30)

    console.print(render_task(thread, console, height=30))
    out = console.export_text()

    assert "note number 39" in out
    assert "note number 0\n" not in out
    assert "earlier posts" in out
    assert len(out.splitlines()) <= 30


def test_posts_after_filters_and_limits(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    board.create_board("other", "lead")
    a = board.post_task("lead", "a")["task"]
    board.post_task("lead", "b", board="other")
    board.post("w", "on a", task_id=a["id"])
    board.close()
    conn = connect_readonly(db)

    everything = posts_after(conn, 0)
    assert [p["id"] for p in everything] == sorted(p["id"] for p in everything)
    assert {p["task_title"] for p in everything} == {"a", "b"}
    assert all(p["board"] == "main" for p in posts_after(conn, 0, board="main"))
    assert [p["body"] for p in posts_after(conn, 0, task_id=a["id"])][-1] == "on a"
    newest = posts_after(conn, 0, limit=1)
    assert len(newest) == 1 and newest[0]["id"] == everything[-1]["id"]
    assert posts_after(conn, everything[-1]["id"]) == []


def test_follow_prints_backlog_then_new_posts_in_full(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    task_id, _ = _thread_board(db)
    conn = connect_readonly(db)
    console = Console(record=True, width=100)

    follow(conn, console, task_id=task_id, interval=0, max_polls=1)
    first = console.export_text()
    writer = Board(db)
    writer.post("alice", "added the tests NEW-POST", task_id=task_id)
    writer.close()
    follow(conn, console, backlog=1, interval=0, max_polls=1)
    second = console.export_text()

    assert "TAIL-END" in first
    assert "please add tests for the error path" in first
    assert "NEW-POST" in second
    assert f"#{task_id} build api" in second
    assert "TAIL-END" not in second


def test_follow_ups_and_questions_render(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    parent = board.post_task("lead", "pr")["task"]
    child = board.post_task("w", "side bug", from_task=parent["id"])["task"]
    board.post("w", "which schema?", parent["id"], kind="question")
    board.close()

    conn = connect_readonly(db)
    out = _text(render(snapshot(conn), str(db)))
    assert f"side bug ↳#{parent['id']}" in out
    assert "[question] which schema?" in out
    thread = task_thread(conn, child["id"])
    assert thread is not None
    assert f"#{parent['id']}" in _text(render_task(thread))


def test_archived_boards_and_their_posts_are_hidden(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    board.create_board("old", "lead")
    board.post_task("lead", "stale work", board="old")
    board.post("lead", "old chatter", board="old")
    board.post_task("lead", "live work")
    board.archive_board("lead", "old")
    board.close()

    conn = connect_readonly(db)
    snap = snapshot(conn)
    assert [b.name for b in snap.boards] == ["main"]
    assert all(p["board"] != "old" for p in snap.posts)
    assert "stale work" not in _text(render(snap, str(db)))
    assert all(p["board"] != "old" for p in posts_after(conn, 0))

    (old,) = snapshot(conn, board="old").boards
    assert [t.title for t in old.tasks] == ["stale work"]
    assert [b.name for b in snapshot(conn, show_archived=True).boards] == [
        "main",
        "old",
    ]


def test_paused_task_shows_who_parked_it_and_why(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    ready = board.post_task("lead", "ready one")["task"]
    parked = board.post_task("lead", "parked one", priority=9)["task"]
    board.pause_task("lead", parked["id"], "region disabled")
    board.close()

    snap = snapshot(connect_readonly(db))
    (main,) = snap.boards
    assert [t.id for t in main.tasks] == [ready["id"], parked["id"]]
    view = main.tasks[1]
    assert view.pause == ("lead", "region disabled")
    assert view.ready is False
    out = _text(render(snap, str(db)))
    assert "paused" in out
    assert "lead: region disabled" in out


def test_task_awaiting_input_shows_the_question(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    board = Board(db)
    t = board.post_task("lead", "asks a person")["task"]
    board.request_input("w", t["id"], "Which region?")
    board.close()

    snap = snapshot(connect_readonly(db))
    (view,) = snap.boards[0].tasks
    assert view.input_request == ("w", "Which region?")
    assert view.ready is False
    out = _text(render(snap, str(db)))
    assert "? input" in out
    assert "w: Which region?" in out
