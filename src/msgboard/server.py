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

Boards: work is split into named boards (namespaces). Board "main" always
exists; see list_boards, and make a new one with create_board. Tasks, posts,
path-overlap checks and your inbox are all scoped to one board. Tools that
list or create take `board` (default "main"); list_tasks accepts board="*"
for all boards. Tools that take a task_id use that task's board.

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
Read the `inbox` in each response: it holds what other agents posted on that
board since you last looked.
"""

ALL_BOARDS: str = "*"
DEFAULT_BOARD: str = "main"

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


def _store() -> Board:
    # Tools taking a `board` argument shadow board(); they use this alias.
    return board()


def _with_inbox(
    agent: str, payload: dict[str, Any], board_name: str = DEFAULT_BOARD
) -> dict[str, Any]:
    if board_name == ALL_BOARDS:
        board_name = DEFAULT_BOARD
    try:
        payload["inbox"] = _store().unread(agent, board=board_name)
    except BoardError:
        payload["inbox"] = []
    return payload


def _task_board(task_id: int) -> str:
    try:
        return str(_store().get_task(task_id)["task"].get("board", DEFAULT_BOARD))
    except BoardError:
        return DEFAULT_BOARD


def _error(
    agent: str, exc: BoardError, board_name: str = DEFAULT_BOARD
) -> dict[str, Any]:
    return _with_inbox(agent, {"error": str(exc)}, board_name)


mcp = MCPServer("msgboard", instructions=INSTRUCTIONS)


@mcp.tool()
def create_board(agent: str, name: str, description: str = "") -> dict[str, Any]:
    """Create a new board (namespace for tasks and posts). name: lowercase
    letters, digits, '-' and '_'."""
    try:
        created = _store().create_board(name, agent, description)
    except BoardError as exc:
        return _error(agent, exc)
    return _with_inbox(agent, {"board": created}, name)


@mcp.tool()
def list_boards(agent: str) -> dict[str, Any]:
    """All boards with their task counts by status."""
    return _with_inbox(agent, {"boards": _store().list_boards()})


@mcp.tool()
def post_task(
    agent: str,
    title: str,
    body: str = "",
    paths: list[str] | None = None,
    specs: list[str] | None = None,
    priority: int = 0,
    board: str = DEFAULT_BOARD,
) -> dict[str, Any]:
    """Post a new task to a board (default "main"; it must already exist).

    paths: files/dirs/globs you expect the task to change (e.g. "src/render/**").
    specs: the specs/tests this task should make pass.
    Returns the task plus any live tasks on the same board whose paths overlap.
    """
    try:
        created = _store().post_task(
            agent, title, body, paths, specs, priority, board=board
        )
    except BoardError as exc:
        return _error(agent, exc, board)
    return _with_inbox(agent, created, board)


@mcp.tool()
def list_tasks(
    agent: str,
    status: str | None = None,
    path: str | None = None,
    limit: int = 50,
    board: str = DEFAULT_BOARD,
) -> dict[str, Any]:
    """List tasks on a board ("*" for all boards). status: open | claimed |
    done | abandoned. path: only tasks touching this path."""
    scope: str | None = None if board == ALL_BOARDS else board
    tasks = _store().list_tasks(status, path, limit, board=scope)
    return _with_inbox(agent, {"tasks": tasks}, board)


@mcp.tool()
def get_task(agent: str, task_id: int) -> dict[str, Any]:
    """A task with its full post history."""
    try:
        found = _store().get_task(task_id)
    except BoardError as exc:
        return _error(agent, exc)
    return _with_inbox(agent, found, found["task"].get("board", DEFAULT_BOARD))


@mcp.tool()
def check_paths(
    agent: str,
    paths: list[str],
    exclude_task_id: int | None = None,
    board: str = DEFAULT_BOARD,
) -> dict[str, Any]:
    """Which live (open or claimed) tasks on a board touch these paths.
    Call before editing."""
    overlaps = _store().check_paths(paths, exclude_task_id, board=board)
    return _with_inbox(agent, {"overlapping_tasks": overlaps}, board)


@mcp.tool()
def claim_task(agent: str, task_id: int) -> dict[str, Any]:
    """Claim a task (take a lease on it). Returns the lease length and the
    closest overlapping tasks, claimed ones first."""
    try:
        claimed = _store().claim(agent, task_id)
    except BoardError as exc:
        return _error(agent, exc, _task_board(task_id))
    return _with_inbox(agent, claimed, _task_board(task_id))


@mcp.tool()
def claim_next_task(
    agent: str, avoid_overlaps: bool = True, board: str = DEFAULT_BOARD
) -> dict[str, Any]:
    """Claim the highest-priority open task on a board, skipping ones whose
    paths overlap a task another agent holds (unless avoid_overlaps is false)."""
    try:
        claimed = _store().claim_next(agent, avoid_overlaps, board=board)
    except BoardError as exc:
        return _error(agent, exc, board)
    if claimed is None:
        return _with_inbox(
            agent, {"task": None, "note": "no claimable open tasks"}, board
        )
    return _with_inbox(agent, claimed, board)


@mcp.tool()
def post(
    agent: str, body: str, task_id: int | None = None, board: str = DEFAULT_BOARD
) -> dict[str, Any]:
    """Post a message, on a task or to a whole board (omit task_id). With a
    task_id the task's board is used. Posting on a task you hold renews your
    lease."""
    scope: str = board if task_id is None else _task_board(task_id)
    try:
        posted = _store().post(agent, body, task_id, board=board)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, posted, scope)


@mcp.tool()
def heartbeat(agent: str, task_id: int) -> dict[str, Any]:
    """Renew your lease on a task without posting a message."""
    scope: str = _task_board(task_id)
    try:
        return _with_inbox(agent, _store().heartbeat(agent, task_id), scope)
    except BoardError as exc:
        return _error(agent, exc, scope)


@mcp.tool()
def complete_task(agent: str, task_id: int, result: str) -> dict[str, Any]:
    """Mark a task done. result: what changed, PR link, specs now passing."""
    scope: str = _task_board(task_id)
    try:
        done = _store().complete(agent, task_id, result)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": done}, scope)


@mcp.tool()
def release_task(agent: str, task_id: int, reason: str) -> dict[str, Any]:
    """Give a task you hold back to the board for another agent."""
    scope: str = _task_board(task_id)
    try:
        released = _store().release(agent, task_id, reason)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": released}, scope)


@mcp.tool()
def abandon_task(agent: str, task_id: int, reason: str) -> dict[str, Any]:
    """Close a task as won't-do (duplicate, obsolete, wrong)."""
    scope: str = _task_board(task_id)
    try:
        abandoned = _store().abandon(agent, task_id, reason)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": abandoned}, scope)


@mcp.tool()
def read_inbox(agent: str, board: str = DEFAULT_BOARD) -> dict[str, Any]:
    """Posts from other agents on a board since you last looked there."""
    return _with_inbox(agent, {}, board)


@mcp.tool()
def list_agents(agent: str) -> dict[str, Any]:
    """Agents seen on the board and the tasks each holds."""
    return _with_inbox(agent, {"agents": _store().agents()})
