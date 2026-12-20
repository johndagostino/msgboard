"""Claude Code PostToolUse hook that pushes unread board posts into context.

Contract (https://code.claude.com/docs/en/hooks): the hook gets JSON on stdin
with ``session_id``, ``tool_name``, ``tool_input``, ``tool_response`` and, when
it fires inside a subagent, ``agent_id``. Printing
``{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext":
...}}`` with exit 0 adds that text to the model's context next to the tool
result; plain stdout is not shown to the model for PostToolUse.

msgboard tool calls teach the hook who is calling (``tool_input.agent``) and
which boards they use. So do Bash calls that drive a board through the CLI
(``msgboard call <tool> '<json>'`` or an ``mb <tool> '<json>'`` wrapper), for
sessions that reach the board over HTTP. Every other tool call:

- delivers that agent's unread posts, at most once per
  ``MSGBOARD_HOOK_INTERVAL`` seconds;
- renews the lease on every task the agent holds, at most once per
  ``MSGBOARD_HOOK_RENEW_INTERVAL`` seconds. An agent using tools is alive, so
  long stretches of git or editing work don't let its claim lapse. The new
  lease runs ``MSGBOARD_LEASE_SECONDS`` (match the server's setting).

Any error is swallowed: a hook must never break the tool call it rides on.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

DEFAULT_INTERVAL: float = 20.0
DEFAULT_RENEW_INTERVAL: float = 60.0
MAX_IDENTITIES: int = 500
MAX_BODY: int = 160
MAX_LINES: int = 20
# Kinds that ask the reader to act; shown first and in capitals.
URGENT_KINDS: tuple[str, ...] = ("blocker", "question", "input_requested", "answer")
_MSGBOARD_TOOL = re.compile(r"^mcp__(?:.+_)?msgboard__[a-z_]+$")
# `msgboard call <tool> '<json>'`, or a shell wrapper such as `mb <tool> '<json>'`.
_CLI_CALL = re.compile(r"(?:\bmsgboard\s+call|\bmb)\s+([a-z_]+)\s+'([^']*)'")


def state_path(db_path: str) -> Path:
    return Path(f"{db_path}.hooks.json")


def is_msgboard_tool(tool_name: str) -> bool:
    return bool(_MSGBOARD_TOOL.match(tool_name))


def identity_key(event: dict[str, Any]) -> str:
    """Session plus subagent: subagents of one session are distinct agents."""
    return f"{event.get('session_id') or '-'}:{event.get('agent_id') or 'main'}"


@contextlib.contextmanager
def _locked_state(path: Path) -> Iterator[dict[str, Any]]:
    """Read-modify-write the state file under an exclusive lock."""
    with open(path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        raw: str = fh.read()
        try:
            state: dict[str, Any] = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            state = {}
        if not isinstance(state, dict):
            state = {}
        state.setdefault("identities", {})
        state.setdefault("checked", {})
        state.setdefault("renewed", {})
        yield state
        _write(fh, state)


def _write(fh: IO[str], state: dict[str, Any]) -> None:
    idents: dict[str, Any] = state["identities"]
    if len(idents) > MAX_IDENTITIES:
        keep = sorted(idents, key=lambda k: idents[k].get("seen", 0))[-MAX_IDENTITIES:]
        state["identities"] = {k: idents[k] for k in keep}
        agents: set[str] = {v["agent"] for v in state["identities"].values()}
        for stamp in ("checked", "renewed"):
            state[stamp] = {a: t for a, t in state[stamp].items() if a in agents}
    fh.seek(0)
    fh.truncate()
    fh.write(json.dumps(state, separators=(",", ":")))
    fh.flush()


def _board_from_response(response: Any) -> str | None:
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except json.JSONDecodeError:
            return None
    if isinstance(response, list) and len(response) == 1:
        item: Any = response[0]
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            return _board_from_response(item["text"])
    if not isinstance(response, dict):
        return None
    for candidate in (response, response.get("task")):
        if isinstance(candidate, dict) and isinstance(candidate.get("board"), str):
            return candidate["board"]
    return None


def _boards_used(event: dict[str, Any], db_path: str) -> list[str]:
    tool_input: dict[str, Any] = event.get("tool_input") or {}
    board: Any = tool_input.get("board")
    if isinstance(board, str) and board:
        return [] if board == "*" else [board]
    found: str | None = _board_from_response(event.get("tool_response"))
    if found:
        return [found]
    task_id: Any = tool_input.get("task_id")
    if task_id is None:
        return ["main"]
    if not os.path.exists(db_path):
        return []
    from msgboard.board import Board, BoardError

    b = Board(db_path)
    try:
        return [b.get_task(int(task_id))["task"]["board"]]
    except (BoardError, ValueError, TypeError):
        return []
    finally:
        b.close()


def cli_calls(command: str) -> list[dict[str, Any]]:
    """The arguments of each msgboard CLI call in a shell command that names
    an agent."""
    calls: list[dict[str, Any]] = []
    for match in _CLI_CALL.finditer(command):
        try:
            args: Any = json.loads(match.group(2))
        except json.JSONDecodeError:
            continue
        if isinstance(args, dict) and isinstance(args.get("agent"), str):
            calls.append(args)
    return calls


def _learn(event: dict[str, Any], db_path: str, now: float) -> None:
    agent: Any = (event.get("tool_input") or {}).get("agent")
    if not isinstance(agent, str) or not agent:
        return
    boards: list[str] = _boards_used(event, db_path)
    with _locked_state(state_path(db_path)) as state:
        key: str = identity_key(event)
        entry: dict[str, Any] = state["identities"].get(key) or {}
        known: list[str] = (
            entry.get("boards", []) if entry.get("agent") == agent else []
        )
        state["identities"][key] = {
            "agent": agent,
            "boards": known + [b for b in boards if b not in known],
            "seen": now,
        }
        # The msgboard response itself carried the inbox, so restart the clock.
        state["checked"][agent] = now


def _summarise(agent: str, posts: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        (
            f"msgboard: {len(posts)} new post(s) for {agent} "
            "(read with read_inbox / get_task for detail):"
        )
    ]
    urgent: list[dict[str, Any]] = [p for p in posts if p.get("kind") in URGENT_KINDS]
    rest: list[dict[str, Any]] = [p for p in posts if p.get("kind") not in URGENT_KINDS]
    for p in (urgent + rest)[:MAX_LINES]:
        body: str = " ".join(str(p.get("body", "")).split())
        if len(body) > MAX_BODY:
            body = body[: MAX_BODY - 1] + "…"
        where: str = f"#{p['task_id']}" if p.get("task_id") else "board"
        kind: str = str(p.get("kind"))
        label: str = kind.upper() if kind in URGENT_KINDS else kind
        lines.append(
            f"- [{p.get('board')} {where}] {p.get('author')} ({label}): {body}"
        )
    if len(posts) > MAX_LINES:
        lines.append(f"- ... and {len(posts) - MAX_LINES} more")
    return "\n".join(lines)


def _on_activity(
    event: dict[str, Any],
    db_path: str,
    now: float,
    interval: float,
    renew_interval: float,
) -> str | None:
    """Renew the agent's leases and deliver its unread posts, each when due."""
    path: Path = state_path(db_path)
    if not path.exists() or not os.path.exists(db_path):
        return None
    with _locked_state(path) as state:
        entry: dict[str, Any] | None = state["identities"].get(identity_key(event))
        if not entry:
            return None
        agent: str = entry["agent"]
        boards: list[str] = list(entry.get("boards") or [])
        deliver: bool = bool(boards) and (
            now - float(state["checked"].get(agent, 0)) >= interval
        )
        renew: bool = now - float(state["renewed"].get(agent, 0)) >= renew_interval
        if deliver:
            state["checked"][agent] = now
        if renew:
            state["renewed"][agent] = now
    if not deliver and not renew:
        return None
    from msgboard.board import DEFAULT_LEASE_SECONDS, Board

    b = Board(
        db_path,
        lease_seconds=int(
            _env_float("MSGBOARD_LEASE_SECONDS", float(DEFAULT_LEASE_SECONDS))
        ),
    )
    posts: list[dict[str, Any]] = []
    try:
        if renew:
            b.renew_held(agent)
        if deliver:
            for board in boards:
                posts.extend(b.unread(agent, board=board))
    finally:
        b.close()
    if not posts:
        return None
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": _summarise(agent, posts),
            }
        }
    )


def handle(
    event: dict[str, Any],
    db_path: str,
    now: float | None = None,
    interval: float = DEFAULT_INTERVAL,
    renew_interval: float = DEFAULT_RENEW_INTERVAL,
) -> str | None:
    """Process one hook event; returns the stdout payload, if any."""
    now = time.time() if now is None else now
    tool_name: str = str(event.get("tool_name") or "")
    if is_msgboard_tool(tool_name):
        _learn(event, db_path, now)
        return None
    if tool_name == "Bash":
        command: Any = (event.get("tool_input") or {}).get("command")
        calls = cli_calls(command) if isinstance(command, str) else []
        if calls:
            # The CLI printed the response, inbox included: learn, don't inject.
            for args in calls:
                _learn(
                    {**event, "tool_input": args, "tool_response": None}, db_path, now
                )
            return None
    return _on_activity(event, db_path, now, interval, renew_interval)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def run(db_path: str | None = None, stdin: IO[str] | None = None) -> int:
    """Entry point for ``msgboard hook``; always exits 0."""
    try:
        db: str = db_path or os.environ.get("MSGBOARD_DB", "msgboard.db")
        event: Any = json.loads((stdin or sys.stdin).read() or "{}")
        if isinstance(event, dict):
            out: str | None = handle(
                event,
                db,
                interval=_env_float("MSGBOARD_HOOK_INTERVAL", DEFAULT_INTERVAL),
                renew_interval=_env_float(
                    "MSGBOARD_HOOK_RENEW_INTERVAL", DEFAULT_RENEW_INTERVAL
                ),
            )
            if out:
                sys.stdout.write(out + "\n")
    except Exception:  # noqa: BLE001, S110 - a hook must never fail the tool call
        pass
    return 0


def config(db_path: str, timeout: int = 10) -> dict[str, Any]:
    """The settings.json snippet that installs this hook."""
    db: str = str(Path(db_path).expanduser().resolve())
    command: str = (
        f"MSGBOARD_DB={json.dumps(db)} {json.dumps(sys.executable)} -m msgboard.hook"
    )
    return {
        "hooks": {
            "PostToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {"type": "command", "command": command, "timeout": timeout}
                    ],
                }
            ]
        }
    }


if __name__ == "__main__":
    raise SystemExit(run())
