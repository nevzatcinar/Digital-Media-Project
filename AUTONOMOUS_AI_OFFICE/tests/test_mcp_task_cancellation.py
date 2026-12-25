from __future__ import annotations

import asyncio
import json
from importlib import import_module
from unittest.mock import Mock

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer
from pydantic import SecretStr

from app import database
from app.config import settings
from app.models import TaskPlan


TEST_OWNER_TOKEN = "mcp-cancel-test-" + "x" * 32
MCP_URL = "http://127.0.0.1:8001"


def _new_test_server(server_module):
    server = MCPServer(name="Cancellation test", version="test")
    server.tool()(server_module.cancel_task)
    asgi_app = server_module.OwnerTokenMiddleware(
        server.streamable_http_app(host="127.0.0.1")
    )
    return server, asgi_app


def _setup(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "mcp-cancel.sqlite"))
    monkeypatch.setattr(settings, "owner_token", SecretStr(TEST_OWNER_TOKEN))
    database.init_db()

    server_module = import_module("app.mcp_server")
    server, asgi_app = _new_test_server(server_module)
    return server_module, server, asgi_app


def _with_client(server, asgi_app, operation, *, token: str | None = TEST_OWNER_TOKEN):
    async def run():
        async with server.session_manager.run():
            headers = {} if token is None else {"X-Owner-Token": token}
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=asgi_app),
                base_url=MCP_URL,
                headers=headers,
            ) as http_client:
                transport = streamable_http_client(
                    f"{MCP_URL}/mcp",
                    http_client=http_client,
                )
                async with Client(transport) as client:
                    return await operation(client)

    return asyncio.run(run())


def _call_tool(server, asgi_app, task_id: str, *, token: str | None = TEST_OWNER_TOKEN):
    async def operation(client):
        return await client.call_tool("cancel_task", {"task_id": task_id})

    return _with_client(server, asgi_app, operation, token=token)


def _call_tool_twice(server, asgi_app, task_id: str):
    async def operation(client):
        first = await client.call_tool("cancel_task", {"task_id": task_id})
        second = await client.call_tool("cancel_task", {"task_id": task_id})
        return first, second

    return _with_client(server, asgi_app, operation)


def _structured(result) -> dict:
    assert not result.is_error
    if result.structured_content is not None:
        return result.structured_content
    text_items = [item.text for item in result.content if getattr(item, "text", None)]
    assert text_items
    return json.loads(text_items[-1])


async def _raw_post(asgi_app, *, token: str | None):
    headers = {} if token is None else {"X-Owner-Token": token}
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=asgi_app),
        base_url=MCP_URL,
        headers=headers,
    ) as client:
        return await client.post("/mcp", json={})


def _create_root(server_module, title: str = "Root", description: str = "Root task."):
    return server_module.orchestrator.create_task(title, description)


def _set_status(task_id: str, status: str, *, assigned_agent: str | None = None) -> None:
    with database.connect() as conn:
        if assigned_agent is None:
            conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))
        else:
            conn.execute(
                "UPDATE tasks SET status = ?, assigned_agent = ? WHERE id = ?",
                (status, assigned_agent, task_id),
            )


def _create_child(server_module, root_id: str) -> str:
    _set_status(root_id, "in_progress")
    plan = TaskPlan.model_validate(
        {
            "subtasks": [
                {
                    "key": "child",
                    "title": "Child task",
                    "description": "A child task for the MCP cancellation test.",
                    "agent": "CTO",
                    "priority": 50,
                    "depends_on": [],
                }
            ]
        }
    )
    return server_module.orchestrator.persist_plan(root_id, plan)["child"]


def _task(server_module, task_id: str):
    return server_module.orchestrator.get_task(task_id)


def test_mcp_cancel_tool_cancels_queued_root_idempotently(monkeypatch, tmp_path):
    server_module, server, asgi_app = _setup(monkeypatch, tmp_path)
    root_id = _create_root(server_module)

    first_result, second_result = _call_tool_twice(server, asgi_app, root_id)
    first = _structured(first_result)
    second = _structured(second_result)

    root = _task(server_module, root_id)
    assert first["status"] == second["status"] == "cancelled"
    assert first["cancellation_pending"] is False
    assert second["already_requested"] is True
    assert sum(event["event_type"] == "TASK_CANCELLED" for event in root["events"]) == 1
    assert TEST_OWNER_TOKEN not in str(first) + str(second)


def test_mcp_cancel_tool_requires_owner_token_and_does_not_dispatch(
    monkeypatch, tmp_path
):
    server_module, server, asgi_app = _setup(monkeypatch, tmp_path)
    root_id = _create_root(server_module)
    cancel_spy = Mock(wraps=server_module.orchestrator.cancel_task)
    monkeypatch.setattr(server_module.orchestrator, "cancel_task", cancel_spy)

    for token in (None, "wrong-mcp-owner-" + "y" * 32):
        server, asgi_app = _new_test_server(server_module)
        response = asyncio.run(_raw_post(asgi_app, token=token))
        assert response.status_code == 401
        assert TEST_OWNER_TOKEN not in response.text
        with pytest.raises(Exception) as error:
            _call_tool(server, asgi_app, root_id, token=token)
        assert TEST_OWNER_TOKEN not in str(error.value)

    cancel_spy.assert_not_called()
    assert _task(server_module, root_id)["task"]["status"] == "queued"


def test_mcp_cancel_tool_returns_pending_state_and_is_idempotent(
    monkeypatch, tmp_path
):
    server_module, server, asgi_app = _setup(monkeypatch, tmp_path)
    root_id = _create_root(server_module)
    _set_status(root_id, "in_progress")

    first_result, second_result = _call_tool_twice(server, asgi_app, root_id)
    first = _structured(first_result)
    second = _structured(second_result)

    root = _task(server_module, root_id)
    assert first["status"] == second["status"] == "in_progress"
    assert first["cancellation_pending"] is second["cancellation_pending"] is True
    assert second["already_requested"] is True
    assert root["task"]["cancel_requested_at"] is not None
    assert sum(
        event["event_type"] == "TASK_CANCEL_REQUESTED" for event in root["events"]
    ) == 1
    assert not any(event["event_type"] == "TASK_CANCELLED" for event in root["events"])


def test_mcp_cancel_tool_returns_safe_not_found_error(monkeypatch, tmp_path):
    _server_module, server, asgi_app = _setup(monkeypatch, tmp_path)

    result = _structured(_call_tool(server, asgi_app, "missing-task-id"))

    assert result == {"error": "task_not_found"}
    assert TEST_OWNER_TOKEN not in str(result)


def test_mcp_cancel_tool_rejects_child_task(monkeypatch, tmp_path):
    server_module, server, asgi_app = _setup(monkeypatch, tmp_path)
    root_id = _create_root(server_module)
    child_id = _create_child(server_module, root_id)

    result = _structured(_call_tool(server, asgi_app, child_id))

    assert result == {"error": "cancellation_rejected"}
    assert _task(server_module, child_id)["task"]["status"] == "queued"


@pytest.mark.parametrize("status", ["completed", "review"])
def test_mcp_cancel_tool_rejects_terminal_root(monkeypatch, tmp_path, status):
    server_module, server, asgi_app = _setup(monkeypatch, tmp_path)
    root_id = _create_root(server_module)
    _set_status(root_id, status)

    result = _structured(_call_tool(server, asgi_app, root_id))

    root = _task(server_module, root_id)
    assert result == {"error": "cancellation_rejected"}
    assert root["task"]["status"] == status
    assert root["task"]["cancel_requested_at"] is None
    assert not any(event["event_type"] == "TASK_CANCELLED" for event in root["events"])


def test_mcp_cancel_tool_rejects_bridge_owned_task(monkeypatch, tmp_path):
    server_module, server, asgi_app = _setup(monkeypatch, tmp_path)
    root_id = _create_root(server_module)
    _set_status(root_id, "in_progress", assigned_agent="CODEX")

    result = _structured(_call_tool(server, asgi_app, root_id))

    root = _task(server_module, root_id)
    assert result == {"error": "cancellation_rejected"}
    assert root["task"]["status"] == "in_progress"
    assert root["task"]["cancel_requested_at"] is None


def test_mcp_cancel_tool_schema_has_only_task_id_argument(monkeypatch, tmp_path):
    _server_module, server, asgi_app = _setup(monkeypatch, tmp_path)

    async def list_tools(client):
        return await client.list_tools()

    result = _with_client(server, asgi_app, list_tools)
    tool = next(item for item in result.tools if item.name == "cancel_task")
    schema = getattr(tool, "inputSchema", None)
    if schema is None:
        schema = getattr(tool, "input_schema")
    assert set(schema.get("properties", {})) == {"task_id"}
    assert TEST_OWNER_TOKEN not in str(schema)


def test_mcp_cancel_tool_hides_unexpected_exception_details(monkeypatch, tmp_path):
    server_module, server, asgi_app = _setup(monkeypatch, tmp_path)
    secret_marker = "SQL_PATH_TOKEN_SECRET_MARKER"
    monkeypatch.setattr(
        server_module.orchestrator,
        "cancel_task",
        Mock(side_effect=RuntimeError(f"database path and token: {secret_marker}")),
    )

    result = _structured(_call_tool(server, asgi_app, "any-task"))

    assert result == {"error": "cancellation_failed"}
    assert secret_marker not in str(result)
    assert TEST_OWNER_TOKEN not in str(result)
