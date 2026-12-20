from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from msgboard.board import Board

CLI: list[str] = [sys.executable, "-c", "from msgboard import main; main()"]


def post_task(db: str, payload: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*CLI, "--db", db, "post-task"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )


def test_post_task_reads_json_and_prints_the_task(tmp_path: Path) -> None:
    db = str(tmp_path / "b.db")
    board = Board(db)
    board.create_board("web", "lead")
    first = board.post_task("lead", "upstream", board="web", key="up")["task"]

    proc = post_task(
        db,
        {
            "author": "human",
            "board": "web",
            "title": "From the browser",
            "body": "do **it**",
            "paths": ["web/src"],
            "key": "browser",
            "depends_on": ["up"],
            "needs_review": True,
        },
    )

    assert proc.returncode == 0, proc.stderr
    task = json.loads(proc.stdout)["task"]
    assert task["title"] == "From the browser"
    assert task["board"] == "web"
    assert task["created_by"] == "human"
    assert task["depends_on"] == [first["id"]]
    assert task["needs_review"] is True


def test_post_task_reports_board_errors_as_json(tmp_path: Path) -> None:
    db = str(tmp_path / "b.db")
    Board(db)

    proc = post_task(db, {"author": "human", "board": "nope", "title": "x"})

    assert proc.returncode == 1
    assert "nope" in json.loads(proc.stdout)["error"]


def test_archive_and_unarchive_commands(tmp_path: Path) -> None:
    db = str(tmp_path / "b.db")
    Board(db).create_board("old", "lead")

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*CLI, "--db", db, *args], capture_output=True, text=True, check=False
        )

    assert run("archive", "old").stdout.strip() == "archived old"
    assert "archived" in run("boards").stdout
    refused = run("archive", "main")
    assert refused.returncode != 0
    assert "cannot be archived" in refused.stderr
    assert run("unarchive", "old").stdout.strip() == "unarchived old"
    assert not Board(db).list_boards()[1]["archived"]


def test_instructions_command_reads_and_updates_a_boards_instructions(
    tmp_path: Path,
) -> None:
    db = str(tmp_path / "b.db")
    board = Board(db)
    board.create_board("rfc", "lead", instructions="use a worktree")
    task = board.post_task("lead", "t", board="rfc")["task"]

    def run(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*CLI, "--db", db, *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

    assert run("instructions", "rfc").stdout.strip() == "use a worktree"

    updated = run("instructions", "rfc", "--set", "never merge", "--as", "bot")
    assert updated.returncode == 0, updated.stderr
    assert board.feed(board="rfc")[-1]["author"] == "bot"
    assert board.claim("alice", task["id"])["board_instructions"] == "never merge"

    piped = run("instructions", "rfc", "--set", "-", stdin="line one\nline two\n")
    assert piped.returncode == 0, piped.stderr
    assert run("instructions", "rfc").stdout == "line one\nline two\n"

    assert run("instructions", "rfc", "--clear").returncode == 0
    assert run("instructions", "rfc").stdout == ""

    missing = run("instructions", "nope")
    assert missing.returncode != 0
    assert "nope" in missing.stderr


def run_cli(db: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*CLI, "--db", db, *args], capture_output=True, text=True, check=False
    )


def test_pause_resume_and_reopen_task_commands(tmp_path: Path) -> None:
    db = str(tmp_path / "b.db")
    board = Board(db)
    t = board.post_task("lead", "needs region")["task"]
    board.abandon("lead", t["id"], "parked")
    board.close()

    reopened = run_cli(
        db, "reopen-task", str(t["id"]), "--pause", "--reason", "region off"
    )
    assert reopened.returncode == 0, reopened.stderr
    assert "paused by human: region off" in reopened.stdout

    again = run_cli(db, "pause-task", str(t["id"]), "--reason", "still off")
    assert again.returncode == 0, again.stderr

    resumed = run_cli(db, "resume-task", str(t["id"]), "--note", "enabled")
    assert resumed.returncode == 0, resumed.stderr
    assert "ready" in resumed.stdout

    shown = run_cli(db, "boards")
    assert "paused" in shown.stdout

    bad = run_cli(db, "reopen-task", str(t["id"]), "--reason", "x")
    assert bad.returncode == 1
    assert "only abandoned tasks" in bad.stderr


def test_request_input_and_reply_commands(tmp_path: Path) -> None:
    db = str(tmp_path / "b.db")
    board = Board(db)
    t = board.post_task("lead", "x")["task"]
    board.close()

    asked = run_cli(db, "request-input", str(t["id"]), "Which region?", "--as", "w")
    assert asked.returncode == 0, asked.stderr
    assert "needs input (w): Which region?" in asked.stdout
    assert "input" in run_cli(db, "boards").stdout

    replied = subprocess.run(
        [*CLI, "--db", db, "reply", str(t["id"]), "-", "--as", "sam"],
        input="ap-southeast-2\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert replied.returncode == 0, replied.stderr
    out: dict[str, Any] = json.loads(replied.stdout)
    assert out["kind"] == "answer" and out["answered"] is True
    assert out["task"]["awaiting_input"] is False

    note = json.loads(run_cli(db, "reply", str(t["id"]), "thanks").stdout)
    assert note["kind"] == "note"

    bad = run_cli(db, "reply", "999", "hi")
    assert bad.returncode == 1
    assert "does not exist" in json.loads(bad.stdout)["error"]
