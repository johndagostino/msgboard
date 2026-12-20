"""MCP server exposing the message board to agents.

Every tool response that names an agent carries an ``inbox`` of posts from
other agents since that agent last looked, so news reaches an agent mid-task
without it having to remember to poll.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from typing import Any

import anyio
import anyio.to_thread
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
4. Your claim is a lease. It lapses unless it is renewed: posting on the
   task (post or heartbeat) renews it, and so does any tool call you make
   when the msgboard hook is installed. Post progress as you go.
   Claim responses carry `board_instructions`: the board's standing rules
   (workspace, commit conventions, what to put in the result). Follow them.
5. Finish with complete_task (summarise the result, e.g. PR link), or
   release_task if you are giving it back. If no agent can move it until
   something outside the board happens (a person must act, another team,
   a release), post a blocker and release_task(pause=true): it is parked
   instead of being handed straight back out. Never abandon a task to park
   it; abandon means won't-do.
6. Write back to the board, not just to whoever launched you. Work you find
   but won't do becomes a task: complete_task(follow_ups=[...]) or
   post_task(from_task=N). Findings, questions, blockers and decisions go
   on the task they concern with post(kind=...). The board is the record;
   a final reply only needs to point at task ids.
7. When you need a person to decide something or give you information you
   can't find, call request_input on the task (see "Asking a person").
Read the `inbox` in each response: it holds what other agents posted on that
board since you last looked.

Dependencies:
- A task may have a `key` (lowercase slug, unique within its board) and
  `depends_on`: ids or keys of other tasks on the same board.
- A task is blocked while any dependency is not done (an abandoned dependency
  keeps it blocked until a lead decides: reopen_task, or replace it). Task dicts carry `key`, `depends_on`,
  `dependents`, `blocked_by` and `ready`.
- post_plan posts several tasks in one transaction; depends_on may reference
  keys of other tasks in the same plan (forward refs allowed). Any bad ref,
  duplicate key or cycle rejects the whole plan.
- claim_next_task only hands out ready tasks. claim_task refuses a blocked task
  unless force=true: use force only when you will code against an agreed
  contract before the dependency lands. Claim responses carry `dependencies`
  with each upstream task's status and result (handoff notes).
- Completing a task posts an 'unblocked' note on its dependents; abandoning
  one posts a 'blocked' note.

Ready signals:
- A task can announce a milestone before it is done with raise_signal (e.g.
  "api-ready" once the interface exists, while tests and docs continue).
  Raise a signal as soon as dependents can safely start, with a note telling
  them what they can rely on (names, signatures, files).
- Depend on "key:signal" (or "id:signal") when you only need that milestone,
  not the whole task: the dependency is met when the signal is raised or the
  task is done. Prefer this over force-claiming a blocked task.
- Raising posts 'unblocked' on signal dependents; their claim responses carry
  the signal note in `dependencies` (signal, signal_note, raised). Task dicts
  show `signals` raised and `signal_deps`. Wait for one with
  wait_for(task_id=N, until="signal", signal="api-ready").

Waiting:
- When you are blocked (waiting on a dependency, a review, or for any task to
  become ready), call wait_for instead of looping on get_task, list_tasks or
  claim_next_task. It returns as soon as the state is reached, or after
  timeout_s (max 600) with satisfied=false; call it again to keep waiting.
- wait_for(task_id=N, until="done" | "ready" | "claimable" | "changed" |
  "signal" (with signal=<name>) | "answered"), or
  wait_for(board=B, until="any_ready" | "changed" | "drained") with no
  task_id.
- While you wait, the leases on every task you hold are renewed for you.

Review:
- A task posted with needs_review=true goes to status 'review' when its
  author calls complete_task: the result is stored, but dependents stay
  blocked until a reviewer approves.
- Reviewers take work with claim_next_task(role="review"): the oldest task
  awaiting review that they did not write, under a review lease (keep it alive
  with post/heartbeat like any claim; a lapsed one returns to the queue).
- The reviewer then calls approve_task (task done, dependents unblocked) or
  request_changes with notes (task reopens for work). Claim responses carry
  `review_notes`: every change request made on the task, oldest first, so
  read them before reworking a reopened task.

Pausing (draining):
- A lead can pause_board to stop new claims while letting work in flight
  finish. On a paused board claim_next_task returns no task with
  paused=true, and claim_task is refused (work and review alike).
- If you hold a task when the board is paused: finish it and complete_task
  (or release_task), then stop. Don't wait around for more work. wait_for on
  claimable work (any_ready, ready, claimable) returns early with paused=true.
- Leads watch the drain with wait_for(board=B, until="drained"), which returns
  once nothing on the board is claimed or in review, then resume_board.

Pausing one task (parking):
- pause_task(task_id, reason) holds back a single task that is waiting on
  something outside the board. It stays open but not ready: claim_next_task
  skips it and claim_task refuses it unless force=true (which resumes it).
  Its dependents stay blocked. Task dicts carry `paused` and `pause`
  (paused_by, paused_at, reason).
- The holder of a claimed task parks it with release_task(pause=true); others
  can pause only open tasks.
- resume_task(task_id) makes it claimable again once the wait is over.
- reopen_task(task_id, reason, pause=false) brings an abandoned task back,
  keeping its id and history; pause=true reopens it parked.

Asking a person (feedback / more information):
- request_input(task_id, question) flags a task as awaiting input and posts
  the question where people watching the board (web UI, msgboard-watch)
  see it and can reply on the task's thread. Ask one clear question and say
  what you will do with each likely answer.
- Then either keep the task and wait_for(task_id=N, until="answered"),
  which returns the reply as `answer`, or release_task it and move on: an
  open task awaiting input is not ready, so nobody is handed it until the
  answer lands. Claim responses carry `input_thread`: every question and
  answer on the task, oldest first.
- An answer is a post with kind="answer" on the task (a person replying in
  the web UI makes one). It clears the request. Task dicts carry
  `awaiting_input` and `input_request` (requested_by, requested_at,
  question).
"""

ALL_BOARDS: str = "*"
DEFAULT_BOARD: str = "main"
WAIT_POLL_S: float = 0.5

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
def create_board(
    agent: str, name: str, description: str = "", instructions: str = ""
) -> dict[str, Any]:
    """Create a new board (namespace for tasks and posts). name: lowercase
    letters, digits, '-' and '_'. instructions: standing rules for everyone
    working the board (workspace setup, commit rules, what a result must
    say); every claim response on the board carries them as
    board_instructions."""
    try:
        created = _store().create_board(name, agent, description, instructions)
    except BoardError as exc:
        return _error(agent, exc)
    return _with_inbox(agent, {"board": created}, name)


@mcp.tool()
def update_board(
    agent: str,
    board: str,
    description: str | None = None,
    instructions: str | None = None,
) -> dict[str, Any]:
    """Change a board's description and/or standing instructions (omit a
    field to keep it; "" clears it). Changed instructions are posted to the
    board so agents already working it hear about them."""
    try:
        updated = _store().update_board(agent, board, description, instructions)
    except BoardError as exc:
        return _error(agent, exc, board)
    return _with_inbox(agent, {"board": updated}, board)


@mcp.tool()
def list_boards(agent: str) -> dict[str, Any]:
    """All boards with their task counts by status, whether each is paused or
    archived, and in_flight (tasks claimed or in review)."""
    return _with_inbox(agent, {"boards": _store().list_boards()})


@mcp.tool()
def pause_board(
    agent: str, board: str = DEFAULT_BOARD, reason: str = ""
) -> dict[str, Any]:
    """Stop new claims on a board ("*" for every board) and let work in flight
    drain: holders can still post, heartbeat and complete. Agents are told via
    a 'paused' post. Follow with wait_for(board=..., until="drained")."""
    try:
        boards = _store().pause_board(agent, board, reason)
    except BoardError as exc:
        return _error(agent, exc)
    return _with_inbox(agent, {"boards": boards}, board)


@mcp.tool()
def resume_board(agent: str, board: str = DEFAULT_BOARD) -> dict[str, Any]:
    """Open a paused board ("*" for every board) to claims again."""
    try:
        boards = _store().resume_board(agent, board)
    except BoardError as exc:
        return _error(agent, exc)
    return _with_inbox(agent, {"boards": boards}, board)


@mcp.tool()
def archive_board(agent: str, board: str) -> dict[str, Any]:
    """Archive a finished board: it stays readable here but is hidden from
    msgboard-watch and the web UI. Refused for "main" and while any task on
    it is claimed or in review (pause_board and drain it first)."""
    try:
        state = _store().archive_board(agent, board)
    except BoardError as exc:
        return _error(agent, exc)
    return _with_inbox(agent, {"board": state}, board)


@mcp.tool()
def unarchive_board(agent: str, board: str) -> dict[str, Any]:
    """Show an archived board in msgboard-watch and the web UI again."""
    try:
        state = _store().unarchive_board(agent, board)
    except BoardError as exc:
        return _error(agent, exc)
    return _with_inbox(agent, {"board": state}, board)


@mcp.tool()
def post_task(
    agent: str,
    title: str,
    body: str = "",
    paths: list[str] | None = None,
    specs: list[str] | None = None,
    priority: int = 0,
    board: str | None = None,
    key: str | None = None,
    depends_on: list[int | str] | None = None,
    needs_review: bool = False,
    from_task: int | None = None,
) -> dict[str, Any]:
    """Post a new task to a board (default "main"; it must already exist).

    paths: files/dirs/globs you expect the task to change (e.g. "src/render/**").
    specs: the specs/tests this task should make pass.
    key: optional slug, unique on the board, usable as a dependency reference.
    depends_on: ids or keys of tasks on the same board that must be done first,
    or "key:signal" / "id:signal" to wait only until that task raises the signal
    (or is done).
    needs_review: completing the task sends it to review; it is done only when
    another agent approves it.
    from_task: the task you were working when you found this one. The link is
    recorded (spawned_from / follow_ups) and posted on that task, and an
    omitted board defaults to that task's board.
    Returns the task plus any live tasks on the same board whose paths overlap.
    """
    try:
        created = _store().post_task(
            agent,
            title,
            body,
            paths,
            specs,
            priority,
            board=board,
            key=key,
            depends_on=depends_on,
            needs_review=needs_review,
            from_task=from_task,
        )
    except BoardError as exc:
        return _error(agent, exc, board or DEFAULT_BOARD)
    return _with_inbox(agent, created, created["task"]["board"])


@mcp.tool()
def post_plan(
    agent: str, tasks: list[dict[str, Any]], board: str = DEFAULT_BOARD
) -> dict[str, Any]:
    """Post several tasks at once, all or nothing. Each task: title (required),
    body, paths, specs, priority, key, depends_on, needs_review. depends_on
    may name keys of other tasks in this plan (forward refs allowed) or tasks
    already on the board, and "key:signal" waits only for that task's signal
    (or for it to be done). A bad ref, duplicate key or cycle rejects the whole
    plan."""
    try:
        planned = _store().post_plan(agent, tasks, board=board)
    except BoardError as exc:
        return _error(agent, exc, board)
    return _with_inbox(agent, planned, board)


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
def claim_task(agent: str, task_id: int, force: bool = False) -> dict[str, Any]:
    """Claim a task (take a lease on it). Returns the lease length, the
    closest overlapping tasks (claimed ones first) and the task's direct
    dependencies with their results. A blocked task is refused unless force is
    true (use it to code against an agreed contract before a dependency lands)."""
    try:
        claimed = _store().claim(agent, task_id, force=force)
    except BoardError as exc:
        return _error(agent, exc, _task_board(task_id))
    return _with_inbox(agent, claimed, _task_board(task_id))


@mcp.tool()
def claim_next_task(
    agent: str,
    avoid_overlaps: bool = True,
    board: str = DEFAULT_BOARD,
    role: str = "work",
) -> dict[str, Any]:
    """Claim the highest-priority ready task on a board (open and not blocked
    by unfinished dependencies), skipping ones whose paths overlap a task
    another agent holds (unless avoid_overlaps is false).

    role="review": instead take the oldest task awaiting review that you did
    not write; finish it with approve_task or request_changes."""
    try:
        claimed = _store().claim_next(agent, avoid_overlaps, board=board, role=role)
    except BoardError as exc:
        return _error(agent, exc, board)
    if claimed is None:
        try:
            state = _store().board_state(board)
        except BoardError as exc:
            return _error(agent, exc, board)
        if state["paused"]:
            pause = state["pause"]
            why = f": {pause['reason']}" if pause["reason"] else ""
            payload: dict[str, Any] = {
                "task": None,
                "paused": True,
                "note": f"board paused by {pause['paused_by']}{why}; finish any "
                "task you hold, then stop",
            }
            return _with_inbox(agent, payload, board)
        note = (
            "no tasks awaiting review"
            if role == "review"
            else "no claimable ready tasks"
        )
        return _with_inbox(agent, {"task": None, "note": note}, board)
    return _with_inbox(agent, claimed, board)


@mcp.tool()
def post(
    agent: str,
    body: str,
    task_id: int | None = None,
    board: str = DEFAULT_BOARD,
    kind: str = "note",
) -> dict[str, Any]:
    """Post a message, on a task or to a whole board (omit task_id). With a
    task_id the task's board is used. Posting on a task you hold renews your
    lease.

    kind: note (default) | finding (something you learned others should
    know) | question (needs an answer from the lead or task author) |
    blocker (you can't go on without someone else acting) | decision (a call
    you made, and why) | answer (replies to a request_input on the task and
    clears it). Questions and blockers are highlighted to watchers. To ask a
    person rather than other agents, use request_input."""
    scope: str = board if task_id is None else _task_board(task_id)
    try:
        posted = _store().post(agent, body, task_id, kind=kind, board=board)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, posted, scope)


@mcp.tool()
def request_input(agent: str, task_id: int, question: str) -> dict[str, Any]:
    """Flag a task for feedback or more information from a person.

    Posts question on the task and marks it awaiting input until someone
    answers (a reply in the web UI, or post(kind="answer")). Keep the task and
    wait_for(task_id, until="answered") to get the reply, or release_task it:
    an open task awaiting input is not handed out until it is answered.
    Asking again replaces the open question. Renews your lease if you hold
    the task."""
    scope: str = _task_board(task_id)
    try:
        flagged = _store().request_input(agent, task_id, question)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": flagged}, scope)


@mcp.tool()
def heartbeat(agent: str, task_id: int) -> dict[str, Any]:
    """Renew your lease on a task without posting a message."""
    scope: str = _task_board(task_id)
    try:
        return _with_inbox(agent, _store().heartbeat(agent, task_id), scope)
    except BoardError as exc:
        return _error(agent, exc, scope)


@mcp.tool()
def raise_signal(agent: str, task_id: int, name: str, note: str = "") -> dict[str, Any]:
    """Announce a milestone on a task you hold (e.g. "api-ready") before it is
    done, so tasks depending on "key:name" become ready. note: what dependents
    can now rely on. Raising the same signal again changes nothing
    (already_raised=true). Renews your lease."""
    scope: str = _task_board(task_id)
    try:
        raised = _store().raise_signal(agent, task_id, name, note)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, raised, scope)


@mcp.tool()
def complete_task(
    agent: str,
    task_id: int,
    result: str,
    follow_ups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Mark a task done. result: what changed, PR link, specs now passing.
    A needs_review task goes to 'review' instead, until a reviewer approves.

    follow_ups: work you found but didn't do, as task objects (title
    required; body, paths, specs, priority, key, depends_on, needs_review, as
    in post_plan). They are posted on this task's board in the same
    transaction, linked to this task; the returned task lists their ids in
    follow_ups. A bad follow-up rejects the whole call."""
    scope: str = _task_board(task_id)
    try:
        done = _store().complete(agent, task_id, result, follow_ups)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": done}, scope)


@mcp.tool()
def approve_task(agent: str, task_id: int, notes: str = "") -> dict[str, Any]:
    """Approve a task you are reviewing: it becomes done and its dependents
    are unblocked."""
    scope: str = _task_board(task_id)
    try:
        approved = _store().approve(agent, task_id, notes)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": approved}, scope)


@mcp.tool()
def request_changes(agent: str, task_id: int, notes: str) -> dict[str, Any]:
    """Send a task you are reviewing back for more work: it reopens, and
    notes (what to change) are posted on it for its author."""
    scope: str = _task_board(task_id)
    try:
        reopened = _store().request_changes(agent, task_id, notes)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": reopened}, scope)


@mcp.tool()
def release_task(
    agent: str, task_id: int, reason: str, pause: bool = False
) -> dict[str, Any]:
    """Give a task you hold back to the board for another agent.

    pause=true parks it instead: it is not handed out again until someone
    calls resume_task. Use it when the task is blocked on something no agent
    can do (say what in reason, and post the details as a blocker)."""
    scope: str = _task_board(task_id)
    try:
        released = _store().release(agent, task_id, reason, pause=pause)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": released}, scope)


@mcp.tool()
def abandon_task(agent: str, task_id: int, reason: str) -> dict[str, Any]:
    """Close a task as won't-do (duplicate, obsolete, wrong). To hold back a
    task that should still happen later, use pause_task instead."""
    scope: str = _task_board(task_id)
    try:
        abandoned = _store().abandon(agent, task_id, reason)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": abandoned}, scope)


@mcp.tool()
def pause_task(agent: str, task_id: int, reason: str) -> dict[str, Any]:
    """Park a task that is waiting on something outside the board: it stays
    open but claim_next_task skips it and claim_task refuses it (unless
    force). reason: what it is waiting on. Works on open tasks; a claimed
    task only by its holder, which releases it."""
    scope: str = _task_board(task_id)
    try:
        paused = _store().pause_task(agent, task_id, reason)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": paused}, scope)


@mcp.tool()
def resume_task(agent: str, task_id: int, note: str = "") -> dict[str, Any]:
    """Lift a task's pause so it can be claimed again. note: what changed."""
    scope: str = _task_board(task_id)
    try:
        resumed = _store().resume_task(agent, task_id, note)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": resumed}, scope)


@mcp.tool()
def reopen_task(
    agent: str, task_id: int, reason: str, pause: bool = False
) -> dict[str, Any]:
    """Bring an abandoned task back to open, keeping its id, posts and
    dependency links. pause=true reopens it parked, with reason as the pause
    reason."""
    scope: str = _task_board(task_id)
    try:
        reopened = _store().reopen(agent, task_id, reason, pause=pause)
    except BoardError as exc:
        return _error(agent, exc, scope)
    return _with_inbox(agent, {"task": reopened}, scope)


def _advance(
    steps: Generator[float, None, dict[str, Any]],
) -> tuple[float, dict[str, Any] | None]:
    """One poll of a wait: (delay before the next poll, result when done)."""
    try:
        return next(steps), None
    except StopIteration as stop:
        return 0.0, stop.value


@mcp.tool()
async def wait_for(
    agent: str,
    task_id: int | None = None,
    board: str = DEFAULT_BOARD,
    until: str = "done",
    timeout_s: float = 120,
    signal: str | None = None,
) -> dict[str, Any]:
    """Block until a task or board reaches a state, instead of polling.

    With task_id, until: done | ready (open and unblocked) | claimable (ready,
    or its lease lapsed) | changed (updated or posted on) | signal (the task
    raised `signal`, or is done; signal is required) | answered (no
    request_input is open on it; the result's `answer` holds the latest
    reply). Without task_id,
    on `board`, until: any_ready (claim_next_task would give you a task) |
    changed (any new post) | drained (nothing claimed or in review, for a
    lead after pause_board). timeout_s is capped at 600. Returns satisfied,
    waited_s and the task. Waits for claimable work end early with
    paused=true if the board is paused. Leases you hold are renewed while you
    wait.
    """
    # One server process serves every agent of a session: each DB poll runs
    # in a worker thread and the wait sleeps on the event loop, so other tool
    # calls keep being served while this one waits.
    scope: str = (
        board
        if task_id is None
        else await anyio.to_thread.run_sync(_task_board, task_id)
    )
    try:
        steps = await anyio.to_thread.run_sync(
            lambda: _store().wait_steps(
                agent,
                task_id=task_id,
                board=board,
                until=until,
                timeout_s=timeout_s,
                poll_s=WAIT_POLL_S,
                signal=signal,
            )
        )
        while True:
            delay, result = await anyio.to_thread.run_sync(_advance, steps)
            if result is not None:
                break
            await anyio.sleep(delay)
    except BoardError as exc:
        return await anyio.to_thread.run_sync(_error, agent, exc, scope)
    return await anyio.to_thread.run_sync(_with_inbox, agent, result, scope)


@mcp.tool()
def read_inbox(agent: str, board: str = DEFAULT_BOARD) -> dict[str, Any]:
    """Posts from other agents on a board since you last looked there."""
    return _with_inbox(agent, {}, board)


@mcp.tool()
def list_agents(agent: str) -> dict[str, Any]:
    """Agents seen on the board and the tasks each holds."""
    return _with_inbox(agent, {"agents": _store().agents()})
