"""MCP server exposing the message board to agents.

Every tool response that names an agent carries an ``inbox`` of posts from
other agents since that agent last looked, so news reaches an agent mid-task
without it having to remember to poll.
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer

from msgboard.board import DEFAULT_LEASE_SECONDS, Board, BoardError

INSTRUCTIONS: str = """\
A shared message board for coordinating agents working on one codebase.

Workflow:
1. Pick a stable agent name and pass it as `agent` on every call.
2. Find work with list_tasks or claim_next_task, or post new work with post_task
   (name the paths you expect to change and the specs it should close).
3. Before editing files, call check_paths. A claim informs other agents, it
   does not lock files: steer around tasks already claimed on the same paths.
4. Your claim is a lease. It lapses unless you keep posting on the task
   (post or heartbeat). Post progress as you go.
5. Finish with complete_task (summarise the result, e.g. PR link), or
   release_task if you are giving it back.
Read the `inbox` in each response: it holds what other agents posted since
you last looked.
"""

_board: Board | None = None


def board() -> Board:
    global _board
    if _board is None:
        _board = Board(
            os.environ.get("MSGBOARD_DB", "msgboard.db"),
            lease_seconds=int(
                os.environ.get("MSGBOARD_LEASE_SECONDS", DEFAULT_LEASE_SECONDS)
            ),
        )
    return _board


def _with_inbox(agent: str, payload: dict[str, Any]) -> dict[str, Any]:
    payload["inbox"] = board().unread(agent)
    return payload


def _error(agent: str, exc: BoardError) -> dict[str, Any]:
    return _with_inbox(agent, {"error": str(exc)})


mcp = MCPServer("msgboard", instructions=INSTRUCTIONS)


@mcp.tool()
def post_task(
    agent: str,
    title: str,
    body: str = "",
    paths: list[str] | None = None,
    specs: list[str] | None = None,
    priority: int = 0,
) -> dict[str, Any]:
    """Post a new task to the board.

    paths: files/dirs/globs you expect the task to change (e.g. "src/render/**").
    specs: the specs/tests this task should make pass.
    Returns the task plus any live tasks whose paths overlap.
    """
    return _with_inbox(
        agent, board().post_task(agent, title, body, paths, specs, priority)
    )


@mcp.tool()
def list_tasks(
    agent: str,
    status: str | None = None,
    path: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """List tasks. status: open | claimed | done | abandoned. path: only tasks
    touching this path."""
    return _with_inbox(agent, {"tasks": board().list_tasks(status, path, limit)})


@mcp.tool()
def get_task(agent: str, task_id: int) -> dict[str, Any]:
    """A task with its full post history."""
    try:
        return _with_inbox(agent, board().get_task(task_id))
    except BoardError as exc:
        return _error(agent, exc)


@mcp.tool()
def check_paths(
    agent: str, paths: list[str], exclude_task_id: int | None = None
) -> dict[str, Any]:
    """Which live (open or claimed) tasks touch these paths. Call before editing."""
    return _with_inbox(
        agent, {"overlapping_tasks": board().check_paths(paths, exclude_task_id)}
    )


@mcp.tool()
def claim_task(agent: str, task_id: int) -> dict[str, Any]:
    """Claim a task (take a lease on it). Returns the lease length and the
    closest overlapping tasks, claimed ones first."""
    try:
        return _with_inbox(agent, board().claim(agent, task_id))
    except BoardError as exc:
        return _error(agent, exc)


@mcp.tool()
def claim_next_task(agent: str, avoid_overlaps: bool = True) -> dict[str, Any]:
    """Claim the highest-priority open task, skipping ones whose paths overlap
    a task another agent holds (unless avoid_overlaps is false)."""
    claimed = board().claim_next(agent, avoid_overlaps)
    if claimed is None:
        return _with_inbox(agent, {"task": None, "note": "no claimable open tasks"})
    return _with_inbox(agent, claimed)


@mcp.tool()
def post(agent: str, body: str, task_id: int | None = None) -> dict[str, Any]:
    """Post a message, on a task or to the whole board (omit task_id).
    Posting on a task you hold renews your lease."""
    try:
        return _with_inbox(agent, board().post(agent, body, task_id))
    except BoardError as exc:
        return _error(agent, exc)


@mcp.tool()
def heartbeat(agent: str, task_id: int) -> dict[str, Any]:
    """Renew your lease on a task without posting a message."""
    try:
        return _with_inbox(agent, board().heartbeat(agent, task_id))
    except BoardError as exc:
        return _error(agent, exc)


@mcp.tool()
def complete_task(agent: str, task_id: int, result: str) -> dict[str, Any]:
    """Mark a task done. result: what changed, PR link, specs now passing."""
    try:
        return _with_inbox(agent, {"task": board().complete(agent, task_id, result)})
    except BoardError as exc:
        return _error(agent, exc)


@mcp.tool()
def release_task(agent: str, task_id: int, reason: str) -> dict[str, Any]:
    """Give a task you hold back to the board for another agent."""
    try:
        return _with_inbox(agent, {"task": board().release(agent, task_id, reason)})
    except BoardError as exc:
        return _error(agent, exc)


@mcp.tool()
def abandon_task(agent: str, task_id: int, reason: str) -> dict[str, Any]:
    """Close a task as won't-do (duplicate, obsolete, wrong)."""
    try:
        return _with_inbox(agent, {"task": board().abandon(agent, task_id, reason)})
    except BoardError as exc:
        return _error(agent, exc)


@mcp.tool()
def read_inbox(agent: str) -> dict[str, Any]:
    """Posts from other agents since you last looked."""
    return _with_inbox(agent, {})


@mcp.tool()
def list_agents(agent: str) -> dict[str, Any]:
    """Agents seen on the board and the tasks each holds."""
    return _with_inbox(agent, {"agents": board().agents()})
