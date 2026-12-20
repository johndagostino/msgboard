from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from msgboard import hook
from msgboard.board import Board


@pytest.fixture
def db(tmp_path: Path) -> str:
    path: str = str(tmp_path / "b.db")
    b = Board(path)
    b.create_board("v3", "lead")
    b.close()
    return path


def mb_call(
    agent: str,
    tool: str = "read_inbox",
    session: str = "s1",
    agent_id: str | None = None,
    **tool_input: Any,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "session_id": session,
        "hook_event_name": "PostToolUse",
        "tool_name": f"mcp__msgboard__{tool}",
        "tool_input": {"agent": agent, **tool_input},
        "tool_response": {"inbox": []},
    }
    if agent_id:
        event["agent_id"] = agent_id
    return event


def other_call(session: str = "s1", agent_id: str | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "session_id": session,
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "tool_response": {"stdout": ""},
    }
    if agent_id:
        event["agent_id"] = agent_id
    return event


def context(out: str | None) -> str:
    assert out is not None
    payload: dict[str, Any] = json.loads(out)
    assert payload["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    return payload["hookSpecificOutput"]["additionalContext"]


def test_delivers_unread_posts_and_advances_cursor(db: str) -> None:
    assert hook.handle(mb_call("alice", board="v3"), db, now=100) is None
    b = Board(db)
    b.post("bob", "heads up: " + "x" * 500, board="v3")
    b.post("alice", "my own post", board="v3")

    text: str = context(hook.handle(other_call(), db, now=200))
    assert text.startswith("msgboard: 1 new post(s) for alice")
    assert "bob (note): heads up" in text
    assert "my own post" not in text
    assert "x" * 200 not in text  # long bodies are truncated

    assert b.unread("alice", board="v3") == []  # cursor advanced by the hook
    assert hook.handle(other_call(), db, now=300) is None


def test_msgboard_calls_never_inject(db: str) -> None:
    hook.handle(mb_call("alice", board="v3"), db, now=100)
    Board(db).post("bob", "hello", board="v3")
    assert hook.handle(mb_call("alice", board="v3"), db, now=500) is None


def test_silent_when_nothing_unread(db: str) -> None:
    hook.handle(mb_call("alice", board="v3"), db, now=100)
    assert hook.handle(other_call(), db, now=200) is None


def test_silent_when_agent_unknown(db: str) -> None:
    hook.handle(mb_call("alice", board="v3"), db, now=100)
    Board(db).post("bob", "hello", board="v3")
    assert hook.handle(other_call(session="s2"), db, now=200) is None
    assert hook.handle(other_call(agent_id="sub-1"), db, now=200) is None


def test_silent_when_db_missing(tmp_path: Path) -> None:
    missing: str = str(tmp_path / "nope.db")
    assert hook.handle(other_call(), missing, now=1) is None
    assert not Path(missing).exists()
    assert not hook.state_path(missing).exists()


def test_run_swallows_errors_and_bad_input(tmp_path: Path, capsys: Any) -> None:
    assert hook.run(str(tmp_path / "x.db"), io.StringIO("not json")) == 0
    state: Path = hook.state_path(str(tmp_path / "x.db"))
    state.write_text("{garbage")
    assert hook.run(str(tmp_path / "x.db"), io.StringIO(json.dumps(other_call()))) == 0
    assert capsys.readouterr().out == ""


def test_subagents_in_one_session_stay_distinct(db: str) -> None:
    hook.handle(mb_call("lead", board="v3"), db, now=100)
    hook.handle(mb_call("worker-a", agent_id="sub-a", board="v3"), db, now=100)
    hook.handle(mb_call("worker-b", agent_id="sub-b", board="v3"), db, now=100)
    Board(db).post("worker-a", "landed the thing", board="v3")

    assert hook.handle(other_call(agent_id="sub-a"), db, now=200) is None
    assert "worker-a" in context(hook.handle(other_call(agent_id="sub-b"), db, now=200))
    assert "for lead" in context(hook.handle(other_call(), db, now=200))


def test_board_learned_from_task_id(db: str) -> None:
    b = Board(db)
    task: dict[str, Any] = b.post_task("lead", "t", board="v3")
    event: dict[str, Any] = mb_call(
        "alice", tool="heartbeat", task_id=task["task"]["id"]
    )
    event["tool_response"] = "lease renewed"
    hook.handle(event, db, now=100)
    b.post("bob", "on v3", board="v3")
    assert "on v3" in context(hook.handle(other_call(), db, now=200))


def test_boards_accumulate_and_default_to_main(db: str) -> None:
    hook.handle(mb_call("alice", tool="list_agents"), db, now=100)
    hook.handle(mb_call("alice", board="v3"), db, now=100)
    b = Board(db)
    b.post("bob", "on main")
    b.post("bob", "on v3", board="v3")
    text: str = context(hook.handle(other_call(), db, now=200))
    assert "2 new post(s)" in text
    assert "[main board]" in text and "[v3 board]" in text


def test_throttled_per_agent(db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    hook.handle(mb_call("alice", board="v3"), db, now=100)
    calls: list[str] = []
    real = Board.unread

    def spy(self: Board, agent: str, *a: Any, **kw: Any) -> list[dict[str, Any]]:
        calls.append(agent)
        return real(self, agent, *a, **kw)

    monkeypatch.setattr(Board, "unread", spy)
    b = Board(db)

    # A msgboard call delivered the inbox at t=100, so wait out the interval.
    b.post("bob", "early", board="v3")
    assert hook.handle(other_call(), db, now=110, interval=20) is None
    assert calls == []

    assert "early" in context(hook.handle(other_call(), db, now=121, interval=20))
    b.post("bob", "later", board="v3")
    assert hook.handle(other_call(), db, now=130, interval=20) is None
    assert calls == ["alice"]
    assert "later" in context(hook.handle(other_call(), db, now=142, interval=20))
    assert calls == ["alice", "alice"]


def _lease_left(db: str, task_id: int) -> int:
    b = Board(db)
    try:
        return int(b.get_task(task_id)["task"]["lease_remaining_s"])
    finally:
        b.close()


def test_activity_renews_held_leases(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSGBOARD_LEASE_SECONDS", "900")
    b = Board(db, lease_seconds=30)
    mine: int = b.post_task("lead", "mine", board="v3")["task"]["id"]
    theirs: int = b.post_task("lead", "theirs", board="v3")["task"]["id"]
    b.claim("alice", mine)
    b.claim("bob", theirs)
    hook.handle(mb_call("alice", tool="claim_task", task_id=mine), db, now=100)

    hook.handle(other_call(), db, now=200, renew_interval=60)

    assert _lease_left(db, mine) > 800
    assert _lease_left(db, theirs) <= 30


def test_renewal_is_throttled_and_needs_a_known_agent(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real = Board.renew_held

    def spy(self: Board, agent: str) -> list[int]:
        calls.append(agent)
        return real(self, agent)

    monkeypatch.setattr(Board, "renew_held", spy)
    hook.handle(other_call(), db, now=100)
    assert calls == []  # nobody has used msgboard in this session yet

    hook.handle(mb_call("alice", board="v3"), db, now=100)
    hook.handle(other_call(), db, now=110, renew_interval=60)
    hook.handle(other_call(), db, now=150, renew_interval=60)
    hook.handle(other_call(), db, now=171, renew_interval=60)
    hook.handle(other_call(session="s2"), db, now=500, renew_interval=60)
    assert calls == ["alice", "alice"]


def bash_call(command: str, session: str = "s1") -> dict[str, Any]:
    return {
        "session_id": session,
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_response": {"stdout": '{"inbox": []}'},
    }


MB_DEF: str = (
    "mb(){ uv run --no-sync --directory /x/msgboard msgboard call \"$@\"; }; "
)


def test_cli_calls_parse_msgboard_call_and_mb_wrapper() -> None:
    cmd: str = (
        MB_DEF
        + "mb claim_task '{\"agent\":\"triage\",\"task_id\":1}' && "
        + "msgboard call post '{\"agent\":\"triage\",\"board\":\"b\"}'; "
        + "mb post 'not json'; mb list_tasks '{\"board\":\"b\"}'"
    )
    assert hook.cli_calls(cmd) == [
        {"agent": "triage", "task_id": 1},
        {"agent": "triage", "board": "b"},
    ]
    assert hook.cli_calls("ls -la; echo mb") == []


def test_cli_driven_agent_gets_renewal_and_inbox(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSGBOARD_LEASE_SECONDS", "900")
    b = Board(db, lease_seconds=30)
    task: int = b.post_task("lead", "triage", board="v3")["task"]["id"]
    b.claim("triage", task)

    learned = hook.handle(
        bash_call(MB_DEF + f"mb claim_task '{{\"agent\":\"triage\",\"task_id\":{task}}}'"),
        db,
        now=100,
    )
    assert learned is None  # the CLI already printed the inbox
    b.post("lead", "scope changed", board="v3")

    text: str = context(hook.handle(other_call(), db, now=200, renew_interval=60))
    assert "scope changed" in text and "for triage" in text
    assert _lease_left(db, task) > 800


def test_questions_and_blockers_come_first(db: str) -> None:
    hook.handle(mb_call("lead", board="v3"), db, now=100)
    b = Board(db)
    t: int = b.post_task("lead", "t", board="v3")["task"]["id"]
    b.post("w", "fyi", t)
    b.post("w", "which schema?", t, kind="question")
    text: str = context(hook.handle(other_call(), db, now=200))
    lines: list[str] = text.splitlines()
    assert "(QUESTION): which schema?" in lines[1]
    assert "fyi" in text


def test_answers_to_an_input_request_come_first(db: str) -> None:
    hook.handle(mb_call("w", board="v3"), db, now=100)
    b = Board(db)
    t: int = b.post_task("lead", "t", board="v3")["task"]["id"]
    b.request_input("w", t, "which region?")
    b.post("lead", "fyi", t)
    b.reply("human", t, "ap-southeast-2")
    text: str = context(hook.handle(other_call(), db, now=200))
    assert "human (ANSWER): ap-southeast-2" in text.splitlines()[1]


def test_print_config(tmp_path: Path) -> None:
    cfg: dict[str, Any] = hook.config(str(tmp_path / "b.db"))
    entry: dict[str, Any] = cfg["hooks"]["PostToolUse"][0]
    assert entry["matcher"] == "*"
    command: str = entry["hooks"][0]["command"]
    assert entry["hooks"][0]["type"] == "command"
    assert str(tmp_path / "b.db") in command
    assert sys.executable in command and "-m msgboard.hook" in command


CLI: list[str] = [sys.executable, "-c", "from msgboard import main; main()"]


def test_cli_end_to_end(db: str) -> None:
    env: dict[str, str] = {
        **os.environ,
        "MSGBOARD_DB": db,
        "MSGBOARD_HOOK_INTERVAL": "0",
    }

    def run(event: dict[str, Any]) -> str:
        proc = subprocess.run(
            [*CLI, "hook"],
            input=json.dumps(event),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        return proc.stdout

    assert run(mb_call("alice", board="v3")) == ""
    Board(db).post("bob", "ping", board="v3")
    assert "ping" in context(run(other_call()))

    cfg = subprocess.run(
        [*CLI, "--db", db, "hook", "--print-config"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(cfg.stdout)["hooks"]["PostToolUse"][0]["matcher"] == "*"
