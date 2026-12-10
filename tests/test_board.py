from __future__ import annotations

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
