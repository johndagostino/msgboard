from __future__ import annotations

import time
from pathlib import Path

import anyio
import pytest
from mcp.client import Client

from msgboard import _task_line, server
from msgboard.board import Board


@pytest.fixture(autouse=True)
def fresh_board(tmp_path: Path) -> None:
    server._board = Board(tmp_path / "s.db")


@pytest.mark.anyio
async def test_tools_round_trip_over_mcp() -> None:
    async with Client(server.mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"post_task", "claim_task", "post", "complete_task"} <= names

        created = await client.call_tool(
            "post_task",
            {"agent": "planner", "title": "port filters", "paths": ["src/f"]},
        )
        task_id = created.structured_content["task"]["id"]

        claimed = await client.call_tool(
            "claim_task", {"agent": "worker", "task_id": task_id}
        )
        assert claimed.structured_content["task"]["claimed_by"] == "worker"
        inbox = claimed.structured_content["inbox"]
        assert any(p["author"] == "planner" for p in inbox)

        clash = await client.call_tool(
            "claim_task", {"agent": "other", "task_id": task_id}
        )
        assert "claimed by worker" in clash.structured_content["error"]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_create_board_post_task_and_list_boards_over_mcp() -> None:
    async with Client(server.mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"create_board", "list_boards"} <= names

        created = await client.call_tool(
            "create_board",
            {"agent": "lead", "name": "frontend", "description": "UI work"},
        )
        assert created.structured_content["board"]["name"] == "frontend"

        dup = await client.call_tool(
            "create_board", {"agent": "lead", "name": "frontend"}
        )
        assert "error" in dup.structured_content

        task = await client.call_tool(
            "post_task",
            {"agent": "lead", "title": "button", "board": "frontend"},
        )
        assert task.structured_content["task"]["board"] == "frontend"

        missing = await client.call_tool(
            "post_task", {"agent": "lead", "title": "x", "board": "nope"}
        )
        assert "create_board" in missing.structured_content["error"]

        boards = (
            await client.call_tool("list_boards", {"agent": "lead"})
        ).structured_content["boards"]
        by_name = {b["name"]: b for b in boards}
        assert set(by_name) == {"frontend", "main"}
        assert by_name["frontend"]["open"] == 1
        assert by_name["main"]["open"] == 0

        claimed = await client.call_tool(
            "claim_next_task", {"agent": "worker", "board": "frontend"}
        )
        assert claimed.structured_content["task"]["title"] == "button"
        none_on_main = await client.call_tool("claim_next_task", {"agent": "worker"})
        assert none_on_main.structured_content["task"] is None


@pytest.mark.anyio
async def test_inbox_scoped_to_board_and_list_tasks_all_boards() -> None:
    async with Client(server.mcp) as client:
        await client.call_tool("create_board", {"agent": "lead", "name": "docs"})
        await client.call_tool(
            "post_task", {"agent": "lead", "title": "main job", "paths": ["src/a"]}
        )
        docs_task = (
            await client.call_tool(
                "post_task",
                {
                    "agent": "lead",
                    "title": "docs job",
                    "paths": ["src/a"],
                    "board": "docs",
                },
            )
        ).structured_content["task"]
        await client.call_tool(
            "post", {"agent": "lead", "body": "docs news", "board": "docs"}
        )

        main_inbox = (
            await client.call_tool("read_inbox", {"agent": "worker"})
        ).structured_content["inbox"]
        assert main_inbox
        assert all(p["board"] == "main" for p in main_inbox)
        assert not any(p["body"] == "docs news" for p in main_inbox)

        docs_inbox = (
            await client.call_tool("read_inbox", {"agent": "worker", "board": "docs"})
        ).structured_content["inbox"]
        assert any(p["body"] == "docs news" for p in docs_inbox)
        assert all(p["board"] == "docs" for p in docs_inbox)

        await client.call_tool(
            "post", {"agent": "lead", "body": "on task", "task_id": docs_task["id"]}
        )
        via_task = await client.call_tool(
            "get_task", {"agent": "worker", "task_id": docs_task["id"]}
        )
        assert [p["body"] for p in via_task.structured_content["inbox"]] == ["on task"]

        overlaps = (
            await client.call_tool(
                "check_paths", {"agent": "worker", "paths": ["src/a"]}
            )
        ).structured_content["overlapping_tasks"]
        assert [t["title"] for t in overlaps] == ["main job"]

        main_only = (
            await client.call_tool("list_tasks", {"agent": "worker"})
        ).structured_content["tasks"]
        assert [t["title"] for t in main_only] == ["main job"]

        every = (
            await client.call_tool("list_tasks", {"agent": "worker", "board": "*"})
        ).structured_content["tasks"]
        assert {t["title"] for t in every} == {"main job", "docs job"}


def test_instructions_mention_boards() -> None:
    text = server.INSTRUCTIONS.lower()
    assert "board" in text
    assert "create_board" in text
    assert "list_boards" in text


@pytest.mark.anyio
async def test_post_plan_forward_refs_blocking_and_force_over_mcp() -> None:
    async with Client(server.mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert "post_plan" in names

        planned = await client.call_tool(
            "post_plan",
            {
                "agent": "lead",
                "tasks": [
                    {"title": "server", "key": "server", "depends_on": ["core"]},
                    {"title": "core", "key": "core", "priority": 1},
                ],
            },
        )
        server_task, core_task = planned.structured_content["tasks"]
        assert server_task["key"] == "server"
        assert server_task["depends_on"] == [core_task["id"]]
        assert server_task["ready"] is False
        assert [b["id"] for b in server_task["blocked_by"]] == [core_task["id"]]
        assert core_task["dependents"] == [server_task["id"]]
        assert core_task["ready"] is True

        bad = await client.call_tool(
            "post_plan",
            {"agent": "lead", "tasks": [{"title": "x", "depends_on": ["nope"]}]},
        )
        assert "error" in bad.structured_content

        first = await client.call_tool("claim_next_task", {"agent": "w1"})
        assert first.structured_content["task"]["id"] == core_task["id"]
        nothing = await client.call_tool("claim_next_task", {"agent": "w2"})
        assert nothing.structured_content["task"] is None

        refused = await client.call_tool(
            "claim_task", {"agent": "w2", "task_id": server_task["id"]}
        )
        assert "blocked" in refused.structured_content["error"]

        forced = await client.call_tool(
            "claim_task",
            {"agent": "w2", "task_id": server_task["id"], "force": True},
        )
        content = forced.structured_content
        assert content["task"]["claimed_by"] == "w2"
        assert [d["id"] for d in content["dependencies"]] == [core_task["id"]]


@pytest.mark.anyio
async def test_completing_dependency_notifies_dependent_claimer() -> None:
    async with Client(server.mcp) as client:
        core = (
            await client.call_tool(
                "post_task", {"agent": "lead", "title": "core", "key": "core"}
            )
        ).structured_content["task"]
        dependent = (
            await client.call_tool(
                "post_task",
                {"agent": "lead", "title": "server", "depends_on": ["core"]},
            )
        ).structured_content["task"]
        assert dependent["depends_on"] == [core["id"]]

        await client.call_tool("claim_task", {"agent": "w1", "task_id": core["id"]})
        await client.call_tool(
            "claim_task",
            {"agent": "w2", "task_id": dependent["id"], "force": True},
        )
        await client.call_tool("read_inbox", {"agent": "w2"})

        await client.call_tool(
            "complete_task",
            {"agent": "w1", "task_id": core["id"], "result": "API in place"},
        )
        inbox = (
            await client.call_tool("read_inbox", {"agent": "w2"})
        ).structured_content["inbox"]
        unblocked = [p for p in inbox if p["kind"] == "unblocked"]
        assert len(unblocked) == 1
        assert unblocked[0]["task_id"] == dependent["id"]
        assert "API in place" in unblocked[0]["body"]
        assert "still blocked" not in unblocked[0]["body"]


def test_instructions_mention_dependencies() -> None:
    text = server.INSTRUCTIONS
    for word in ("key", "depends_on", "post_plan", "force", "ready"):
        assert word in text


@pytest.fixture
def fast_wait_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "WAIT_POLL_S", 0.02)


@pytest.mark.anyio
async def test_wait_for_does_not_block_other_tool_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A long poll interval: if the wait slept on the event loop's thread, the
    # calls below would stall for up to a full interval.
    monkeypatch.setattr(server, "WAIT_POLL_S", 1.0)
    async with Client(server.mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert "wait_for" in names
        task = (
            await client.call_tool("post_task", {"agent": "lead", "title": "core"})
        ).structured_content["task"]
        await client.call_tool("claim_task", {"agent": "w1", "task_id": task["id"]})

        waited: dict[str, object] = {}
        other_call_took: list[float] = []

        async def waiter() -> None:
            res = await client.call_tool(
                "wait_for",
                {"agent": "w2", "task_id": task["id"], "timeout_s": 10},
            )
            waited.update(res.structured_content)

        with anyio.fail_after(8):
            async with anyio.create_task_group() as tg:
                tg.start_soon(waiter)
                await anyio.sleep(0.3)
                assert not waited, "wait_for returned before the task was done"
                start = time.monotonic()
                listed = await client.call_tool("list_tasks", {"agent": "w1"})
                assert listed.structured_content["tasks"][0]["id"] == task["id"]
                await client.call_tool(
                    "complete_task",
                    {"agent": "w1", "task_id": task["id"], "result": "landed"},
                )
                other_call_took.append(time.monotonic() - start)

        assert other_call_took[0] < 0.5
        assert waited["satisfied"] is True
        assert waited["task"]["result"] == "landed"  # type: ignore[index]
        assert any(p["body"] == "landed" for p in waited["inbox"])  # type: ignore[union-attr]


@pytest.mark.anyio
async def test_wait_for_board_any_ready_and_timeout_over_mcp(
    fast_wait_poll: None,
) -> None:
    async with Client(server.mcp) as client:
        await client.call_tool("create_board", {"agent": "lead", "name": "ui"})
        empty = (
            await client.call_tool(
                "wait_for",
                {"agent": "w2", "board": "ui", "until": "any_ready", "timeout_s": 0.1},
            )
        ).structured_content
        assert empty["satisfied"] is False
        assert empty["task"] is None
        assert "inbox" in empty

        await client.call_tool(
            "post_task", {"agent": "lead", "title": "button", "board": "ui"}
        )
        ready = (
            await client.call_tool(
                "wait_for",
                {"agent": "w2", "board": "ui", "until": "any_ready", "timeout_s": 5},
            )
        ).structured_content
        assert ready["satisfied"] is True
        assert ready["task"]["title"] == "button"
        assert [p["board"] for p in ready["inbox"]] == ["ui"]

        bad = (
            await client.call_tool(
                "wait_for", {"agent": "w2", "board": "ui", "until": "done"}
            )
        ).structured_content
        assert "board wait" in bad["error"]


def test_instructions_tell_agents_to_wait_instead_of_polling() -> None:
    text = server.INSTRUCTIONS
    assert "wait_for" in text
    assert "instead of" in text


@pytest.mark.anyio
async def test_review_flow_over_mcp() -> None:
    async with Client(server.mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"approve_task", "request_changes"} <= names

        core = (
            await client.call_tool(
                "post_task",
                {"agent": "lead", "title": "core", "key": "core", "needs_review": True},
            )
        ).structured_content["task"]
        assert core["needs_review"] is True
        dep = (
            await client.call_tool(
                "post_plan",
                {
                    "agent": "lead",
                    "tasks": [
                        {
                            "title": "server",
                            "depends_on": ["core"],
                            "needs_review": True,
                        }
                    ],
                },
            )
        ).structured_content["tasks"][0]
        assert dep["needs_review"] is True

        await client.call_tool("claim_task", {"agent": "author", "task_id": core["id"]})
        in_review = (
            await client.call_tool(
                "complete_task",
                {"agent": "author", "task_id": core["id"], "result": "v1"},
            )
        ).structured_content["task"]
        assert in_review["status"] == "review"

        own = (
            await client.call_tool(
                "claim_next_task", {"agent": "author", "role": "review"}
            )
        ).structured_content
        assert own["task"] is None
        assert "review" in own["note"]

        got = (
            await client.call_tool(
                "claim_next_task", {"agent": "rev", "role": "review"}
            )
        ).structured_content
        assert got["task"]["id"] == core["id"]
        assert got["role"] == "review"

        back = (
            await client.call_tool(
                "request_changes",
                {"agent": "rev", "task_id": core["id"], "notes": "add tests"},
            )
        ).structured_content["task"]
        assert back["status"] == "open"
        author_inbox = (
            await client.call_tool("read_inbox", {"agent": "author"})
        ).structured_content["inbox"]
        assert any(
            p["kind"] == "changes_requested" and "add tests" in p["body"]
            for p in author_inbox
        )

        await client.call_tool("claim_task", {"agent": "author", "task_id": core["id"]})
        await client.call_tool(
            "complete_task", {"agent": "author", "task_id": core["id"], "result": "v2"}
        )
        await client.call_tool("claim_next_task", {"agent": "rev", "role": "review"})
        wrong = (
            await client.call_tool(
                "approve_task", {"agent": "author", "task_id": core["id"]}
            )
        ).structured_content
        assert "being reviewed by rev" in wrong["error"]
        done = (
            await client.call_tool(
                "approve_task", {"agent": "rev", "task_id": core["id"], "notes": "ok"}
            )
        ).structured_content["task"]
        assert done["status"] == "done"
        assert done["reviewed_by"] == "rev"

        nxt = (
            await client.call_tool("claim_next_task", {"agent": "w"})
        ).structured_content
        assert nxt["task"]["id"] == dep["id"]
        bad = (
            await client.call_tool("claim_next_task", {"agent": "w", "role": "boss"})
        ).structured_content
        assert "invalid role" in bad["error"]


def test_instructions_describe_review() -> None:
    text = server.INSTRUCTIONS
    for word in ("needs_review", 'role="review"', "approve_task", "request_changes"):
        assert word in text


@pytest.mark.anyio
async def test_pause_drain_and_resume_over_mcp(fast_wait_poll: None) -> None:
    async with Client(server.mcp) as client:

        async def call(tool: str, **args: object) -> dict:  # type: ignore[type-arg]
            res = await client.call_tool(tool, args)
            assert res.structured_content is not None
            return res.structured_content

        a = (await call("post_task", agent="lead", title="a"))["task"]
        await call("post_task", agent="lead", title="b")
        await call("claim_task", agent="w1", task_id=a["id"])

        paused = await call("pause_board", agent="lead", reason="deploy")
        assert paused["boards"][0]["in_flight"] == 1

        nothing = await call("claim_next_task", agent="w2")
        assert nothing["task"] is None
        assert nothing["paused"] is True
        assert "deploy" in nothing["note"]
        assert any(p["kind"] == "paused" for p in nothing["inbox"])

        early = await call("wait_for", agent="w2", until="any_ready", timeout_s=5)
        assert early["satisfied"] is False
        assert early["paused"] is True

        await call("complete_task", agent="w1", task_id=a["id"], result="ok")
        drained = await call("wait_for", agent="lead", until="drained", timeout_s=5)
        assert drained["satisfied"] is True

        boards = (await call("list_boards", agent="lead"))["boards"]
        assert boards[0]["paused"] is True

        await call("resume_board", agent="lead")
        got = await call("claim_next_task", agent="w2")
        assert got["task"]["title"] == "b"


def test_instructions_explain_pausing() -> None:
    for word in ("pause_board", "resume_board", "drained"):
        assert word in server.INSTRUCTIONS


@pytest.mark.anyio
async def test_raise_signal_unblocks_signal_dependent_over_mcp() -> None:
    async with Client(server.mcp) as client:
        assert "raise_signal" in {t.name for t in (await client.list_tools()).tools}
        api = (
            await client.call_tool(
                "post_task", {"agent": "lead", "title": "api", "key": "api"}
            )
        ).structured_content["task"]
        dep = (
            await client.call_tool(
                "post_task",
                {"agent": "lead", "title": "client", "depends_on": ["api:api-ready"]},
            )
        ).structured_content["task"]
        assert dep["ready"] is False
        assert dep["signal_deps"][0]["signal"] == "api-ready"
        await client.call_tool("claim_task", {"agent": "w1", "task_id": api["id"]})
        nothing = (
            await client.call_tool("claim_next_task", {"agent": "w2"})
        ).structured_content
        assert nothing["task"] is None

        raised = (
            await client.call_tool(
                "raise_signal",
                {
                    "agent": "w1",
                    "task_id": api["id"],
                    "name": "api-ready",
                    "note": "Board.foo() is in",
                },
            )
        ).structured_content
        assert raised["already_raised"] is False
        assert raised["task"]["signals"][0]["name"] == "api-ready"

        claimed = (
            await client.call_tool("claim_next_task", {"agent": "w2"})
        ).structured_content
        assert claimed["task"]["id"] == dep["id"]
        (upstream,) = claimed["dependencies"]
        assert upstream["signal"] == "api-ready"
        assert upstream["raised"] is True
        assert upstream["signal_note"] == "Board.foo() is in"
        assert any(
            p["kind"] == "unblocked" and p["task_id"] == dep["id"]
            for p in claimed["inbox"]
        )

        refused = (
            await client.call_tool(
                "raise_signal",
                {"agent": "w2", "task_id": api["id"], "name": "other"},
            )
        ).structured_content
        assert "do not hold" in refused["error"]


@pytest.mark.anyio
async def test_wait_for_signal_over_mcp(fast_wait_poll: None) -> None:
    async with Client(server.mcp) as client:
        api = (
            await client.call_tool("post_task", {"agent": "lead", "title": "api"})
        ).structured_content["task"]
        await client.call_tool("claim_task", {"agent": "w1", "task_id": api["id"]})
        waited: dict[str, object] = {}

        async def waiter() -> None:
            res = await client.call_tool(
                "wait_for",
                {
                    "agent": "w2",
                    "task_id": api["id"],
                    "until": "signal",
                    "signal": "api-ready",
                    "timeout_s": 5,
                },
            )
            waited.update(res.structured_content)

        with anyio.fail_after(8):
            async with anyio.create_task_group() as tg:
                tg.start_soon(waiter)
                await anyio.sleep(0.1)
                assert not waited
                await client.call_tool(
                    "raise_signal",
                    {"agent": "w1", "task_id": api["id"], "name": "api-ready"},
                )

        assert waited["satisfied"] is True
        assert waited["task"]["signals"][0]["name"] == "api-ready"  # type: ignore[index]

        missing = (
            await client.call_tool(
                "wait_for", {"agent": "w2", "task_id": api["id"], "until": "signal"}
            )
        ).structured_content
        assert "signal" in missing["error"]


def test_instructions_describe_ready_signals() -> None:
    text = server.INSTRUCTIONS
    assert "Ready signals" in text
    for word in ("raise_signal", "key:signal", 'until="signal"', "force"):
        assert word in text


def test_show_line_lists_signal_blockers(tmp_path: Path) -> None:
    b = Board(tmp_path / "show.db")
    api = b.post_task("lead", "api", key="api")["task"]
    other = b.post_task("lead", "other")["task"]
    dep = b.post_task("lead", "d", depends_on=["api:api-ready", other["id"]])["task"]

    line = _task_line(dep)

    assert f"blocked by #{other['id']},#{api['id']}:api-ready" in line


@pytest.mark.anyio
async def test_board_instructions_over_mcp() -> None:
    async with Client(server.mcp) as client:
        await client.call_tool(
            "create_board",
            {"agent": "lead", "name": "rfc", "instructions": "use a worktree"},
        )
        await client.call_tool(
            "update_board",
            {"agent": "lead", "board": "rfc", "instructions": "never merge"},
        )
        await client.call_tool(
            "post_task", {"agent": "lead", "title": "pr", "board": "rfc"}
        )
        claimed = await client.call_tool(
            "claim_next_task", {"agent": "w", "board": "rfc"}
        )
        assert claimed.structured_content["board_instructions"] == "never merge"

        missing = await client.call_tool(
            "update_board", {"agent": "lead", "board": "nope", "instructions": "x"}
        )
        assert "error" in missing.structured_content


@pytest.mark.anyio
async def test_follow_ups_and_post_kinds_over_mcp() -> None:
    async with Client(server.mcp) as client:
        made = await client.call_tool("post_task", {"agent": "lead", "title": "pr"})
        task_id = made.structured_content["task"]["id"]
        await client.call_tool("claim_task", {"agent": "w", "task_id": task_id})

        q = await client.call_tool(
            "post",
            {"agent": "w", "task_id": task_id, "body": "ok?", "kind": "question"},
        )
        assert "error" not in q.structured_content
        bad = await client.call_tool(
            "post", {"agent": "w", "task_id": task_id, "body": "x", "kind": "nope"}
        )
        assert "invalid post kind" in bad.structured_content["error"]

        spawned = await client.call_tool(
            "post_task", {"agent": "w", "title": "side bug", "from_task": task_id}
        )
        assert spawned.structured_content["task"]["spawned_from"] == task_id

        done = await client.call_tool(
            "complete_task",
            {
                "agent": "w",
                "task_id": task_id,
                "result": "done",
                "follow_ups": [{"title": "later"}],
            },
        )
        assert len(done.structured_content["task"]["follow_ups"]) == 2


@pytest.mark.anyio
async def test_archive_and_unarchive_board_over_mcp() -> None:
    async with Client(server.mcp) as client:

        async def call(tool: str, **args: object) -> dict:  # type: ignore[type-arg]
            res = await client.call_tool(tool, args)
            assert res.structured_content is not None
            return res.structured_content

        await call("create_board", agent="lead", name="old")
        archived = await call("archive_board", agent="lead", board="old")
        assert archived["board"]["archived"] is True
        boards = (await call("list_boards", agent="lead"))["boards"]
        assert {b["name"]: b["archived"] for b in boards}["old"] is True

        refused = await call("archive_board", agent="lead", board="main")
        assert "cannot be archived" in refused["error"]

        back = await call("unarchive_board", agent="lead", board="old")
        assert back["board"]["archived"] is False


@pytest.mark.anyio
async def test_release_pause_resume_and_reopen_over_mcp() -> None:
    async with Client(server.mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"pause_task", "resume_task", "reopen_task"} <= names

        task_id = (
            await client.call_tool("post_task", {"agent": "lead", "title": "x"})
        ).structured_content["task"]["id"]
        await client.call_tool("claim_task", {"agent": "w", "task_id": task_id})

        parked = await client.call_tool(
            "release_task",
            {"agent": "w", "task_id": task_id, "reason": "blocked", "pause": True},
        )
        assert parked.structured_content["task"]["paused"] is True

        nothing = await client.call_tool("claim_next_task", {"agent": "w"})
        assert nothing.structured_content["task"] is None

        refused = await client.call_tool(
            "claim_task", {"agent": "w", "task_id": task_id}
        )
        assert "resume_task" in refused.structured_content["error"]

        resumed = await client.call_tool(
            "resume_task", {"agent": "lead", "task_id": task_id}
        )
        assert resumed.structured_content["task"]["ready"] is True

        paused = await client.call_tool(
            "pause_task", {"agent": "lead", "task_id": task_id, "reason": "hold"}
        )
        assert paused.structured_content["task"]["pause"]["reason"] == "hold"

        await client.call_tool(
            "abandon_task", {"agent": "lead", "task_id": task_id, "reason": "no"}
        )
        reopened = await client.call_tool(
            "reopen_task",
            {"agent": "lead", "task_id": task_id, "reason": "yes", "pause": True},
        )
        task = reopened.structured_content["task"]
        assert task["status"] == "open" and task["paused"] is True


@pytest.mark.anyio
async def test_request_input_and_wait_for_the_answer_over_mcp(
    fast_wait_poll: None,
) -> None:
    async with Client(server.mcp) as client:
        task_id = (
            await client.call_tool("post_task", {"agent": "lead", "title": "x"})
        ).structured_content["task"]["id"]
        await client.call_tool("claim_task", {"agent": "w", "task_id": task_id})

        flagged = await client.call_tool(
            "request_input",
            {"agent": "w", "task_id": task_id, "question": "Which region?"},
        )
        task = flagged.structured_content["task"]
        assert task["awaiting_input"] is True
        assert task["input_request"]["question"] == "Which region?"

        async def answer_soon() -> None:
            await anyio.sleep(0.05)
            await anyio.to_thread.run_sync(
                lambda: server.board().reply("human", task_id, "ap-southeast-2")
            )

        async with anyio.create_task_group() as tg:
            tg.start_soon(answer_soon)
            waited = await client.call_tool(
                "wait_for",
                {
                    "agent": "w",
                    "task_id": task_id,
                    "until": "answered",
                    "timeout_s": 5,
                },
            )
        out = waited.structured_content
        assert out["satisfied"] is True
        assert out["answer"]["body"] == "ap-southeast-2"
        assert any(p["kind"] == "answer" for p in out["inbox"])

        missing = await client.call_tool(
            "request_input", {"agent": "w", "task_id": task_id, "question": ""}
        )
        assert "needs a question" in missing.structured_content["error"]
