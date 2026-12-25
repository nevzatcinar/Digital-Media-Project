from __future__ import annotations

import asyncio
import json
from importlib import import_module

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer
from pydantic import SecretStr

from app import database
from app.config import settings


OWNER_TOKEN = "rest-mcp-race-test-" + "x" * 32
MCP_URL = "http://127.0.0.1:8001"
REST_URL = "http://127.0.0.1:8000"


def _setup(monkeypatch: pytest.MonkeyPatch, tmp_path):
    database_path = tmp_path / "cross-channel.sqlite"
    monkeypatch.setattr(settings, "database_path", str(database_path))
    monkeypatch.setattr(settings, "owner_token", SecretStr(OWNER_TOKEN))
    database.init_db()

    from app.main import app as rest_app

    tasks_module = import_module("app.api.tasks")
    server_module = import_module("app.mcp_server")
    assert tasks_module.orchestrator is server_module.orchestrator

    mcp_server = MCPServer(name="Cross-channel cancellation test", version="test")
    mcp_server.tool()(server_module.cancel_task)
    mcp_app = server_module.OwnerTokenMiddleware(
        mcp_server.streamable_http_app(host="127.0.0.1")
    )
    return rest_app, server_module, mcp_server, mcp_app, database_path


def _create_in_progress_root(server_module) -> str:
    task_id = server_module.orchestrator.create_task(
        "Cross-channel cancellation",
        "Test shared cancellation state between REST and MCP.",
    )
    with database.connect() as conn:
        conn.execute(
            "UPDATE tasks SET status = 'in_progress' WHERE id = ?",
            (task_id,),
        )
    return task_id


def _structured(result) -> dict:
    assert not result.is_error
    if result.structured_content is not None:
        return result.structured_content
    text_items = [item.text for item in result.content if getattr(item, "text", None)]
    assert text_items
    return json.loads(text_items[-1])


@pytest.mark.parametrize("first_channel", ["rest", "mcp"])
def test_rest_and_mcp_concurrent_cancel_share_one_atomic_request(
    monkeypatch,
    tmp_path,
    first_channel: str,
) -> None:
    rest_app, server_module, mcp_server, mcp_app, database_path = _setup(
        monkeypatch, tmp_path
    )
    task_id = _create_in_progress_root(server_module)

    async def run_cross_channel_requests():
        both_ready = asyncio.Barrier(2)
        first_started = asyncio.Event()

        async with mcp_server.session_manager.run():
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=rest_app),
                base_url=REST_URL,
                headers={"X-Owner-Token": OWNER_TOKEN},
            ) as rest_client:
                async with httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=mcp_app),
                    base_url=MCP_URL,
                    headers={"X-Owner-Token": OWNER_TOKEN},
                ) as mcp_http_client:
                    transport = streamable_http_client(
                        f"{MCP_URL}/mcp",
                        http_client=mcp_http_client,
                    )
                    async with Client(transport) as mcp_client:
                        async def call_rest():
                            await both_ready.wait()
                            if first_channel == "mcp":
                                await first_started.wait()
                            else:
                                first_started.set()
                            return await rest_client.post(
                                f"/api/tasks/{task_id}/cancel"
                            )

                        async def call_mcp():
                            await both_ready.wait()
                            if first_channel == "rest":
                                await first_started.wait()
                            else:
                                first_started.set()
                            return await mcp_client.call_tool(
                                "cancel_task", {"task_id": task_id}
                            )

                        rest_task = asyncio.create_task(call_rest())
                        mcp_task = asyncio.create_task(call_mcp())
                        rest_result, mcp_result = await asyncio.gather(
                            rest_task,
                            mcp_task,
                        )
                        return rest_result, mcp_result

    rest_result, mcp_result = asyncio.run(run_cross_channel_requests())
    rest_data = rest_result.json()
    mcp_data = _structured(mcp_result)
    results = {"rest": rest_data, "mcp": mcp_data}

    assert str(database_path) == settings.database_path
    assert rest_result.status_code == 202
    assert {result["already_requested"] for result in results.values()} == {
        False,
        True,
    }
    for result in results.values():
        assert result["status"] == "in_progress"
        assert result["cancellation_pending"] is True
        assert OWNER_TOKEN not in str(result)

    root = server_module.orchestrator.get_task(task_id)
    assert root["task"]["status"] == "in_progress"
    assert root["task"]["cancel_requested_at"] is not None
    assert sum(
        event["event_type"] == "TASK_CANCEL_REQUESTED"
        for event in root["events"]
    ) == 1
    assert not any(event["event_type"] == "TASK_CANCELLED" for event in root["events"])
