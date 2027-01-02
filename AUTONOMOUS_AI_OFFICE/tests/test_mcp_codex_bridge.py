from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from importlib import import_module
from pathlib import Path
from uuid import UUID

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer
from pydantic import SecretStr

from app import database
from app.codex_bridge import (
    BridgePaths,
    BridgeTask,
    BridgeTaskResult,
    FileTaskQueue,
    LocalCodexBridge,
    _task_digest,
)
from app.config import settings


def _subprocess_env():
    child_env = os.environ.copy()
    project_root = str(Path(__file__).resolve().parents[1])
    existing_pythonpath = child_env.get("PYTHONPATH")

    child_env["PYTHONPATH"] = (
        project_root + os.pathsep + existing_pythonpath
        if existing_pythonpath
        else project_root
    )
    return child_env


TEST_TOKEN = "mcp-bridge-test-token-" + "x" * 32
TEST_TASK_ID = str(UUID(int=94821))
MCP_URL = "http://127.0.0.1:8001"
BRIDGE_TOOL_NAMES = (
    "bridge_submit_task",
    "bridge_task_status",
    "bridge_task_result",
)


def _setup(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "isolated.sqlite"))
    monkeypatch.setattr(settings, "owner_token", SecretStr(TEST_TOKEN))
    server_module = import_module("app.mcp_server")
    queue = FileTaskQueue(BridgePaths(tmp_path / "project"))
    monkeypatch.setattr(server_module, "bridge_queue", queue)
    database.init_db()

    # A fresh StreamableHTTP manager is required for each in-process test server.
    # Register the actual production tool functions and the existing auth middleware.
    test_server = MCPServer(name="Codex bridge test", version="test")
    for name in BRIDGE_TOOL_NAMES:
        test_server.tool()(getattr(server_module, name))
    test_app = server_module.OwnerTokenMiddleware(
        test_server.streamable_http_app(host="127.0.0.1")
    )
    return server_module, queue, test_server, test_app


def _with_client(server, asgi_app, operation):
    async def run():
        async with server.session_manager.run():
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=asgi_app),
                base_url=MCP_URL,
                headers={"X-Owner-Token": TEST_TOKEN},
            ) as http_client:
                transport = streamable_http_client(
                    f"{MCP_URL}/mcp",
                    http_client=http_client,
                )
                async with Client(transport) as client:
                    return await operation(client)

    return asyncio.run(run())


def _call_tool(server, asgi_app, tool_name: str, arguments: dict):
    async def operation(client):
        return await client.call_tool(tool_name, arguments)

    return _with_client(server, asgi_app, operation)


def _structured(result):
    assert not result.is_error
    if result.structured_content is not None:
        return result.structured_content
    text_items = [item.text for item in result.content if getattr(item, "text", None)]
    assert text_items
    return json.loads(text_items[-1])


def test_bridge_submit_creates_queued_task_without_running_agents(monkeypatch, tmp_path):
    server_module, queue, server, asgi_app = _setup(monkeypatch, tmp_path)
    run_calls = []
    monkeypatch.setattr(server_module.orchestrator, "run_task", lambda task_id: run_calls.append(task_id))

    data = _structured(
        _call_tool(
            server,
            asgi_app,
            "bridge_submit_task",
            {
                "task_id": TEST_TASK_ID,
                "title": "Review a local source file",
                "description": "Inspect it in a temporary workspace.",
            },
        )
    )

    assert data["task_id"] == TEST_TASK_ID
    assert data["status"] == "queued"
    assert data["requires_local_approval"] is True
    assert run_calls == []
    assert isinstance(queue.get(UUID(TEST_TASK_ID)), BridgeTask)
    with database.connect() as conn:
        saved = conn.execute("SELECT id, status FROM tasks WHERE id = ?", (TEST_TASK_ID,)).fetchone()
    assert saved["id"] == TEST_TASK_ID
    assert saved["status"] == "queued"


def test_bridge_submission_is_idempotent_and_conflicting_payload_is_rejected(
    monkeypatch, tmp_path
):
    _module, _queue, server, asgi_app = _setup(monkeypatch, tmp_path)
    arguments = {
        "task_id": TEST_TASK_ID,
        "title": "One task",
        "description": "The same payload on retry.",
    }

    async def sequence(client):
        first = await client.call_tool("bridge_submit_task", arguments)
        second = await client.call_tool("bridge_submit_task", arguments)
        conflict = await client.call_tool(
            "bridge_submit_task", {**arguments, "title": "Different payload"}
        )
        return first, second, conflict

    first, second, conflict = map(_structured, _with_client(server, asgi_app, sequence))

    assert first["task_id"] == second["task_id"] == TEST_TASK_ID
    assert second["status"] == "queued"
    assert conflict["error"] == "duplicate_task_conflict"
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1


def test_bridge_status_reports_processing_after_local_atomic_claim(monkeypatch, tmp_path):
    _module, queue, server, asgi_app = _setup(monkeypatch, tmp_path)

    async def flow(client):
        await client.call_tool(
            "bridge_submit_task",
            {
                "task_id": TEST_TASK_ID,
                "title": "Status test",
                "description": "Wait for a local worker.",
            },
        )
        assert queue.claim(UUID(TEST_TASK_ID)) is not None
        return await client.call_tool("bridge_task_status", {"task_id": TEST_TASK_ID})

    result = _structured(_with_client(server, asgi_app, flow))

    assert result["task_id"] == TEST_TASK_ID
    assert result["status"] == "processing"
    assert result["result_ready"] is False


def test_sqlite_bridge_claim_allows_only_one_concurrent_execution(monkeypatch, tmp_path):
    server_module, _queue, server, asgi_app = _setup(monkeypatch, tmp_path)

    async def submit(client):
        return await client.call_tool(
            "bridge_submit_task",
            {
                "task_id": TEST_TASK_ID,
                "title": "Atomic DB claim",
                "description": "Only one local execution may claim this task.",
            },
        )

    _with_client(server, asgi_app, submit)
    gate = threading.Barrier(3)
    outcomes = []

    def claim():
        gate.wait()
        outcomes.append(server_module.orchestrator.claim_bridge_task(TEST_TASK_ID))

    workers = [threading.Thread(target=claim) for _ in range(2)]
    for worker in workers:
        worker.start()
    gate.wait()
    for worker in workers:
        worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert sum(outcomes) == 1


def _recover_bridge_state(server_module, queue):
    def load_state(task_id):
        saved = server_module.orchestrator.get_task(str(task_id))
        return saved["task"] if saved is not None else None

    def save_result(result):
        return server_module.orchestrator.record_bridge_result(
            str(result.task_id), result.status, result.summary, result.error_code
        )

    return LocalCodexBridge(task_queue=queue).recover_stale_tasks(
        load_state, save_result
    )


def test_recovery_requeues_file_claim_when_database_claim_never_committed(
    monkeypatch, tmp_path
):
    server_module, queue, _server, _asgi_app = _setup(monkeypatch, tmp_path)
    task = BridgeTask(
        task_id=UUID(TEST_TASK_ID),
        title="Recover queued file claim",
        description="The DB transaction never moved this task from queued.",
    )
    queue.submit(task)
    server_module.orchestrator.create_task(
        task.title, task.description, task_id=TEST_TASK_ID
    )
    assert queue.claim(task.task_id) == task

    _recover_bridge_state(server_module, queue)

    assert queue.get(task.task_id) == task
    assert (queue.paths.incoming / f"{task.task_id}.json").exists()
    assert not (queue.paths.processing / f"{task.task_id}.json").exists()
    assert server_module.orchestrator.get_task(TEST_TASK_ID)["task"]["status"] == "queued"


def test_recovery_marks_interrupted_database_claim_failed_idempotently(
    monkeypatch, tmp_path
):
    server_module, queue, _server, _asgi_app = _setup(monkeypatch, tmp_path)
    task = BridgeTask(
        task_id=UUID(TEST_TASK_ID),
        title="Recover interrupted execution",
        description="An in-progress DB claim must not execute twice after a crash.",
    )
    queue.submit(task)
    server_module.orchestrator.create_task(
        task.title, task.description, task_id=TEST_TASK_ID
    )
    assert queue.claim(task.task_id) == task
    assert server_module.orchestrator.claim_bridge_task(TEST_TASK_ID)

    _recover_bridge_state(server_module, queue)
    _recover_bridge_state(server_module, queue)

    result = queue.get(task.task_id)
    saved = server_module.orchestrator.get_task(TEST_TASK_ID)
    assert isinstance(result, BridgeTaskResult)
    assert result.status == "failed"
    assert result.error_code == "worker_interrupted"
    assert saved["task"]["status"] == "failed"
    assert sum(event["event_type"] == "TASK_FAILED" for event in saved["events"]) == 1
    assert not (queue.paths.processing / f"{task.task_id}.json").exists()


def test_recovery_closes_orphaned_processing_record_without_database_task(tmp_path):
    queue = FileTaskQueue(BridgePaths(tmp_path / "project"))
    task = BridgeTask(
        task_id=UUID(TEST_TASK_ID),
        title="Recover orphaned bridge record",
        description="A missing SQLite row must not leave a rerunnable processing file.",
    )
    queue.submit(task)
    assert queue.claim(task.task_id) == task

    bridge = LocalCodexBridge(task_queue=queue)
    recovered = bridge.recover_stale_tasks(lambda _task_id: None, lambda _result: False)

    result = queue.get(task.task_id)
    assert isinstance(result, BridgeTaskResult)
    assert result.status == "failed"
    assert result.error_code == "database_task_missing"
    assert not (queue.paths.processing / f"{task.task_id}.json").exists()
    assert (queue.paths.failed / f"{task.task_id}.json").exists()
    assert str(task.task_id) in recovered

    bridge.recover_stale_tasks(lambda _task_id: None, lambda _result: False)
    assert queue.get(task.task_id) == result


def test_recovery_does_not_touch_task_with_active_execution_lease(monkeypatch, tmp_path):
    server_module, queue, _server, _asgi_app = _setup(monkeypatch, tmp_path)
    task = BridgeTask(
        task_id=UUID(TEST_TASK_ID),
        title="Protect live worker",
        description="A live lease must be left alone during recovery.",
    )
    queue.submit(task)
    server_module.orchestrator.create_task(
        task.title, task.description, task_id=TEST_TASK_ID
    )
    assert queue.claim(task.task_id) == task
    assert server_module.orchestrator.claim_bridge_task(TEST_TASK_ID)
    lease_script = (
        "import sys; from pathlib import Path; from uuid import UUID; "
        "from app.codex_bridge import BridgePaths,FileTaskQueue; "
        "q=FileTaskQueue(BridgePaths(Path(sys.argv[1]))); "
        "lease=q.execution_lease(UUID(sys.argv[2]), wait=False); lease.__enter__(); "
        "print('leased',flush=True); sys.stdin.buffer.read(1); lease.__exit__(None,None,None)"
    )
    worker = subprocess.Popen(
        [sys.executable, "-c", lease_script, str(queue.paths.project_root), TEST_TASK_ID],
        cwd=tmp_path,
        env=_subprocess_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
    )
    try:
        assert worker.stdout.readline().strip() == b"leased"
        _recover_bridge_state(server_module, queue)
        assert server_module.orchestrator.get_task(TEST_TASK_ID)["task"]["status"] == "in_progress"
        assert queue.get(task.task_id) == task
    finally:
        if worker.stdin and not worker.stdin.closed:
            try:
                worker.stdin.write(b"x")
                worker.stdin.flush()
            except OSError:
                pass
            finally:
                worker.stdin.close()
        worker.wait(timeout=10)

    _recover_bridge_state(server_module, queue)
    assert server_module.orchestrator.get_task(TEST_TASK_ID)["task"]["status"] == "failed"


def test_bridge_result_is_readable_but_patch_content_is_not_exposed(monkeypatch, tmp_path):
    server_module, queue, server, asgi_app = _setup(monkeypatch, tmp_path)
    patch_secret = "PATCH_ONLY_SECRET_SENTINEL"

    async def flow(client):
        await client.call_tool(
            "bridge_submit_task",
            {
                "task_id": TEST_TASK_ID,
                "title": "Result test",
                "description": "Complete and report safely.",
            },
        )
        assert server_module.orchestrator.claim_bridge_task(TEST_TASK_ID)
        task = queue.claim(UUID(TEST_TASK_ID))
        queue.write_patch(UUID(TEST_TASK_ID), patch_secret.encode("ascii"))
        queue.finish(
            task,
            BridgeTaskResult(
                task_id=task.task_id,
                request_digest=_task_digest(task),
                status="completed",
                summary="Codex finished. Review the local patch before applying it.",
                changed_files=["app/example.py"],
                patch_available=True,
            ),
        )
        result = await client.call_tool("bridge_task_result", {"task_id": TEST_TASK_ID})
        status = await client.call_tool("bridge_task_status", {"task_id": TEST_TASK_ID})
        return result, status

    result, status = map(_structured, _with_client(server, asgi_app, flow))

    assert result["status"] == "completed"
    assert result["patch_available"] is True
    assert patch_secret not in str(result)
    assert status["status"] == "completed"
    assert status["result_ready"] is True
    with database.connect() as conn:
        saved = conn.execute("SELECT status, result FROM tasks WHERE id = ?", (TEST_TASK_ID,)).fetchone()
        events = conn.execute(
            "SELECT event_type FROM events WHERE task_id = ? ORDER BY id", (TEST_TASK_ID,)
        ).fetchall()
    assert saved["status"] == "review"
    assert saved["result"] == result["summary"]
    assert [event["event_type"] for event in events] == [
        "TASK_CREATED",
        "TASK_CLAIMED",
        "CODEX_STARTED",
        "CODEX_RESULT_READY",
    ]


def test_failed_bridge_result_updates_task_and_failure_event_once(monkeypatch, tmp_path):
    server_module, queue, server, asgi_app = _setup(monkeypatch, tmp_path)

    async def flow(client):
        await client.call_tool(
            "bridge_submit_task",
            {
                "task_id": TEST_TASK_ID,
                "title": "Failure test",
                "description": "Fail without leaking process details.",
            },
        )
        assert server_module.orchestrator.claim_bridge_task(TEST_TASK_ID)
        task = queue.claim(UUID(TEST_TASK_ID))
        queue.finish(
            task,
            BridgeTaskResult(
                task_id=task.task_id,
                request_digest=_task_digest(task),
                status="failed",
                summary="Codex task failed. Inspect local logs and workspace state.",
                error_code="codex_failed",
            ),
        )
        first = await client.call_tool("bridge_task_result", {"task_id": TEST_TASK_ID})
        second = await client.call_tool("bridge_task_result", {"task_id": TEST_TASK_ID})
        return first, second

    _first, _second = map(_structured, _with_client(server, asgi_app, flow))

    with database.connect() as conn:
        saved = conn.execute("SELECT status FROM tasks WHERE id = ?", (TEST_TASK_ID,)).fetchone()
        failed_count = conn.execute(
            "SELECT COUNT(*) FROM events WHERE task_id = ? AND event_type = 'TASK_FAILED'",
            (TEST_TASK_ID,),
        ).fetchone()[0]
    assert saved["status"] == "failed"
    assert failed_count == 1


def test_local_fake_run_claims_and_records_existing_office_task(monkeypatch, tmp_path):
    server_module, queue, server, asgi_app = _setup(monkeypatch, tmp_path)
    _structured(
        _call_tool(
            server,
            asgi_app,
            "bridge_submit_task",
            {
                "task_id": TEST_TASK_ID,
                "title": "Link local Codex result",
                "description": "Modify only the isolated workspace.",
            },
        )
    )

    class FakeAdapter:
        def execute(self, task, workspace):
            (workspace / "fake_result.txt").write_text("done\n", encoding="utf-8")
            return 0

    bridge = LocalCodexBridge(
        task_queue=queue,
        adapter=FakeAdapter(),
        before_execute=lambda task: server_module.orchestrator.claim_bridge_task(
            str(task.task_id)
        ),
        after_result=lambda task, result: server_module.orchestrator.record_bridge_result(
            str(task.task_id), result.status, result.summary, result.error_code
        ),
    )

    result = bridge.run_task(UUID(TEST_TASK_ID), approve=lambda _task: True)

    assert result.status == "completed"
    with database.connect() as conn:
        saved = conn.execute(
            "SELECT status, assigned_agent FROM tasks WHERE id = ?", (TEST_TASK_ID,)
        ).fetchone()
        events = conn.execute(
            "SELECT event_type FROM events WHERE task_id = ? ORDER BY id", (TEST_TASK_ID,)
        ).fetchall()
    assert saved["status"] == "review"
    assert saved["assigned_agent"] == "CODEX"
    assert [event["event_type"] for event in events] == [
        "TASK_CREATED",
        "TASK_CLAIMED",
        "CODEX_STARTED",
        "CODEX_RESULT_READY",
    ]


def test_bridge_tools_do_not_expose_remote_approval_or_execution(monkeypatch, tmp_path):
    server_module, _queue, server, asgi_app = _setup(monkeypatch, tmp_path)

    async def list_names(client):
        response = await client.list_tools()
        return {item.name for item in response.tools}

    tool_names = _with_client(server, asgi_app, list_names)

    assert set(BRIDGE_TOOL_NAMES) <= tool_names
    assert not any("approve" in name or "run_task" in name for name in tool_names)
    source = (Path(__file__).resolve().parents[1] / "app" / "mcp_server.py").read_text(
        encoding="utf-8"
    )
    assert "@mcp.tool()\ndef bridge_submit_task" in source
    assert "@mcp.tool()\ndef bridge_task_status" in source
    assert "@mcp.tool()\ndef bridge_task_result" in source


def test_invalid_bridge_task_id_is_rejected_without_queue_or_database_write(
    monkeypatch, tmp_path
):
    _module, queue, server, asgi_app = _setup(monkeypatch, tmp_path)

    result = _structured(
        _call_tool(
            server,
            asgi_app,
            "bridge_submit_task",
            {
                "task_id": "not-a-uuid",
                "title": "Invalid task",
                "description": "This must not be accepted.",
            },
        )
    )

    assert result["error"] == "invalid_task"
    assert list(queue.paths.incoming.glob("*.json")) == []
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
