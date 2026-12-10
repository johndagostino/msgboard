from __future__ import annotations

from pathlib import Path

import pytest
from mcp.client import Client

from msgboard import server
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
