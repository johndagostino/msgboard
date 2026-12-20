from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from msgboard.board import Board, BoardError, paths_overlap

NO_SIGNAL: dict[str, Any] = {"signal": None, "signal_note": None, "raised": None}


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


# ---- dependencies -----------------------------------------------------------


def test_task_keys_are_unique_per_board(board: Board) -> None:
    board.create_board("ops", "lead")
    board.post_task("lead", "a", key="core")
    board.post_task("lead", "a on ops", key="core", board="ops")

    with pytest.raises(BoardError, match="already used"):
        board.post_task("lead", "dup", key="core")


@pytest.mark.parametrize("key", ["Core", "-x", "has space", "a" * 65, ""])
def test_invalid_task_key_is_rejected(board: Board, key: str) -> None:
    with pytest.raises(BoardError, match="invalid task key"):
        board.post_task("lead", "x", key=key)
    assert board.list_tasks() == []


def test_depends_on_by_key_id_and_digit_string(board: Board) -> None:
    a = board.post_task("lead", "a", key="a")["task"]
    b = board.post_task("lead", "b")["task"]
    c = board.post_task("lead", "c")["task"]

    t = board.post_task("lead", "d", depends_on=["a", b["id"], str(c["id"])])["task"]

    assert t["depends_on"] == [a["id"], b["id"], c["id"]]
    assert board.get_task(a["id"])["task"]["dependents"] == [t["id"]]


def test_unknown_or_cross_board_dependency_is_rejected(board: Board) -> None:
    board.create_board("ops", "lead")
    other = board.post_task("lead", "o", key="o", board="ops")["task"]

    with pytest.raises(BoardError, match="no task with key"):
        board.post_task("lead", "x", depends_on=["missing"])
    with pytest.raises(BoardError, match="does not exist"):
        board.post_task("lead", "x", depends_on=[999])
    with pytest.raises(BoardError, match="same board"):
        board.post_task("lead", "x", depends_on=[other["id"]])
    with pytest.raises(BoardError, match="no task with key"):
        board.post_task("lead", "x", depends_on=["o"])
    assert board.list_tasks() == []


def test_blocked_and_ready_fields(board: Board) -> None:
    a = board.post_task("lead", "a", key="a")["task"]
    b = board.post_task("lead", "b", depends_on=["a"])["task"]

    assert a["ready"] is True and a["blocked_by"] == []
    assert b["ready"] is False
    assert b["status"] == "open"
    assert b["blocked_by"] == [
        {"id": a["id"], "key": "a", "title": "a", "status": "open", "signal": None}
    ]
    listed = {t["id"]: t for t in board.list_tasks()}
    assert listed[a["id"]]["dependents"] == [b["id"]]

    board.claim("alice", a["id"])
    board.complete("alice", a["id"], "shipped")

    b_now = board.get_task(b["id"])["task"]
    assert b_now["ready"] is True and b_now["blocked_by"] == []
    claimed = board.get_task(a["id"])["task"]
    assert claimed["ready"] is False


def test_claim_next_skips_blocked_tasks(board: Board) -> None:
    board.post_task("lead", "a", key="a", priority=1)
    blocked = board.post_task("lead", "hi-pri", priority=9, depends_on=["a"])["task"]

    first = board.claim_next("alice")
    assert first is not None and first["task"]["title"] == "a"
    assert board.claim_next("bob") is None

    board.complete("alice", first["task"]["id"], "done")
    nxt = board.claim_next("bob")
    assert nxt is not None and nxt["task"]["id"] == blocked["id"]


def test_claim_refuses_blocked_task_unless_forced(board: Board) -> None:
    a = board.post_task("lead", "a")["task"]
    b = board.post_task("lead", "b")["task"]
    c = board.post_task("lead", "c", depends_on=[a["id"], b["id"]])["task"]

    with pytest.raises(
        BoardError,
        match=rf"task {c['id']} is blocked by #{a['id']}, #{b['id']}; pass force",
    ):
        board.claim("alice", c["id"])

    res = board.claim("alice", c["id"], force=True)
    assert res["task"]["status"] == "claimed"
    claim_post = board.get_task(c["id"])["posts"][-1]
    assert claim_post["kind"] == "claim" and "forced" in claim_post["body"]


def test_claim_response_carries_dependency_results(board: Board) -> None:
    a = board.post_task("lead", "a", key="api")["task"]
    b = board.post_task("lead", "b")["task"]
    c = board.post_task("lead", "c", depends_on=["api", b["id"]])["task"]
    board.claim("alice", a["id"])
    board.complete("alice", a["id"], "API ready: Board.foo()")

    res = board.claim("bob", c["id"], force=True)

    assert res["dependencies"] == [
        {
            "id": a["id"],
            "key": "api",
            "title": "a",
            "status": "done",
            "result": "API ready: Board.foo()",
            **NO_SIGNAL,
        },
        {
            "id": b["id"],
            "key": None,
            "title": "b",
            "status": "open",
            "result": None,
            **NO_SIGNAL,
        },
    ]
    assert board.claim("carol", b["id"])["dependencies"] == []


def test_complete_posts_unblocked_on_dependents(board: Board) -> None:
    a = board.post_task("lead", "a", key="a")["task"]
    b = board.post_task("lead", "b title")["task"]
    only_a = board.post_task("lead", "x", depends_on=["a"])["task"]
    both = board.post_task("lead", "y", depends_on=["a", b["id"]])["task"]
    board.claim("alice", a["id"])

    board.complete("alice", a["id"], "merged")

    ready_post = board.get_task(only_a["id"])["posts"][-1]
    assert ready_post["author"] == "board"
    assert ready_post["kind"] == "unblocked"
    assert ready_post["body"] == f"dependency #{a['id']} (a) done: merged - now ready"
    blocked_post = board.get_task(both["id"])["posts"][-1]
    assert blocked_post["body"] == (
        f"dependency #{a['id']} (a) done: merged - still blocked by #{b['id']}"
    )
    board.claim("alice", b["id"])
    board.complete("alice", b["id"], "ok")
    assert board.get_task(both["id"])["posts"][-1]["body"] == (
        f"dependency #{b['id']} (b title) done: ok - now ready"
    )
    # Dependents hear about it through their inbox too.
    assert any(p["kind"] == "unblocked" for p in board.unread("bob"))


def test_abandon_posts_blocked_and_keeps_dependents_blocked(board: Board) -> None:
    a = board.post_task("lead", "a", key="a")["task"]
    b = board.post_task("lead", "b", depends_on=["a"])["task"]
    board.claim("alice", a["id"])

    board.abandon("alice", a["id"], "wrong approach")

    post = board.get_task(b["id"])["posts"][-1]
    assert post["author"] == "board" and post["kind"] == "blocked"
    assert post["body"] == (
        f"dependency #{a['id']} (a) abandoned: wrong approach - needs a decision"
    )
    task = board.get_task(b["id"])["task"]
    assert task["ready"] is False
    assert task["blocked_by"][0]["status"] == "abandoned"
    assert board.claim_next("bob") is None


def test_release_has_no_dependency_effects(board: Board) -> None:
    a = board.post_task("lead", "a", key="a")["task"]
    b = board.post_task("lead", "b", depends_on=["a"])["task"]
    board.claim("alice", a["id"])
    board.release("alice", a["id"], "later")

    assert [p["kind"] for p in board.get_task(b["id"])["posts"]] == ["task"]


def test_post_plan_with_forward_refs(board: Board) -> None:
    existing = board.post_task("lead", "base", key="base")["task"]

    res = board.post_plan(
        "lead",
        [
            {"title": "cli", "key": "cli", "depends_on": ["core"]},
            {"title": "core", "key": "core", "depends_on": ["base"], "priority": 5},
            {"title": "docs", "depends_on": ["cli", "core"], "paths": ["./README.md"]},
        ],
    )

    cli, core, docs = res["tasks"]
    assert [t["title"] for t in res["tasks"]] == ["cli", "core", "docs"]
    assert core["depends_on"] == [existing["id"]]
    assert core["priority"] == 5
    assert cli["depends_on"] == [core["id"]]
    assert docs["depends_on"] == sorted([cli["id"], core["id"]])
    assert docs["paths"] == ["README.md"]
    assert board.get_task(core["id"])["task"]["dependents"] == sorted(
        [cli["id"], docs["id"]]
    )


def test_post_plan_rejects_cycles_naming_keys(board: Board) -> None:
    with pytest.raises(BoardError, match="cycle") as err:
        board.post_plan(
            "lead",
            [
                {"title": "a", "key": "a", "depends_on": ["b"]},
                {"title": "b", "key": "b", "depends_on": ["c"]},
                {"title": "c", "key": "c", "depends_on": ["a"]},
            ],
        )
    assert all(k in str(err.value) for k in ("a", "b", "c"))
    with pytest.raises(BoardError, match="cycle"):
        board.post_task("lead", "self", key="self", depends_on=["self"])
    assert board.list_tasks() == []


@pytest.mark.parametrize(
    "plan",
    [
        [{"title": "a", "key": "a"}, {"title": "b", "depends_on": ["nope"]}],
        [{"title": "a", "key": "a"}, {"title": "b", "key": "a"}],
        [{"title": "a", "key": "a"}, {"title": "b", "key": "BAD"}],
        [{"title": "a"}, {"body": "no title"}],
        [{"title": "a", "deps": ["x"]}],
        [],
    ],
)
def test_post_plan_is_all_or_nothing(
    board: Board, plan: list[dict[str, object]]
) -> None:
    with pytest.raises(BoardError):
        board.post_plan("lead", plan)  # type: ignore[arg-type]
    assert board.list_tasks() == []
    assert board.feed() == []


def test_opening_pre_deps_db_migrates(tmp_path: Path, clock: Clock) -> None:
    db = tmp_path / "pre_deps.db"
    conn = sqlite3.connect(db)
    conn.executescript(LEGACY_SCHEMA)
    conn.close()
    # Open once with the multiboard-era schema in place but no key/task_deps.
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE tasks ADD COLUMN board TEXT NOT NULL DEFAULT 'main'")
    conn.commit()
    conn.close()

    b = Board(db, clock=clock)
    old = b.get_task(1)["task"]
    assert old["key"] is None and old["depends_on"] == [] and old["ready"] is True
    new = b.post_task("lead", "new", key="new", depends_on=[1])["task"]
    assert new["blocked_by"][0]["id"] == 1
    with pytest.raises(BoardError, match="already used"):
        b.post_task("lead", "dup", key="new")
    b.close()

    again = Board(db, clock=clock)
    assert again.get_task(new["id"])["task"]["depends_on"] == [1]
    again.close()


# ---- wait_for ---------------------------------------------------------------


class FakeSleep:
    """Advances the fake clock instead of sleeping; runs ``on_sleep`` hooks
    (keyed by call number) to simulate other agents acting mid-wait."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.calls: int = 0
        self.slept: float = 0.0
        self.on_sleep: dict[int, Callable[[], object]] = {}

    def __call__(self, seconds: float) -> None:
        self.calls += 1
        self.slept += seconds
        self.clock.now += seconds
        hook = self.on_sleep.get(self.calls)
        if hook is not None:
            hook()


@pytest.fixture
def fake_sleep(clock: Clock) -> FakeSleep:
    return FakeSleep(clock)


@pytest.fixture
def other(tmp_path: Path, clock: Clock, board: Board) -> Board:
    """A second connection to the same DB file, standing in for another
    agent's server process."""
    return Board(tmp_path / "b.db", lease_seconds=60, clock=clock)


def test_wait_for_returns_immediately_when_already_satisfied(
    board: Board, fake_sleep: FakeSleep
) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w1", t["id"])
    board.complete("w1", t["id"], "ok")
    ready = board.post_task("lead", "y")["task"]

    done = board.wait_for("w2", task_id=t["id"], until="done", sleep=fake_sleep)
    assert done["satisfied"] is True
    assert done["task"]["status"] == "done"
    for until in ("ready", "claimable"):
        res = board.wait_for("w2", task_id=ready["id"], until=until, sleep=fake_sleep)
        assert res["satisfied"] is True
    any_ready = board.wait_for("w2", until="any_ready", sleep=fake_sleep)
    assert any_ready["satisfied"] is True
    assert any_ready["task"]["id"] == ready["id"]
    assert fake_sleep.calls == 0


def test_wait_for_done_returns_when_another_connection_completes(
    board: Board, other: Board, fake_sleep: FakeSleep
) -> None:
    t = board.post_task("lead", "x")["task"]
    other.claim("w1", t["id"])
    fake_sleep.on_sleep[3] = lambda: other.complete("w1", t["id"], "landed")

    res = board.wait_for(
        "w2", task_id=t["id"], until="done", poll_s=1, sleep=fake_sleep
    )

    assert res["satisfied"] is True
    assert res["task"]["result"] == "landed"
    assert fake_sleep.calls == 3
    assert res["waited_s"] == 3


def test_wait_for_ready_when_dependency_lands(
    board: Board, other: Board, fake_sleep: FakeSleep
) -> None:
    core = board.post_task("lead", "core", key="core")["task"]
    dep = board.post_task("lead", "server", depends_on=["core"])["task"]
    other.claim("w1", core["id"])
    fake_sleep.on_sleep[2] = lambda: other.complete("w1", core["id"], "ok")

    res = board.wait_for("w2", task_id=dep["id"], until="ready", sleep=fake_sleep)

    assert res["satisfied"] is True
    assert res["task"]["ready"] is True
    assert fake_sleep.calls == 2


def test_wait_for_claimable_when_lease_lapses(
    board: Board, clock: Clock, fake_sleep: FakeSleep
) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w1", t["id"])

    res = board.wait_for(
        "w2", task_id=t["id"], until="claimable", poll_s=10, sleep=fake_sleep
    )

    assert res["satisfied"] is True
    assert res["task"]["status"] == "open"
    assert 60 <= res["waited_s"] <= 70


def test_wait_for_any_ready_when_board_gets_a_ready_task(
    board: Board, other: Board, fake_sleep: FakeSleep
) -> None:
    board.create_board("ui", "lead")
    fake_sleep.on_sleep[2] = lambda: other.post_task("lead", "button", board="ui")

    res = board.wait_for("w2", board="ui", until="any_ready", sleep=fake_sleep)

    assert res["satisfied"] is True
    assert res["task"]["title"] == "button"


def test_wait_for_any_ready_ignores_tasks_overlapping_others_claims(
    board: Board, fake_sleep: FakeSleep
) -> None:
    held = board.post_task("lead", "a", paths=["src/a"])["task"]
    board.post_task("lead", "b", paths=["src/a/x.py"])
    board.claim("w1", held["id"])

    res = board.wait_for("w2", until="any_ready", timeout_s=2, sleep=fake_sleep)

    assert res["satisfied"] is False


def test_wait_for_changed_on_task_and_board(
    board: Board, other: Board, fake_sleep: FakeSleep
) -> None:
    t = board.post_task("lead", "x")["task"]
    fake_sleep.on_sleep[2] = lambda: other.post("lead", "news", task_id=t["id"])

    res = board.wait_for("w2", task_id=t["id"], until="changed", sleep=fake_sleep)
    assert res["satisfied"] is True
    assert fake_sleep.calls == 2

    fake_sleep.on_sleep[4] = lambda: other.post("lead", "board news")
    res = board.wait_for("w2", until="changed", sleep=fake_sleep)
    assert res["satisfied"] is True
    assert res["task"] is None
    assert fake_sleep.calls == 4


def test_wait_for_times_out_cleanly(board: Board, fake_sleep: FakeSleep) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w1", t["id"])
    board.post("w1", "still going", task_id=t["id"])

    res = board.wait_for(
        "w2", task_id=t["id"], until="done", timeout_s=5, poll_s=2, sleep=fake_sleep
    )

    assert res["satisfied"] is False
    assert res["waited_s"] == 5
    assert res["task"]["status"] == "claimed"
    assert "timed out" in res["note"]
    # Never sleeps past the deadline: 2 + 2 + 1.
    assert fake_sleep.slept == 5


def test_wait_for_timeout_is_capped(board: Board, fake_sleep: FakeSleep) -> None:
    # The waiter holds the task: its own renewals keep the lease alive, and a
    # poll_s longer than the lease does not let it lapse.
    t = board.post_task("lead", "x")["task"]
    board.claim("w2", t["id"])
    res = board.wait_for(
        "w2",
        task_id=t["id"],
        until="changed",
        timeout_s=10_000,
        poll_s=100,
        sleep=fake_sleep,
    )
    assert res["satisfied"] is False
    assert res["waited_s"] == 600
    assert res["task"]["claimed_by"] == "w2"


def test_wait_for_stops_early_when_state_is_unreachable(
    board: Board, fake_sleep: FakeSleep
) -> None:
    t = board.post_task("lead", "x")["task"]
    board.abandon("lead", t["id"], "obsolete")

    res = board.wait_for("w2", task_id=t["id"], until="done", sleep=fake_sleep)

    assert res["satisfied"] is False
    assert "abandoned" in res["note"]
    assert fake_sleep.calls == 0


def test_wait_for_renews_the_waiters_leases(
    board: Board, other: Board, clock: Clock, fake_sleep: FakeSleep
) -> None:
    # The waiter holds one task on each board and waits ~2.5 leases long.
    board.create_board("ui", "lead")
    mine = board.post_task("lead", "mine")["task"]
    mine_ui = board.post_task("lead", "mine ui", board="ui")["task"]
    upstream = board.post_task("lead", "upstream")["task"]
    board.claim("w2", mine["id"])
    board.claim("w2", mine_ui["id"])
    other.claim("w1", upstream["id"])
    finish_at = 15  # sleeps of 10s each: 150s in all, leases are 60s
    for n in range(1, finish_at):
        fake_sleep.on_sleep[n] = lambda: other.heartbeat("w1", upstream["id"])
    fake_sleep.on_sleep[finish_at] = lambda: other.complete("w1", upstream["id"], "ok")
    before = board.get_task(mine["id"])["task"]["updated_at"]

    res = board.wait_for(
        "w2",
        task_id=upstream["id"],
        until="done",
        timeout_s=300,
        poll_s=10,
        sleep=fake_sleep,
    )

    assert res["satisfied"] is True
    assert res["waited_s"] == 150
    for task_id in (mine["id"], mine_ui["id"]):
        task = board.get_task(task_id)["task"]
        assert task["status"] == "claimed"
        assert task["claimed_by"] == "w2"
        # Renewed on return, so a full lease is left.
        assert task["lease_remaining_s"] == 60
    # Renewal moves the lease, not updated_at.
    assert board.get_task(mine["id"])["task"]["updated_at"] == before


def test_wait_for_changed_ignores_the_waiters_own_renewals(
    board: Board, fake_sleep: FakeSleep
) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w2", t["id"])

    res = board.wait_for(
        "w2",
        task_id=t["id"],
        until="changed",
        timeout_s=100,
        poll_s=10,
        sleep=fake_sleep,
    )

    assert res["satisfied"] is False
    assert res["task"]["claimed_by"] == "w2"


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"task_id": 1, "until": "any_ready"}, "task wait"),
        ({"until": "done"}, "board wait"),
        ({"task_id": 1, "until": "soon"}, "invalid until"),
        ({"task_id": 999}, "does not exist"),
        ({"board": "nope", "until": "changed"}, "no board"),
    ],
)
def test_wait_for_rejects_bad_arguments(
    board: Board, fake_sleep: FakeSleep, kwargs: dict[str, object], match: str
) -> None:
    board.post_task("lead", "x")
    with pytest.raises(BoardError, match=match):
        board.wait_for("w2", sleep=fake_sleep, **kwargs)  # type: ignore[arg-type]


# ---- review stage -----------------------------------------------------------


def _reviewed_pair(board: Board) -> tuple[dict[str, Any], dict[str, Any]]:
    """A needs_review task "core" (claimed by author) and a dependent."""
    core = board.post_task("lead", "core", key="core", needs_review=True)["task"]
    dep = board.post_task("lead", "server", depends_on=["core"])["task"]
    board.claim("author", core["id"])
    return core, dep


def test_needs_review_task_goes_to_review_on_complete(board: Board) -> None:
    core, dep = _reviewed_pair(board)
    assert core["needs_review"] is True
    assert dep["needs_review"] is False

    res = board.complete("author", core["id"], "API in place")

    assert res["status"] == "review"
    assert res["result"] == "API in place"
    assert res["claimed_by"] == "author"
    assert res["lease_expires"] is None
    assert res["reviewer"] is None
    posts = board.get_task(core["id"])["posts"]
    assert posts[-1]["kind"] == "review_requested"
    assert posts[-1]["body"] == "API in place"
    # Dependents stay blocked and hear nothing yet.
    after = board.get_task(dep["id"])
    assert after["task"]["ready"] is False
    assert after["task"]["blocked_by"][0]["status"] == "review"
    assert not [p for p in after["posts"] if p["kind"] == "unblocked"]
    assert board.claim_next("worker") is None
    assert board.list_boards()[0]["review"] == 1
    with pytest.raises(BoardError, match="awaiting review"):
        board.complete("author", core["id"], "again")
    with pytest.raises(BoardError, match="awaiting review"):
        board.claim("worker", core["id"])


def test_claim_next_review_never_hands_out_own_work(board: Board, clock: Clock) -> None:
    core, _ = _reviewed_pair(board)
    board.complete("author", core["id"], "ok")
    clock.now += 5
    other = board.post_task("lead", "other", needs_review=True)["task"]
    board.claim("w2", other["id"])
    board.complete("w2", other["id"], "ok")

    assert board.claim_next("author", role="review")["task"]["id"] == other["id"]
    # The only task left in the queue is author's own.
    assert board.claim_next("author", role="review") is None

    got = board.claim_next("rev", role="review")
    assert got is not None
    assert got["role"] == "review"
    assert got["task"]["id"] == core["id"]
    assert got["task"]["reviewer"] == "rev"
    assert got["task"]["claimed_by"] == "author"
    assert got["task"]["lease_remaining_s"] == 60
    assert board.claim_next("rev2", role="review") is None
    assert {a["name"]: a["reviewing"] for a in board.agents()}["rev"] == [core["id"]]


def test_review_queue_is_oldest_first(board: Board, clock: Clock) -> None:
    ids: list[int] = []
    for title in ("first", "second"):
        t = board.post_task("lead", title, needs_review=True)["task"]
        ids.append(t["id"])
    board.claim("a", ids[1])
    board.complete("a", ids[1], "ok")
    clock.now += 1
    board.claim("a", ids[0])
    board.complete("a", ids[0], "ok")

    assert board.claim_next("rev", role="review")["task"]["id"] == ids[1]


def test_review_lease_lapses_back_to_queue_and_renews(
    board: Board, clock: Clock
) -> None:
    core, _ = _reviewed_pair(board)
    board.complete("author", core["id"], "ok")
    board.claim_next("rev", role="review")
    clock.now += 50
    board.post("rev", "reading", task_id=core["id"])
    clock.now += 50
    board.heartbeat("rev", core["id"])
    clock.now += 50
    assert board.get_task(core["id"])["task"]["reviewer"] == "rev"

    clock.now += 61
    task = board.get_task(core["id"])
    assert task["task"]["status"] == "review"
    assert task["task"]["reviewer"] is None
    assert task["posts"][-1]["kind"] == "lapsed"
    with pytest.raises(BoardError, match="reviewed by nobody"):
        board.approve("rev", core["id"])
    assert board.claim_next("rev2", role="review")["task"]["id"] == core["id"]


def test_reviewer_can_release_a_review(board: Board) -> None:
    core, _ = _reviewed_pair(board)
    board.complete("author", core["id"], "ok")
    board.claim_next("rev", role="review")

    released = board.release("rev", core["id"], "out of my depth")

    assert released["status"] == "review"
    assert released["reviewer"] is None
    assert released["claimed_by"] == "author"
    assert board.claim_next("rev2", role="review")["task"]["id"] == core["id"]


def test_approve_marks_done_and_unblocks_dependents(board: Board) -> None:
    core, dep = _reviewed_pair(board)
    board.complete("author", core["id"], "API in place")
    with pytest.raises(BoardError, match="reviewed by nobody"):
        board.approve("rev", core["id"])
    board.claim_next("rev", role="review")
    for wrong in ("author", "someone"):
        with pytest.raises(BoardError, match="being reviewed by rev"):
            board.approve(wrong, core["id"])

    done = board.approve("rev", core["id"], "looks good")

    assert done["status"] == "done"
    assert done["reviewed_by"] == "rev"
    assert done["reviewer"] is None
    assert done["claimed_by"] == "author"
    assert done["result"] == "API in place"
    assert board.get_task(core["id"])["posts"][-1]["kind"] == "approved"
    unblocked = [
        p for p in board.get_task(dep["id"])["posts"] if p["kind"] == "unblocked"
    ]
    assert len(unblocked) == 1
    assert "API in place" in unblocked[0]["body"]
    assert "approved by rev" in unblocked[0]["body"]
    assert "now ready" in unblocked[0]["body"]
    assert board.get_task(dep["id"])["task"]["ready"] is True
    with pytest.raises(BoardError, match="not in review"):
        board.approve("rev", core["id"])


def test_request_changes_reopens_with_notes_for_author(board: Board) -> None:
    core, dep = _reviewed_pair(board)
    board.complete("author", core["id"], "first try")
    board.claim_next("rev", role="review")
    board.unread("author")
    with pytest.raises(BoardError, match="notes"):
        board.request_changes("rev", core["id"], "  ")
    with pytest.raises(BoardError, match="being reviewed by rev"):
        board.request_changes("author", core["id"], "lgtm")

    reopened = board.request_changes("rev", core["id"], "missing tests")

    assert reopened["status"] == "open"
    assert reopened["claimed_by"] is None
    assert reopened["reviewer"] is None
    assert reopened["ready"] is True
    inbox = board.unread("author")
    assert inbox[-1]["kind"] == "changes_requested"
    assert "missing tests" in inbox[-1]["body"]
    assert "author" in inbox[-1]["body"]
    assert board.get_task(dep["id"])["task"]["ready"] is False

    # Back through the loop: rework goes to review again, not straight to done.
    assert board.claim_next("author")["task"]["id"] == core["id"]
    again = board.complete("author", core["id"], "with tests")
    assert again["status"] == "review"


def test_tasks_without_needs_review_complete_straight_to_done(board: Board) -> None:
    t = board.post_task("lead", "plain", key="plain")["task"]
    dep = board.post_task("lead", "next", depends_on=["plain"])["task"]
    board.claim("w", t["id"])

    done = board.complete("w", t["id"], "ok")

    assert done["status"] == "done"
    assert done["needs_review"] is False
    assert done["reviewed_by"] is None
    assert board.get_task(dep["id"])["task"]["ready"] is True
    assert board.claim_next("rev", role="review") is None


def test_post_plan_accepts_needs_review(board: Board) -> None:
    planned = board.post_plan(
        "lead",
        [{"title": "a", "needs_review": True}, {"title": "b"}],
    )["tasks"]
    assert [t["needs_review"] for t in planned] == [True, False]


def test_invalid_claim_role_is_rejected(board: Board) -> None:
    with pytest.raises(BoardError, match="invalid role"):
        board.claim_next("w", role="boss")


def test_wait_for_done_waits_through_review(
    board: Board, other: Board, fake_sleep: FakeSleep
) -> None:
    core, _ = _reviewed_pair(board)
    board.complete("author", core["id"], "ok")
    other.claim_next("rev", role="review")
    fake_sleep.on_sleep[2] = lambda: other.approve("rev", core["id"])

    res = board.wait_for("w", task_id=core["id"], until="done", sleep=fake_sleep)

    assert res["satisfied"] is True
    assert res["task"]["reviewed_by"] == "rev"


def test_waiting_reviewer_keeps_its_review_lease(
    board: Board, fake_sleep: FakeSleep
) -> None:
    core, _ = _reviewed_pair(board)
    board.complete("author", core["id"], "ok")
    board.claim_next("rev", role="review")
    other = board.post_task("lead", "other")["task"]

    board.wait_for(
        "rev",
        task_id=other["id"],
        until="done",
        timeout_s=200,
        poll_s=10,
        sleep=fake_sleep,
    )

    assert board.get_task(core["id"])["task"]["reviewer"] == "rev"


PRE_REVIEW_SCHEMA: str = """
CREATE TABLE tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    specs         TEXT NOT NULL DEFAULT '[]',
    paths         TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'claimed', 'done', 'abandoned')),
    priority      INTEGER NOT NULL DEFAULT 0,
    board         TEXT NOT NULL DEFAULT 'main',
    key           TEXT,
    created_by    TEXT NOT NULL,
    claimed_by    TEXT,
    lease_expires REAL,
    result        TEXT,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE INDEX tasks_status ON tasks (status);
CREATE TABLE posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER REFERENCES tasks (id),
    author TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'note', body TEXT NOT NULL,
    board TEXT NOT NULL DEFAULT 'main', created_at REAL NOT NULL
);
CREATE TABLE agents (
    name TEXT PRIMARY KEY, last_read_id INTEGER NOT NULL DEFAULT 0,
    last_seen_at REAL NOT NULL
);
CREATE TABLE boards (
    name TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE cursors (
    agent TEXT NOT NULL, board TEXT NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (agent, board)
);
CREATE TABLE task_deps (
    task_id INTEGER NOT NULL REFERENCES tasks (id),
    depends_on_id INTEGER NOT NULL REFERENCES tasks (id),
    PRIMARY KEY (task_id, depends_on_id)
);
CREATE INDEX tasks_board_status ON tasks (board, status);
CREATE UNIQUE INDEX tasks_board_key ON tasks (board, key) WHERE key IS NOT NULL;
INSERT INTO boards VALUES ('main', '', 'board', 1), ('ui', 'front', 'lead', 1);
INSERT INTO tasks (id, title, paths, status, board, key, created_by, claimed_by,
                   lease_expires, result, created_at, updated_at) VALUES
    (3, 'core', '["src/core"]', 'done', 'main', 'core', 'lead', 'w1', NULL,
     'landed', 1, 2),
    (7, 'server', '["src/server"]', 'claimed', 'main', NULL, 'lead', 'w2',
     9999999999, NULL, 1, 2),
    (9, 'button', '[]', 'open', 'ui', 'button', 'lead', NULL, NULL, NULL, 1, 1);
INSERT INTO task_deps VALUES (7, 3);
INSERT INTO posts (task_id, author, kind, body, board, created_at) VALUES
    (3, 'lead', 'task', 'posted task: core', 'main', 1),
    (7, 'w2', 'claim', 'w2 claimed task', 'main', 2);
"""


def test_opening_pre_review_db_rebuilds_tasks_table(
    tmp_path: Path, clock: Clock
) -> None:
    db = tmp_path / "pre_review.db"
    raw = sqlite3.connect(db)
    raw.executescript(PRE_REVIEW_SCHEMA)
    raw.close()

    b = Board(db, clock=clock)

    tasks = {t["id"]: t for t in b.list_tasks(board="*")}
    assert set(tasks) == {3, 7, 9}
    assert tasks[3]["result"] == "landed" and tasks[3]["key"] == "core"
    assert tasks[7]["claimed_by"] == "w2" and tasks[7]["depends_on"] == [3]
    assert tasks[9]["board"] == "ui"
    assert all(t["needs_review"] is False for t in tasks.values())
    assert [p["body"] for p in b.get_task(7)["posts"]] == ["w2 claimed task"]
    indexes = {
        r[0]
        for r in b._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' "
            "AND tbl_name = 'tasks' AND sql IS NOT NULL"
        )
    }
    assert indexes == {"tasks_status", "tasks_board_status", "tasks_board_key"}
    assert b._conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert b._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(BoardError, match="already used"):
        b.post_task("lead", "dup", key="core")
    # 'review' now passes the status CHECK; new ids continue past the old max.
    new = b.post_task("lead", "reviewed", needs_review=True)["task"]
    assert new["id"] > 9
    b.claim("w3", new["id"])
    assert b.complete("w3", new["id"], "ok")["status"] == "review"
    b.close()

    again = Board(db, clock=clock)
    assert again.get_task(new["id"])["task"]["status"] == "review"
    assert len(again.list_tasks(board="*")) == 4
    again.close()


# ---- pause / drain ---------------------------------------------------------


def test_pause_stops_new_claims_but_in_flight_work_finishes(board: Board) -> None:
    held = board.post_task("lead", "in flight")["task"]
    waiting = board.post_task("lead", "queued")["task"]
    board.claim("w1", held["id"])

    (state,) = board.pause_board("lead", "main", reason="release freeze")

    assert state["paused"] is True
    assert state["in_flight"] == 1
    assert board.claim_next("w2") is None
    with pytest.raises(BoardError, match="paused by lead: release freeze"):
        board.claim("w2", waiting["id"])
    board.heartbeat("w1", held["id"])
    board.post("w1", "almost there", task_id=held["id"])
    board.claim("w1", held["id"])  # re-claiming what you hold is allowed
    assert board.complete("w1", held["id"], "landed")["status"] == "done"
    assert board.board_state("main")["in_flight"] == 0


def test_pause_blocks_review_claims_but_not_approval(board: Board) -> None:
    a = board.post_task("lead", "a", needs_review=True)["task"]
    b = board.post_task("lead", "b", needs_review=True)["task"]
    for t in (a, b):
        board.claim("author", t["id"])
        board.complete("author", t["id"], "done")
    board.claim_next("rev", role="review")

    board.pause_board("lead")

    assert board.claim_next("rev2", role="review") is None
    assert board.approve("rev", a["id"])["status"] == "done"


def test_pause_posts_notice_and_resume_reopens(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.unread("w1")

    board.pause_board("lead", reason="hotfix")
    board.pause_board("lead", reason="again")  # already paused: no second notice
    notices = [p for p in board.unread("w1") if p["kind"] == "paused"]
    assert len(notices) == 1
    assert "hotfix" in notices[0]["body"]
    assert notices[0]["task_id"] is None

    (state,) = board.resume_board("lead")
    assert state["paused"] is False
    assert [p["kind"] for p in board.unread("w1")] == ["resumed"]
    assert board.claim_next("w1")["task"]["id"] == t["id"]  # type: ignore[index]


def test_pause_is_per_board_and_star_pauses_all(board: Board) -> None:
    board.create_board("ui", "lead")
    ui = board.post_task("lead", "button", board="ui")["task"]

    board.pause_board("lead", "main")
    assert board.claim_next("w1", board="ui")["task"]["id"] == ui["id"]  # type: ignore[index]

    board.post_task("lead", "form", board="ui")
    states = board.pause_board("lead", "*")
    assert {s["name"]: s["paused"] for s in states} == {"main": True, "ui": True}
    assert board.claim_next("w2", board="ui") is None
    listed = {b["name"]: b for b in board.list_boards()}
    assert listed["ui"]["paused"] is True
    assert listed["ui"]["pause_reason"] == ""
    assert listed["ui"]["in_flight"] == 1

    board.resume_board("lead", "*")
    assert not any(b["paused"] for b in board.list_boards())
    with pytest.raises(BoardError, match="no board named"):
        board.pause_board("lead", "nope")


def test_wait_for_work_returns_early_when_board_paused(
    board: Board, fake_sleep: FakeSleep
) -> None:
    dep = board.post_task("lead", "dep", key="dep")["task"]
    blocked = board.post_task("lead", "later", depends_on=["dep"])["task"]
    board.claim("w1", dep["id"])
    fake_sleep.on_sleep[2] = lambda: board.pause_board("lead", reason="stop")

    res = board.wait_for("w2", until="any_ready", poll_s=1, sleep=fake_sleep)
    assert res["satisfied"] is False
    assert res["paused"] is True
    assert "paused by lead: stop" in res["note"]
    assert fake_sleep.calls == 2

    ready = board.wait_for(
        "w2", task_id=blocked["id"], until="ready", poll_s=1, sleep=fake_sleep
    )
    assert ready["satisfied"] is False
    assert ready["paused"] is True


def test_wait_for_drained(board: Board, other: Board, fake_sleep: FakeSleep) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w1", t["id"])
    board.pause_board("lead")
    fake_sleep.on_sleep[3] = lambda: other.complete("w1", t["id"], "ok")

    res = board.wait_for("lead", until="drained", poll_s=1, sleep=fake_sleep)

    assert res["satisfied"] is True
    assert res["paused"] is True
    assert fake_sleep.calls == 3
    idle = board.wait_for("lead", until="drained", sleep=fake_sleep)
    assert idle["satisfied"] is True


def test_pause_columns_migrate_onto_existing_db(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE boards (name TEXT PRIMARY KEY, description TEXT NOT NULL "
        "DEFAULT '', created_by TEXT NOT NULL, created_at REAL NOT NULL)"
    )
    raw.execute("INSERT INTO boards VALUES ('main', 'kept', 'x', 1)")
    raw.commit()
    raw.close()

    b = Board(db)
    Board(db).close()

    (state,) = b.pause_board("lead")
    assert state["paused"] is True
    assert b.list_boards()[0]["description"] == "kept"
    assert b.list_boards()[0]["instructions"] == ""


def test_claim_response_carries_review_notes_even_after_inbox_read_them(
    board: Board,
) -> None:
    t = board.post_task("lead", "x", needs_review=True)["task"]
    fresh = board.claim("author", t["id"])
    assert fresh["review_notes"] == []
    board.complete("author", t["id"], "v1")
    board.claim_next("rev", role="review")
    board.request_changes("rev", t["id"], "add a trailing newline")
    board.unread("author")  # the inbox delivers (and consumes) the notes post

    again = board.claim("author", t["id"])

    (note,) = again["review_notes"]
    assert note["reviewer"] == "rev"
    assert "add a trailing newline" in note["notes"]
    board.complete("author", t["id"], "v2")
    second_review = board.claim_next("rev", role="review")
    assert second_review is not None
    assert len(second_review["review_notes"]) == 1


# ---- ready signals ----------------------------------------------------------


def _posts(board: Board, task_id: int, kind: str) -> list[str]:
    return [p["body"] for p in board.get_task(task_id)["posts"] if p["kind"] == kind]


def test_raise_signal_records_posts_and_is_idempotent(board: Board) -> None:
    t = board.post_task("lead", "api", key="api")["task"]
    board.claim("alice", t["id"])

    first = board.raise_signal("alice", t["id"], "api-ready", "Board.foo() exists")

    assert first["already_raised"] is False
    assert first["signal"]["name"] == "api-ready"
    assert first["signal"]["note"] == "Board.foo() exists"
    assert first["signal"]["raised_by"] == "alice"
    (sig,) = first["task"]["signals"]
    assert sig["name"] == "api-ready" and sig["raised_by"] == "alice"
    assert _posts(board, t["id"], "signal") == [
        "signal api-ready raised: Board.foo() exists"
    ]

    again = board.raise_signal("alice", t["id"], "api-ready", "different note")

    assert again["already_raised"] is True
    assert again["signal"]["note"] == "Board.foo() exists"
    assert len(_posts(board, t["id"], "signal")) == 1


def test_raise_signal_refused_for_non_holder_and_bad_name(board: Board) -> None:
    t = board.post_task("lead", "api")["task"]
    with pytest.raises(BoardError, match="do not hold"):
        board.raise_signal("alice", t["id"], "api-ready")
    board.claim("alice", t["id"])
    with pytest.raises(BoardError, match="do not hold"):
        board.raise_signal("bob", t["id"], "api-ready")
    with pytest.raises(BoardError, match="invalid signal name"):
        board.raise_signal("alice", t["id"], "API Ready")
    assert board.get_task(t["id"])["task"]["signals"] == []


def test_raise_signal_allowed_for_author_while_in_review(board: Board) -> None:
    t = board.post_task("lead", "api", needs_review=True)["task"]
    board.claim("alice", t["id"])
    board.complete("alice", t["id"], "v1")
    board.claim_next("rev", role="review")

    res = board.raise_signal("alice", t["id"], "docs-ready")

    assert res["already_raised"] is False
    with pytest.raises(BoardError):
        board.raise_signal("rev", t["id"], "other")


def test_signal_dep_refs_in_post_task_and_post_plan(board: Board) -> None:
    api = board.post_task("lead", "api", key="api")["task"]
    by_key = board.post_task("lead", "k", depends_on=["api:api-ready"])["task"]
    by_id = board.post_task("lead", "i", depends_on=[f"{api['id']}:api-ready"])["task"]

    for t in (by_key, by_id):
        assert t["depends_on"] == []
        assert t["signal_deps"] == [
            {"id": api["id"], "key": "api", "signal": "api-ready", "satisfied": False}
        ]
        assert t["blocked_by"][0]["signal"] == "api-ready"
        assert t["ready"] is False
    assert board.get_task(api["id"])["task"]["dependents"] == [
        by_key["id"],
        by_id["id"],
    ]

    plan = board.post_plan(
        "lead",
        [
            {"title": "client", "depends_on": ["core:schema-ready", "api"]},
            {"title": "core", "key": "core"},
        ],
    )["tasks"]
    client, core = plan
    assert client["depends_on"] == [api["id"]]
    assert client["signal_deps"][0]["id"] == core["id"]
    assert client["signal_deps"][0]["signal"] == "schema-ready"


@pytest.mark.parametrize("ref", ["nope:api-ready", "999:api-ready", "api:Bad!", ":x"])
def test_signal_dep_bad_refs_rejected(board: Board, ref: str) -> None:
    board.post_task("lead", "api", key="api")
    with pytest.raises(BoardError):
        board.post_task("lead", "x", depends_on=[ref])
    assert len(board.list_tasks()) == 1


def test_cycle_detection_covers_signal_deps(board: Board) -> None:
    with pytest.raises(BoardError, match="cycle"):
        board.post_plan(
            "lead",
            [
                {"title": "a", "key": "a", "depends_on": ["b:ready"]},
                {"title": "b", "key": "b", "depends_on": ["a"]},
            ],
        )
    with pytest.raises(BoardError, match="cycle"):
        board.post_task("lead", "self", key="self", depends_on=["self:x"])
    assert board.list_tasks() == []


def test_signal_dep_satisfied_by_signal_or_done_not_abandon(board: Board) -> None:
    a = board.post_task("lead", "a", key="a")["task"]
    b = board.post_task("lead", "b", key="b")["task"]
    c = board.post_task("lead", "c", key="c")["task"]
    on_a = board.post_task("lead", "on-a", depends_on=["a:ready"])["task"]
    on_b = board.post_task("lead", "on-b", depends_on=["b:ready"])["task"]
    on_c = board.post_task("lead", "on-c", depends_on=["c:ready"])["task"]

    board.claim("w", a["id"])
    board.raise_signal("w", a["id"], "ready")
    board.claim("w", b["id"])
    board.complete("w", b["id"], "done without signalling")
    board.claim("w", c["id"])
    board.abandon("w", c["id"], "gave up")

    got = {t["id"]: t for t in board.list_tasks()}
    assert got[on_a["id"]]["ready"] is True
    assert got[on_a["id"]]["signal_deps"][0]["satisfied"] is True
    assert got[on_b["id"]]["ready"] is True
    assert got[on_c["id"]]["ready"] is False
    assert got[on_c["id"]]["blocked_by"][0]["signal"] == "ready"
    assert _posts(board, on_c["id"], "blocked")


def test_raise_signal_posts_unblocked_and_claim_next_hands_out(board: Board) -> None:
    api = board.post_task("lead", "api", key="api")["task"]
    other = board.post_task("lead", "other", key="other")["task"]
    ready = board.post_task("lead", "r", depends_on=["api:api-ready"])["task"]
    still = board.post_task(
        "lead", "s", depends_on=["api:api-ready", "other"], priority=-1
    )["task"]
    board.claim("alice", api["id"])
    board.claim("bob", other["id"])

    board.raise_signal("alice", api["id"], "api-ready", "foo() landed")

    head = f"dependency #{api['id']} (api) signal 'api-ready' raised: foo() landed"
    assert _posts(board, ready["id"], "unblocked") == [f"{head} - now ready"]
    assert _posts(board, still["id"], "unblocked") == [
        f"{head} - still blocked by #{other['id']}"
    ]
    nxt = board.claim_next("carol")
    assert nxt is not None and nxt["task"]["id"] == ready["id"]


def test_complete_notifies_signal_dependents_once(board: Board) -> None:
    api = board.post_task("lead", "api", key="api")["task"]
    both = board.post_task("lead", "b", depends_on=["api", "api:api-ready"])["task"]
    sig_only = board.post_task("lead", "s", depends_on=["api:api-ready"])["task"]
    board.claim("alice", api["id"])

    board.complete("alice", api["id"], "shipped")

    assert len(_posts(board, both["id"], "unblocked")) == 1
    assert _posts(board, sig_only["id"], "unblocked") == [
        f"dependency #{api['id']} (api) done: shipped - now ready"
    ]


def test_approve_notifies_signal_dependents(board: Board) -> None:
    api = board.post_task("lead", "api", key="api", needs_review=True)["task"]
    dep = board.post_task("lead", "d", depends_on=["api:api-ready"])["task"]
    board.claim("alice", api["id"])
    board.complete("alice", api["id"], "v1")
    assert board.get_task(dep["id"])["task"]["ready"] is False
    board.claim_next("rev", role="review")

    board.approve("rev", api["id"])

    (body,) = _posts(board, dep["id"], "unblocked")
    assert body.endswith(" - now ready")
    assert board.get_task(dep["id"])["task"]["ready"] is True


def test_claim_response_dependencies_include_signal_deps(board: Board) -> None:
    api = board.post_task("lead", "api", key="api")["task"]
    docs = board.post_task("lead", "docs", key="docs")["task"]
    dep = board.post_task("lead", "d", depends_on=["api:api-ready", "docs:docs-ready"])[
        "task"
    ]
    board.claim("alice", api["id"])
    board.raise_signal("alice", api["id"], "api-ready", "use Board.foo()")

    res = board.claim("bob", dep["id"], force=True)

    assert res["dependencies"] == [
        {
            "id": api["id"],
            "key": "api",
            "title": "api",
            "status": "claimed",
            "result": None,
            "signal": "api-ready",
            "signal_note": "use Board.foo()",
            "raised": True,
        },
        {
            "id": docs["id"],
            "key": "docs",
            "title": "docs",
            "status": "open",
            "result": None,
            "signal": "docs-ready",
            "signal_note": None,
            "raised": False,
        },
    ]
    assert res["task"]["signal_deps"] == [
        {"id": api["id"], "key": "api", "signal": "api-ready", "satisfied": True},
        {"id": docs["id"], "key": "docs", "signal": "docs-ready", "satisfied": False},
    ]


def test_wait_for_signal(board: Board, other: Board, fake_sleep: FakeSleep) -> None:
    t = board.post_task("lead", "api")["task"]
    other.claim("w1", t["id"])
    fake_sleep.on_sleep[2] = lambda: other.raise_signal("w1", t["id"], "api-ready")

    res = board.wait_for(
        "w2", task_id=t["id"], until="signal", signal="api-ready", sleep=fake_sleep
    )

    assert res["satisfied"] is True
    assert fake_sleep.calls == 2

    done = board.post_task("lead", "done")["task"]
    other.claim("w1", done["id"])
    fake_sleep.on_sleep[fake_sleep.calls + 1] = lambda: other.complete(
        "w1", done["id"], "ok"
    )
    res = board.wait_for(
        "w2", task_id=done["id"], until="signal", signal="never", sleep=fake_sleep
    )
    assert res["satisfied"] is True
    assert res["task"]["status"] == "done"


def test_wait_for_signal_validation(board: Board, fake_sleep: FakeSleep) -> None:
    t = board.post_task("lead", "api")["task"]
    with pytest.raises(BoardError, match="signal"):
        board.wait_for("w", task_id=t["id"], until="signal", sleep=fake_sleep)
    with pytest.raises(BoardError, match="invalid signal name"):
        board.wait_for(
            "w", task_id=t["id"], until="signal", signal="Bad", sleep=fake_sleep
        )
    with pytest.raises(BoardError):
        board.wait_for("w", task_id=t["id"], until="done", signal="x", sleep=fake_sleep)
    with pytest.raises(BoardError):
        board.wait_for("w", until="signal", signal="x", sleep=fake_sleep)


def test_wait_for_signal_stops_when_task_abandoned(
    board: Board, fake_sleep: FakeSleep
) -> None:
    t = board.post_task("lead", "api")["task"]
    board.claim("w1", t["id"])
    board.abandon("w1", t["id"], "nope")

    res = board.wait_for(
        "w2", task_id=t["id"], until="signal", signal="api-ready", sleep=fake_sleep
    )

    assert res["satisfied"] is False
    assert "never raise 'api-ready'" in res["note"]


def test_existing_db_gains_signal_tables_without_rebuild(tmp_path: Path) -> None:
    db = tmp_path / "pre-signals.db"
    b = Board(db)
    t = b.post_task("lead", "kept", key="kept")["task"]
    b.close()
    raw = sqlite3.connect(db)
    raw.execute("DROP TABLE signal_deps")
    raw.execute("DROP TABLE task_signals")
    tasks_sql = raw.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'"
    ).fetchone()[0]
    raw.commit()
    raw.close()

    reopened = Board(db)

    tables = {
        r[0]
        for r in reopened._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert {"task_signals", "signal_deps"} <= tables
    assert (
        reopened._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'"
        ).fetchone()[0]
        == tasks_sql
    )
    got = reopened.get_task(t["id"])["task"]
    assert got["title"] == "kept" and got["signals"] == []
    reopened.post_task("lead", "d", depends_on=["kept:ready"])


# ---- board instructions -----------------------------------------------------


def test_claims_carry_board_instructions(board: Board) -> None:
    board.create_board("rfc", "lead", instructions="work in a git worktree")
    t = board.post_task("lead", "pr 1", board="rfc", needs_review=True)["task"]
    plain = board.post_task("lead", "m")["task"]

    claimed = board.claim_next("alice", board="rfc")
    assert claimed is not None
    assert claimed["board_instructions"] == "work in a git worktree"
    assert board.claim("bob", plain["id"])["board_instructions"] == ""

    board.complete("alice", t["id"], "done")
    review = board.claim_next("rev", board="rfc", role="review")
    assert review is not None
    assert review["board_instructions"] == "work in a git worktree"
    listed = {b["name"]: b for b in board.list_boards()}
    assert listed["rfc"]["instructions"] == "work in a git worktree"


def test_update_board_changes_instructions_and_announces_them(board: Board) -> None:
    board.create_board("rfc", "lead", description="docs PRs")
    board.unread("alice", board="rfc")

    updated = board.update_board("lead", "rfc", instructions="never merge")
    assert updated["instructions"] == "never merge"
    assert updated["description"] == "docs PRs"
    (note,) = board.unread("alice", board="rfc")
    assert note["kind"] == "instructions" and "never merge" in note["body"]

    board.update_board("lead", "rfc", description="RFC PRs")
    assert board.unread("alice", board="rfc") == []
    t = board.post_task("lead", "x", board="rfc")["task"]
    assert board.claim("alice", t["id"])["board_instructions"] == "never merge"

    board.update_board("lead", "rfc", instructions="")
    assert "cleared" in board.unread("alice", board="rfc")[-1]["body"]
    with pytest.raises(BoardError, match="create_board"):
        board.update_board("lead", "nope", instructions="x")


def test_renew_held_extends_every_lease_the_agent_holds(
    board: Board, clock: Clock
) -> None:
    a = board.post_task("lead", "a")["task"]
    b = board.post_task("lead", "b")["task"]
    other = board.post_task("lead", "c")["task"]
    board.claim("alice", a["id"])
    board.claim("alice", b["id"])
    board.claim("bob", other["id"])

    clock.now += 50
    assert sorted(board.renew_held("alice")) == [a["id"], b["id"]]
    clock.now += 50

    assert board.get_task(a["id"])["task"]["status"] == "claimed"
    assert board.get_task(b["id"])["task"]["status"] == "claimed"
    assert board.get_task(other["id"])["task"]["status"] == "open"


# ---- follow-ups and post kinds ----------------------------------------------


def test_post_task_from_task_links_and_defaults_to_parent_board(
    board: Board,
) -> None:
    board.create_board("rfc", "lead")
    parent = board.post_task("lead", "pr 1", board="rfc")["task"]
    board.claim("alice", parent["id"])

    child = board.post_task(
        "alice", "fix flaky test", paths=["tests/x"], from_task=parent["id"]
    )["task"]
    elsewhere = board.post_task(
        "alice", "infra ticket", from_task=parent["id"], board="main"
    )["task"]

    assert child["board"] == "rfc" and child["spawned_from"] == parent["id"]
    assert elsewhere["board"] == "main"
    got = board.get_task(parent["id"])
    assert got["task"]["follow_ups"] == [child["id"], elsewhere["id"]]
    notes = [p["body"] for p in got["posts"] if p["kind"] == "follow_up"]
    assert notes == [
        f"spawned follow-up #{child['id']}: fix flaky test",
        f"spawned follow-up #{elsewhere['id']} on board 'main': infra ticket",
    ]
    with pytest.raises(BoardError):
        board.post_task("alice", "x", from_task=9999)


def test_complete_posts_follow_ups_atomically(board: Board) -> None:
    t = board.post_task("lead", "pr", paths=["docs/a.md"])["task"]
    board.claim("alice", t["id"])

    with pytest.raises(BoardError, match="follow-up 1 needs a title"):
        board.complete("alice", t["id"], "done", [{"title": "ok"}, {"body": "x"}])
    assert board.get_task(t["id"])["task"]["status"] == "claimed"
    assert len(board.list_tasks()) == 1  # nothing posted

    done = board.complete(
        "alice",
        t["id"],
        "applied 3 comments",
        [
            {"key": "tf", "title": "check terraform var", "priority": 3},
            {"title": "update runbook", "depends_on": ["tf"]},
        ],
    )

    assert done["status"] == "done"
    tf, runbook = (board.get_task(i)["task"] for i in done["follow_ups"])
    assert tf["spawned_from"] == t["id"] and tf["priority"] == 3 and tf["ready"]
    assert runbook["depends_on"] == [tf["id"]] and not runbook["ready"]


def test_follow_ups_on_review_task_post_when_sent_to_review(board: Board) -> None:
    t = board.post_task("lead", "contract", needs_review=True)["task"]
    board.claim("alice", t["id"])
    sent = board.complete("alice", t["id"], "v1", [{"title": "docs for contract"}])
    assert sent["status"] == "review" and len(sent["follow_ups"]) == 1


def test_post_kinds_are_validated(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.post("alice", "is the schema frozen?", t["id"], kind="question")
    assert board.get_task(t["id"])["posts"][-1]["kind"] == "question"
    with pytest.raises(BoardError, match="invalid post kind"):
        board.post("alice", "x", t["id"], kind="done")


def test_spawned_from_column_migrates_onto_existing_db(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    b = Board(db)
    t = b.post_task("lead", "x")["task"]
    b.close()
    raw = sqlite3.connect(db)
    raw.execute("ALTER TABLE tasks DROP COLUMN spawned_from")
    raw.commit()
    raw.close()

    again = Board(db)
    assert again.get_task(t["id"])["task"]["spawned_from"] is None
    child = again.post_task("lead", "y", from_task=t["id"])["task"]
    assert child["spawned_from"] == t["id"]


# ---- archive -----------------------------------------------------------------


def test_archive_flags_board_and_unarchive_restores_it(board: Board) -> None:
    board.create_board("old", "lead", description="finished work")
    t = board.post_task("lead", "x", board="old")["task"]
    board.claim("w1", t["id"])
    board.complete("w1", t["id"], "done")

    state = board.archive_board("lead", "old")

    assert state["archived"] is True
    assert state["archived_by"] == "lead"
    flags = {b["name"]: b["archived"] for b in board.list_boards()}
    assert flags == {"main": False, "old": True}
    kinds = [p["kind"] for p in board.feed(board="old")]
    assert "archived" in kinds

    assert board.archive_board("lead", "old")["archived"] is True  # idempotent
    assert [p["kind"] for p in board.feed(board="old")].count("archived") == 1

    assert board.unarchive_board("lead", "old")["archived"] is False
    assert not next(b for b in board.list_boards() if b["name"] == "old")["archived"]


def test_archive_refuses_main_unknown_and_busy_boards(board: Board) -> None:
    with pytest.raises(BoardError, match="main"):
        board.archive_board("lead", "main")
    with pytest.raises(BoardError, match="no board"):
        board.archive_board("lead", "nope")
    board.create_board("busy", "lead")
    t = board.post_task("lead", "x", board="busy")["task"]
    board.claim("w1", t["id"])
    with pytest.raises(BoardError, match="in flight"):
        board.archive_board("lead", "busy")


# --- pausing one task (parking) ---------------------------------------------


def test_release_with_pause_parks_the_task_so_claim_next_skips_it(
    board: Board,
) -> None:
    blocked = board.post_task("lead", "needs a region", priority=5)["task"]
    other = board.post_task("lead", "something else")["task"]
    board.claim("w", blocked["id"])

    parked = board.release("w", blocked["id"], "region disabled", pause=True)

    assert parked["status"] == "open"
    assert parked["claimed_by"] is None
    assert parked["ready"] is False
    assert parked["paused"] is True
    assert parked["pause"]["paused_by"] == "w"
    assert parked["pause"]["reason"] == "region disabled"
    nxt = board.claim_next("w")
    assert nxt is not None and nxt["task"]["id"] == other["id"]
    last = board.get_task(blocked["id"])["posts"][-1]
    assert last["kind"] == "paused"
    assert last["body"] == "released and paused by w: region disabled"


def test_release_without_pause_still_hands_the_task_straight_back(
    board: Board,
) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w", t["id"])
    board.release("w", t["id"], "blocked")

    again = board.claim_next("w")
    assert again is not None and again["task"]["id"] == t["id"]


def test_pause_task_on_open_task_and_resume(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]

    paused = board.pause_task("lead", t["id"], "waiting on John")
    assert paused["paused"] is True and paused["ready"] is False
    assert board.claim_next("w") is None
    with pytest.raises(BoardError, match="paused by lead: waiting on John"):
        board.claim("w", t["id"])

    resumed = board.resume_task("lead", t["id"], "region enabled")
    assert resumed["paused"] is False and resumed["pause"] is None
    assert resumed["ready"] is True
    assert [p["kind"] for p in board.get_task(t["id"])["posts"]][-2:] == [
        "paused",
        "resumed",
    ]
    nxt = board.claim_next("w")
    assert nxt is not None and nxt["task"]["id"] == t["id"]


def test_pause_task_needs_a_reason(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    with pytest.raises(BoardError, match="needs a reason"):
        board.pause_task("lead", t["id"], "  ")


def test_pausing_twice_keeps_the_first_pause_and_resume_is_idempotent(
    board: Board,
) -> None:
    t = board.post_task("lead", "x")["task"]
    board.pause_task("lead", t["id"], "first")
    again = board.pause_task("other", t["id"], "second")
    assert again["pause"]["paused_by"] == "lead"
    assert again["pause"]["reason"] == "first"

    board.resume_task("lead", t["id"])
    board.resume_task("lead", t["id"])
    kinds = [p["kind"] for p in board.get_task(t["id"])["posts"]]
    assert kinds.count("paused") == 1 and kinds.count("resumed") == 1


def test_pause_task_on_a_claimed_task_only_by_its_holder(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w", t["id"])

    with pytest.raises(BoardError, match="claimed by w; only they"):
        board.pause_task("lead", t["id"], "hold")

    parked = board.pause_task("w", t["id"], "hold")
    assert parked["status"] == "open" and parked["paused"] is True


@pytest.mark.parametrize("finish", ["done", "abandoned", "review"])
def test_pause_task_refuses_finished_and_review_tasks(
    board: Board, finish: str
) -> None:
    t = board.post_task("lead", "x", needs_review=finish == "review")["task"]
    board.claim("w", t["id"])
    if finish == "abandoned":
        board.abandon("w", t["id"], "no")
    else:
        board.complete("w", t["id"], "ok")

    with pytest.raises(BoardError, match="only open or claimed"):
        board.pause_task("lead", t["id"], "hold")


def test_release_with_pause_refused_for_a_review(board: Board) -> None:
    t = board.post_task("lead", "x", needs_review=True)["task"]
    board.claim("author", t["id"])
    board.complete("author", t["id"], "v1")
    board.claim_next("rev", role="review")

    with pytest.raises(BoardError, match="in review"):
        board.release("rev", t["id"], "later", pause=True)


def test_force_claim_resumes_a_paused_task(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.pause_task("lead", t["id"], "hold")

    claimed = board.claim("w", t["id"], force=True)

    assert claimed["task"]["status"] == "claimed"
    assert claimed["task"]["paused"] is False
    last = board.get_task(t["id"])["posts"][-1]
    assert last["body"] == "w claimed task (forced past a pause by lead)"


def test_paused_dependency_keeps_dependents_blocked_without_a_decision_note(
    board: Board,
) -> None:
    a = board.post_task("lead", "a", key="a")["task"]
    b = board.post_task("lead", "b", depends_on=["a"])["task"]

    board.pause_task("lead", a["id"], "hold")

    assert board.get_task(b["id"])["task"]["ready"] is False
    assert [p["kind"] for p in board.get_task(b["id"])["posts"]] == ["task"]
    assert board.claim_next("w") is None


def test_completing_or_abandoning_a_paused_task_clears_the_pause(
    board: Board,
) -> None:
    a = board.post_task("lead", "a")["task"]
    b = board.post_task("lead", "b")["task"]
    board.pause_task("lead", a["id"], "hold")
    board.pause_task("lead", b["id"], "hold")

    done = board.complete("lead", a["id"], "did it anyway")
    gone = board.abandon("lead", b["id"], "obsolete")

    assert done["paused"] is False and gone["paused"] is False


def test_list_boards_counts_paused_tasks_and_list_tasks_sorts_them_last(
    board: Board,
) -> None:
    parked = board.post_task("lead", "parked", priority=9)["task"]
    ready = board.post_task("lead", "ready")["task"]
    board.pause_task("lead", parked["id"], "hold")

    (main,) = board.list_boards()
    assert main["paused_tasks"] == 1 and main["open"] == 2
    assert [t["id"] for t in board.list_tasks()] == [ready["id"], parked["id"]]


def test_reopen_brings_an_abandoned_task_back(board: Board) -> None:
    a = board.post_task("lead", "a", key="a")["task"]
    b = board.post_task("lead", "b", depends_on=["a"])["task"]
    board.abandon("lead", a["id"], "parked")

    reopened = board.reopen("lead", a["id"], "should still happen")

    assert reopened["status"] == "open" and reopened["ready"] is True
    assert reopened["result"] is None and reopened["paused"] is False
    assert reopened["dependents"] == [b["id"]]
    last = board.get_task(a["id"])["posts"][-1]
    assert last["kind"] == "reopened"
    assert last["body"] == "reopened by lead: should still happen"
    note = board.get_task(b["id"])["posts"][-1]
    assert note["kind"] == "blocked"
    assert note["body"] == (
        f"dependency #{a['id']} (a) reopened: should still happen - waiting on it again"
    )


def test_reopen_paused_parks_it(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.abandon("lead", t["id"], "parked")

    reopened = board.reopen("lead", t["id"], "waiting on region", pause=True)

    assert reopened["status"] == "open" and reopened["paused"] is True
    assert reopened["pause"]["reason"] == "waiting on region"
    assert board.claim_next("w") is None


@pytest.mark.parametrize("status", ["open", "done"])
def test_reopen_refuses_tasks_that_are_not_abandoned(board: Board, status: str) -> None:
    t = board.post_task("lead", "x")["task"]
    if status == "done":
        board.complete("lead", t["id"], "ok")
    with pytest.raises(BoardError, match="only abandoned tasks"):
        board.reopen("lead", t["id"], "why")


def test_task_pause_columns_migrate_onto_existing_db(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    Board(db).close()
    raw = sqlite3.connect(db)
    for col in ("paused_at", "paused_by", "pause_reason"):
        raw.execute(f"ALTER TABLE tasks DROP COLUMN {col}")
    raw.execute(
        "INSERT INTO tasks (title, created_by, created_at, updated_at) "
        "VALUES ('old', 'x', 1, 1)"
    )
    raw.commit()
    raw.close()

    b = Board(db)
    (task,) = b.list_tasks()
    assert task["paused"] is False and task["ready"] is True
    assert b.pause_task("lead", task["id"], "hold")["paused"] is True


# --- asking a person for input -----------------------------------------------


def test_request_input_flags_the_task_and_posts_the_question(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w", t["id"])

    flagged = board.request_input("w", t["id"], "Which region should we use?")

    assert flagged["status"] == "claimed" and flagged["claimed_by"] == "w"
    assert flagged["awaiting_input"] is True
    assert flagged["input_request"]["requested_by"] == "w"
    assert flagged["input_request"]["question"] == "Which region should we use?"
    last = board.get_task(t["id"])["posts"][-1]
    assert last["kind"] == "input_requested"
    assert last["body"] == "Which region should we use?"


def test_request_input_needs_a_question_and_a_live_task(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    with pytest.raises(BoardError, match="needs a question"):
        board.request_input("w", t["id"], " ")
    board.complete("lead", t["id"], "ok")
    with pytest.raises(BoardError, match="is done"):
        board.request_input("w", t["id"], "why?")


def test_an_open_task_awaiting_input_is_not_handed_out(board: Board) -> None:
    asked = board.post_task("lead", "asked", priority=5)["task"]
    other = board.post_task("lead", "other")["task"]
    board.claim("w", asked["id"])
    board.request_input("w", asked["id"], "Which region?")
    released = board.release("w", asked["id"], "waiting for an answer")

    assert released["ready"] is False and released["awaiting_input"] is True
    nxt = board.claim_next("w2")
    assert nxt is not None and nxt["task"]["id"] == other["id"]

    board.reply("human", asked["id"], "ap-southeast-2")
    again = board.claim_next("w3")
    assert again is not None and again["task"]["id"] == asked["id"]
    assert [(q["kind"], q["author"], q["body"]) for q in again["input_thread"]] == [
        ("input_requested", "w", "Which region?"),
        ("answer", "human", "ap-southeast-2"),
    ]


def test_reply_answers_an_open_request_and_is_a_note_otherwise(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w", t["id"])

    note = board.reply("human", t["id"], "fyi, looks good")
    assert note["kind"] == "note" and "answered" not in note

    board.request_input("w", t["id"], "Ship it behind a flag?")
    answer = board.reply("human", t["id"], "Yes, flag it")
    assert answer["kind"] == "answer" and answer["answered"] is True
    assert answer["task"]["awaiting_input"] is False
    assert answer["task"]["input_request"] is None
    assert board.get_task(t["id"])["posts"][-1]["kind"] == "answer"
    # A reply never touches the holder's lease.
    assert answer["task"]["claimed_by"] == "w"


def test_post_kind_answer_clears_the_request(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.request_input("w", t["id"], "Which DB?")
    out = board.post("lead", "postgres", t["id"], kind="answer")
    assert out["answered"] is True
    assert board.get_task(t["id"])["task"]["awaiting_input"] is False


def test_asking_again_replaces_the_open_question(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.request_input("w", t["id"], "first?")
    again = board.request_input("w", t["id"], "second?")
    assert again["input_request"]["question"] == "second?"


def test_completing_a_task_clears_its_input_request(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w", t["id"])
    board.request_input("w", t["id"], "?")
    done = board.complete("w", t["id"], "worked it out")
    assert done["awaiting_input"] is False


def test_list_boards_counts_tasks_awaiting_input(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.request_input("w", t["id"], "?")
    (main,) = board.list_boards()
    assert main["awaiting_input"] == 1


def test_wait_for_answered_returns_the_answer(board: Board, clock: Clock) -> None:
    t = board.post_task("lead", "x")["task"]
    board.claim("w", t["id"])
    board.request_input("w", t["id"], "Which region?")
    calls: list[float] = []

    def sleep(delay: float) -> None:
        calls.append(delay)
        clock.now += delay
        if len(calls) == 2:
            board.reply("human", t["id"], "ap-southeast-2")

    out = board.wait_for(
        "w", task_id=t["id"], until="answered", timeout_s=30, poll_s=1, sleep=sleep
    )

    assert out["satisfied"] is True
    assert out["answer"]["author"] == "human"
    assert out["answer"]["body"] == "ap-southeast-2"
    assert out["task"]["awaiting_input"] is False


def test_wait_for_answered_gives_up_on_a_finished_task(board: Board) -> None:
    t = board.post_task("lead", "x")["task"]
    board.abandon("lead", t["id"], "dropped")
    out = board.wait_for("w", task_id=t["id"], until="answered", timeout_s=5)
    assert out["satisfied"] is False
    assert "will never be answered" in out["note"]


def test_input_columns_migrate_onto_existing_db(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    Board(db).close()
    raw = sqlite3.connect(db)
    for col in ("input_requested_at", "input_requested_by", "input_question"):
        raw.execute(f"ALTER TABLE tasks DROP COLUMN {col}")
    raw.execute(
        "INSERT INTO tasks (title, created_by, created_at, updated_at) "
        "VALUES ('old', 'x', 1, 1)"
    )
    raw.commit()
    raw.close()

    b = Board(db)
    (task,) = b.list_tasks()
    assert task["awaiting_input"] is False and task["ready"] is True
    assert b.request_input("w", task["id"], "?")["awaiting_input"] is True
