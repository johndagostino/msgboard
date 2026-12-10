from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from msgboard.board import Board, BoardError, paths_overlap


class Clock:
    def __init__(self) -> None:
        self.now: float = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def board(tmp_path: Path, clock: Clock) -> Board:
    return Board(tmp_path / "b.db", lease_seconds=60, clock=clock)


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("src/a.rs", "src/a.rs", True),
        ("src", "src/a.rs", True),
        ("./src/", "src/render/x.rs", True),
        ("src/**/*.rs", "src/render/x.rs", True),
        ("src/render/**", "src", True),
        ("src/render/*", "src/other/x.rs", False),
        ("src/a.rs", "src/ab.rs", False),
        (".github/workflows", "github/workflows", False),
    ],
)
def test_paths_overlap(a: str, b: str, expected: bool) -> None:
    assert paths_overlap(a, b) is expected


def test_claim_reports_overlapping_claimed_tasks(board: Board) -> None:
    t1 = board.post_task("planner", "liquid filters", paths=["src/liquid"])["task"]
    t2 = board.post_task("planner", "date filter", paths=["src/liquid/date.rs"])["task"]
    board.claim("alice", t1["id"])

    res = board.claim("bob", t2["id"])

    assert res["overlapping_tasks"][0]["id"] == t1["id"]
    assert res["overlapping_tasks"][0]["claimed_by"] == "alice"


def test_cannot_claim_task_held_by_another_agent(board: Board) -> None:
    t = board.post_task("planner", "x")["task"]
    board.claim("alice", t["id"])
    with pytest.raises(BoardError, match="claimed by alice"):
        board.claim("bob", t["id"])


def test_lease_lapses_without_posts(board: Board, clock: Clock) -> None:
    t = board.post_task("planner", "x")["task"]
    board.claim("alice", t["id"])
    clock.now += 61

    assert board.claim("bob", t["id"])["task"]["claimed_by"] == "bob"
    kinds = [p["kind"] for p in board.get_task(t["id"])["posts"]]
    assert "lapsed" in kinds


def test_posting_keeps_lease_alive(board: Board, clock: Clock) -> None:
    t = board.post_task("planner", "x")["task"]
    board.claim("alice", t["id"])
    for _ in range(3):
        clock.now += 50
        board.post("alice", "still going", task_id=t["id"])

    with pytest.raises(BoardError):
        board.claim("bob", t["id"])


def test_post_by_non_holder_does_not_renew(board: Board, clock: Clock) -> None:
    t = board.post_task("planner", "x")["task"]
    board.claim("alice", t["id"])
    clock.now += 50
    res = board.post("bob", "hey", task_id=t["id"])
    clock.now += 20

    assert "note" in res
    assert board.claim("bob", t["id"])["task"]["claimed_by"] == "bob"


def test_claim_next_skips_tasks_overlapping_others_claims(board: Board) -> None:
    a = board.post_task("p", "a", paths=["src/a"], priority=5)["task"]
    board.post_task("p", "a2", paths=["src/a/x.rs"], priority=4)
    c = board.post_task("p", "c", paths=["src/c"], priority=1)["task"]
    board.claim("alice", a["id"])

    res = board.claim_next("bob")

    assert res is not None
    assert res["task"]["id"] == c["id"]


def test_claim_next_returns_none_when_nothing_open(board: Board) -> None:
    assert board.claim_next("bob") is None


def test_inbox_delivers_others_posts_once(board: Board) -> None:
    board.unread("bob")
    t = board.post_task("alice", "x")["task"]
    board.post("alice", "found a bug in date parsing", task_id=t["id"])
    board.post("bob", "my own post")

    first = [p["body"] for p in board.unread("bob")]
    second = board.unread("bob")

    assert "found a bug in date parsing" in first
    assert "my own post" not in first
    assert second == []


def test_complete_and_release(board: Board) -> None:
    t = board.post_task("p", "x")["task"]
    board.claim("alice", t["id"])
    assert board.release("alice", t["id"], "blocked")["status"] == "open"

    board.claim("bob", t["id"])
    with pytest.raises(BoardError):
        board.complete("alice", t["id"], "done")
    done = board.complete("bob", t["id"], "PR #12")
    assert done["status"] == "done"
    assert done["result"] == "PR #12"
    with pytest.raises(BoardError):
        board.claim("carol", t["id"])


def test_concurrent_claims_have_one_winner(tmp_path: Path) -> None:
    db = tmp_path / "race.db"
    t = Board(db).post_task("p", "contested")["task"]
    winners: list[str] = []
    errors: list[str] = []

    def attempt(name: str) -> None:
        b = Board(db)
        try:
            b.claim(name, t["id"])
            winners.append(name)
        except BoardError as exc:
            errors.append(str(exc))
        finally:
            b.close()

    threads = [threading.Thread(target=attempt, args=(f"a{i}",)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert len(winners) == 1
    assert len(errors) == 7


def test_main_board_exists_and_tasks_default_to_it(board: Board) -> None:
    t = board.post_task("p", "x")["task"]
    post = board.feed()[-1]

    assert t["board"] == "main"
    assert post["board"] == "main"
    assert [b["name"] for b in board.list_boards()] == ["main"]


def test_create_board_and_list_boards_with_counts(board: Board) -> None:
    created = board.create_board("render", "planner", description="renderer work")
    assert created["name"] == "render"
    assert created["description"] == "renderer work"
    assert created["created_by"] == "planner"

    a = board.post_task("p", "a", board="render")["task"]
    board.post_task("p", "b", board="render")
    c = board.post_task("p", "c", board="render")["task"]
    board.post_task("p", "m")
    board.claim("alice", a["id"])
    board.claim("bob", c["id"])
    board.complete("bob", c["id"], "ok")

    boards = {b["name"]: b for b in board.list_boards()}

    assert list(boards) == ["main", "render"]
    assert boards["render"]["description"] == "renderer work"
    assert (
        boards["render"]["open"],
        boards["render"]["claimed"],
        boards["render"]["done"],
        boards["render"]["abandoned"],
    ) == (1, 1, 1, 0)
    assert (boards["main"]["open"], boards["main"]["claimed"]) == (1, 0)


@pytest.mark.parametrize("name", ["", "Main", "-x", "has space", "a/b", "x" * 65])
def test_create_board_rejects_invalid_names(board: Board, name: str) -> None:
    with pytest.raises(BoardError, match="invalid board name"):
        board.create_board(name, "p")


def test_create_board_rejects_duplicates(board: Board) -> None:
    board.create_board("ops", "p")
    with pytest.raises(BoardError, match="already exists"):
        board.create_board("ops", "p")
    with pytest.raises(BoardError, match="already exists"):
        board.create_board("main", "p")


def test_unknown_board_is_an_error_not_created(board: Board) -> None:
    with pytest.raises(BoardError, match="no board named 'nope'"):
        board.post_task("p", "x", board="nope")
    with pytest.raises(BoardError, match="create_board"):
        board.claim_next("alice", board="nope")
    with pytest.raises(BoardError, match="no board named 'nope'"):
        board.post("alice", "hi", board="nope")
    assert [b["name"] for b in board.list_boards()] == ["main"]


def test_list_tasks_by_board_and_all_boards(board: Board) -> None:
    board.create_board("ops", "p")
    board.post_task("p", "main task")
    board.post_task("p", "ops task", board="ops")

    assert [t["title"] for t in board.list_tasks()] == ["main task"]
    assert [t["title"] for t in board.list_tasks(board="ops")] == ["ops task"]
    assert len(board.list_tasks(board=None)) == 2
    assert len(board.list_tasks(board="*")) == 2


def test_overlaps_are_isolated_per_board(board: Board) -> None:
    board.create_board("ops", "p")
    m = board.post_task("p", "main", paths=["src/a"])["task"]
    board.claim("alice", m["id"])

    res = board.post_task("p", "ops", paths=["src/a/x.rs"], board="ops")

    assert res["overlapping_tasks"] == []
    ops_hits = board.check_paths(["src/a"], board="ops")
    assert [h["id"] for h in ops_hits] == [res["task"]["id"]]
    assert [h["id"] for h in board.check_paths(["src/a"])] == [m["id"]]
    claimed = board.claim("bob", res["task"]["id"])
    assert claimed["overlapping_tasks"] == []


def test_claim_next_is_isolated_per_board(board: Board) -> None:
    board.create_board("ops", "p")
    board.post_task("p", "main hi", priority=9)
    o = board.post_task("p", "ops lo", priority=1, board="ops")["task"]

    res = board.claim_next("alice", board="ops")

    assert res is not None
    assert res["task"]["id"] == o["id"]
    assert board.claim_next("bob", board="ops") is None


def test_claim_next_ignores_claims_on_other_boards(board: Board) -> None:
    board.create_board("ops", "p")
    m = board.post_task("p", "main", paths=["src/a"])["task"]
    board.claim("alice", m["id"])
    o = board.post_task("p", "ops", paths=["src/a"], board="ops")["task"]

    res = board.claim_next("bob", board="ops")

    assert res is not None
    assert res["task"]["id"] == o["id"]


def test_task_posts_follow_the_tasks_board(board: Board, clock: Clock) -> None:
    board.create_board("ops", "p")
    t = board.post_task("p", "x", board="ops")["task"]
    board.claim("alice", t["id"])

    res = board.post("alice", "progress", task_id=t["id"], board="main")
    clock.now += 61
    board.list_tasks(board="ops")

    assert res["board"] == "ops"
    posts = board.get_task(t["id"])["posts"]
    assert {p["board"] for p in posts} == {"ops"}
    assert "lapsed" in [p["kind"] for p in posts]
    assert board.feed(board="main") == []


def test_inbox_cursor_is_per_agent_and_board(board: Board) -> None:
    board.create_board("ops", "p")
    board.post("alice", "main news")
    board.post("alice", "ops news", board="ops")

    assert [p["body"] for p in board.unread("bob")] == ["main news"]
    assert board.unread("bob") == []
    # Reading main did not consume bob's ops cursor.
    assert [p["body"] for p in board.unread("bob", board="ops")] == ["ops news"]
    assert board.unread("bob", board="ops") == []

    board.post("alice", "more ops")
    assert [p["body"] for p in board.unread("carol", board="ops")] == ["ops news"]
    assert [p["body"] for p in board.unread("bob")] == ["more ops"]


def test_feed_filters_by_board(board: Board) -> None:
    board.create_board("ops", "p")
    board.post("a", "m")
    board.post("a", "o", board="ops")

    assert [p["body"] for p in board.feed(board="ops")] == ["o"]
    assert [p["body"] for p in board.feed(board="main")] == ["m"]
    assert [p["body"] for p in board.feed()] == ["m", "o"]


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
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER REFERENCES tasks (id),
    author TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'note', body TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE agents (
    name TEXT PRIMARY KEY, last_read_id INTEGER NOT NULL DEFAULT 0,
    last_seen_at REAL NOT NULL
);
INSERT INTO tasks (title, paths, created_by, created_at, updated_at)
    VALUES ('legacy', '["src/a"]', 'p', 1, 1);
INSERT INTO posts (task_id, author, kind, body, created_at)
    VALUES (1, 'p', 'task', 'old post 1', 1), (1, 'p', 'note', 'old post 2', 2);
INSERT INTO agents (name, last_read_id, last_seen_at) VALUES ('bob', 1, 1);
"""


def test_opening_legacy_db_migrates_to_main(tmp_path: Path, clock: Clock) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript(LEGACY_SCHEMA)
    conn.close()

    b = Board(db, clock=clock)

    task = b.get_task(1)
    assert task["task"]["board"] == "main"
    assert {p["board"] for p in task["posts"]} == {"main"}
    assert [x["name"] for x in b.list_boards()] == ["main"]
    assert b.list_boards()[0]["open"] == 1
    assert b.check_paths(["src/a/x"])[0]["id"] == 1
    # bob had read post 1 before the upgrade; only post 2 is new.
    assert [p["body"] for p in b.unread("bob")] == ["old post 2"]
    b.close()

    # Re-opening an already migrated file is a no-op.
    again = Board(db, clock=clock)
    assert again.unread("bob") == []
    assert again.list_tasks()[0]["title"] == "legacy"
    again.close()
