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
