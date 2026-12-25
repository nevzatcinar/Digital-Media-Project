from __future__ import annotations

import asyncio
from typing import Iterable

import pytest
from pydantic import SecretStr

from app import database
from app.api import tasks as tasks_module
from app.config import settings
from app.main import app
from app.models import TaskPlan
from app.security.rest_request_guard import MAX_REST_REQUEST_BODY_BYTES


TEST_OWNER_TOKEN = "rest-test-token-" + "x" * 32
MAX_REQUEST_BODY_BYTES = 64 * 1024
assert MAX_REQUEST_BODY_BYTES == MAX_REST_REQUEST_BODY_BYTES
VALID_BODY = b'{"title":"A valid task","description":"A sufficiently long task description"}'


def _prepare_app(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "isolated-rest.sqlite"))
    monkeypatch.setattr(settings, "owner_token", SecretStr(TEST_OWNER_TOKEN))
    database.init_db()

    created_task_ids: list[str] = []
    run_task_calls: list[str] = []
    real_create_task = tasks_module.orchestrator.create_task

    def create_task(title: str, description: str) -> str:
        task_id = real_create_task(title, description)
        created_task_ids.append(task_id)
        return task_id

    def run_task(task_id: str) -> None:
        run_task_calls.append(task_id)

    monkeypatch.setattr(tasks_module.orchestrator, "create_task", create_task)
    monkeypatch.setattr(tasks_module.orchestrator, "run_task", run_task)
    return created_task_ids, run_task_calls


def _set_task_status(task_id: str, status: str, *, assigned_agent: str | None = None) -> None:
    with database.connect() as conn:
        if assigned_agent is None:
            conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))
        else:
            conn.execute(
                "UPDATE tasks SET status = ?, assigned_agent = ? WHERE id = ?",
                (status, assigned_agent, task_id),
            )


def _create_child(root_id: str) -> str:
    _set_task_status(root_id, "in_progress")
    plan = TaskPlan.model_validate(
        {
            "subtasks": [
                {
                    "key": "child",
                    "title": "Child task",
                    "description": "A child task for the REST cancellation test.",
                    "agent": "CTO",
                    "priority": 50,
                    "depends_on": [],
                }
            ]
        }
    )
    return tasks_module.orchestrator.persist_plan(root_id, plan)["child"]


def _asgi_request(
    asgi_app,
    headers: Iterable[tuple[bytes, bytes]],
    body_chunks: list[bytes],
    *,
    disconnect_after_body: bool = False,
    path: str = "/api/tasks",
    method: str = "POST",
) -> tuple[int | None, bytes, int]:
    async def run_request() -> tuple[int | None, bytes, int]:
        events = [
            {
                "type": "http.request",
                "body": chunk,
                "more_body": index < len(body_chunks) - 1
                or (disconnect_after_body and index == len(body_chunks) - 1),
            }
            for index, chunk in enumerate(body_chunks)
        ]
        if not events:
            events = [{"type": "http.request", "body": b"", "more_body": False}]

        receive_calls = 0
        event_index = 0
        sent: list[dict] = []

        async def receive() -> dict:
            nonlocal receive_calls, event_index
            receive_calls += 1
            if event_index < len(events):
                event = events[event_index]
                event_index += 1
                return event
            return {"type": "http.disconnect"}

        async def send(message: dict) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "headers": list(headers),
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }

        await asgi_app(scope, receive, send)
        response_start = next(
            (message for message in sent if message["type"] == "http.response.start"),
            None,
        )
        status = response_start["status"] if response_start else None
        response_body = b"".join(
            message.get("body", b"")
            for message in sent
            if message["type"] == "http.response.body"
        )
        return status, response_body, receive_calls

    return asyncio.run(run_request())


def _headers(*extra: tuple[bytes, bytes]) -> list[tuple[bytes, bytes]]:
    return [
        (b"host", b"testserver"),
        (b"content-type", b"application/json"),
        (b"x-owner-token", TEST_OWNER_TOKEN.encode("ascii")),
        *extra,
    ]


def test_valid_token_and_normal_body_use_real_task_router(monkeypatch, tmp_path) -> None:
    created, ran = _prepare_app(monkeypatch, tmp_path)
    status, body, receive_calls = _asgi_request(
        app,
        _headers((b"content-length", str(len(VALID_BODY)).encode("ascii"))),
        [VALID_BODY],
    )

    assert status == 202
    assert b'"status":"queued"' in body
    assert receive_calls >= 1
    assert len(created) == 1
    assert ran == created
    with database.connect() as conn:
        saved = conn.execute(
            "SELECT title, description, status FROM tasks WHERE id = ?",
            (created[0],),
        ).fetchone()
    assert saved is not None
    assert saved["status"] == "queued"


@pytest.mark.parametrize("token", [None, "wrong-token-" + "y" * 32])
def test_missing_or_wrong_token_rejects_large_body_without_consuming_stream(
    monkeypatch,
    tmp_path,
    token: str | None,
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    headers = [
        (b"host", b"testserver"),
        (b"content-type", b"application/json"),
        (b"content-length", str(MAX_REQUEST_BODY_BYTES + 1).encode("ascii")),
    ]
    if token is not None:
        headers.append((b"x-owner-token", token.encode("ascii")))

    status, _body, receive_calls = _asgi_request(
        app,
        headers,
        [VALID_BODY + b" " * MAX_REQUEST_BODY_BYTES],
    )

    assert status == 401
    assert receive_calls == 0


def test_invalid_owner_configuration_fails_closed_before_body_consumption(
    monkeypatch,
    tmp_path,
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "owner_token", SecretStr("short-token"))

    status, _body, receive_calls = _asgi_request(
        app,
        _headers((b"content-length", str(MAX_REQUEST_BODY_BYTES + 1).encode("ascii"))),
        [VALID_BODY + b" " * MAX_REQUEST_BODY_BYTES],
    )

    assert status == 503
    assert receive_calls == 0


def test_content_length_over_limit_returns_413_without_consuming_body(
    monkeypatch,
    tmp_path,
) -> None:
    _prepare_app(monkeypatch, tmp_path)

    status, _body, receive_calls = _asgi_request(
        app,
        _headers((b"content-length", str(MAX_REQUEST_BODY_BYTES + 1).encode("ascii"))),
        [VALID_BODY + b" " * MAX_REQUEST_BODY_BYTES],
    )

    assert status == 413
    assert receive_calls == 0


def test_body_at_exact_limit_is_accepted(monkeypatch, tmp_path) -> None:
    created, ran = _prepare_app(monkeypatch, tmp_path)
    body = VALID_BODY + b" " * (MAX_REQUEST_BODY_BYTES - len(VALID_BODY))

    status, _response_body, receive_calls = _asgi_request(
        app,
        _headers((b"content-length", str(len(body)).encode("ascii"))),
        [body],
    )

    assert status == 202
    assert receive_calls >= 1
    assert len(created) == 1
    assert ran == created


def test_actual_stream_limit_applies_without_valid_content_length(
    monkeypatch,
    tmp_path,
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    headers = _headers()
    chunks = [
        VALID_BODY + b" " * (MAX_REQUEST_BODY_BYTES - len(VALID_BODY)),
        b" ",
        b" " * 1024,
    ]

    status, _body, receive_calls = _asgi_request(app, headers, chunks)

    assert status == 413
    assert receive_calls == 2


def test_stream_limit_http_exception_uses_fastapi_error_response(monkeypatch, tmp_path) -> None:
    _prepare_app(monkeypatch, tmp_path)
    chunks = [
        VALID_BODY + b" " * (MAX_REQUEST_BODY_BYTES - len(VALID_BODY)),
        b"x",
    ]

    status, body, _receive_calls = _asgi_request(app, _headers(), chunks)

    assert status == 413
    assert b"Request body exceeds the 64 KiB limit." in body


@pytest.mark.parametrize(
    "content_length",
    [b"", b"not-a-number", b"-1", b"+1", b"1 2"],
)
def test_malformed_content_length_is_rejected_without_body_read(
    monkeypatch,
    tmp_path,
    content_length: bytes,
) -> None:
    _prepare_app(monkeypatch, tmp_path)

    status, body, receive_calls = _asgi_request(
        app,
        _headers((b"content-length", content_length)),
        [VALID_BODY],
    )

    assert status == 400
    assert b"Invalid request framing." in body
    assert receive_calls == 0


@pytest.mark.parametrize(
    "content_length_headers",
    [
        [(b"content-length", b"1"), (b"content-length", b"1")],
        [(b"content-length", b"1"), (b"content-length", str(len(VALID_BODY)).encode("ascii"))],
        [(b"content-length", b"1, 1")],
    ],
)
def test_multiple_or_combined_content_lengths_are_rejected_without_body_read(
    monkeypatch,
    tmp_path,
    content_length_headers: list[tuple[bytes, bytes]],
) -> None:
    _prepare_app(monkeypatch, tmp_path)

    status, _body, receive_calls = _asgi_request(
        app,
        _headers(*content_length_headers),
        [VALID_BODY],
    )

    assert status == 400
    assert receive_calls == 0


def test_content_length_with_transfer_encoding_is_rejected_without_body_read(
    monkeypatch,
    tmp_path,
) -> None:
    _prepare_app(monkeypatch, tmp_path)

    status, _body, receive_calls = _asgi_request(
        app,
        _headers(
            (b"content-length", str(len(VALID_BODY)).encode("ascii")),
            (b"transfer-encoding", b"chunked"),
        ),
        [VALID_BODY],
    )

    assert status == 400
    assert receive_calls == 0


@pytest.mark.parametrize(
    "transfer_encoding_headers",
    [
        [(b"transfer-encoding", b"gzip")],
        [(b"transfer-encoding", b"gzip, chunked")],
        [(b"transfer-encoding", b"chunked, chunked")],
        [(b"transfer-encoding", b"chunked"), (b"transfer-encoding", b"chunked")],
    ],
)
def test_unsupported_or_repeated_transfer_encoding_is_rejected_without_body_read(
    monkeypatch,
    tmp_path,
    transfer_encoding_headers: list[tuple[bytes, bytes]],
) -> None:
    _prepare_app(monkeypatch, tmp_path)

    status, body, receive_calls = _asgi_request(
        app,
        _headers(*transfer_encoding_headers),
        [VALID_BODY],
    )

    assert status == 400
    assert b"Invalid request framing." in body
    assert receive_calls == 0


def test_single_chunked_transfer_encoding_without_content_length_is_supported(
    monkeypatch,
    tmp_path,
) -> None:
    created, ran = _prepare_app(monkeypatch, tmp_path)

    status, _body, receive_calls = _asgi_request(
        app,
        _headers((b"transfer-encoding", b"chunked")),
        [VALID_BODY],
    )

    assert status == 202
    assert receive_calls >= 1
    assert len(created) == 1
    assert ran == created


def test_client_disconnect_during_body_does_not_become_server_error(
    monkeypatch,
    tmp_path,
) -> None:
    created, ran = _prepare_app(monkeypatch, tmp_path)

    status, _body, receive_calls = _asgi_request(
        app,
        _headers(),
        [VALID_BODY],
        disconnect_after_body=True,
    )

    assert status is None
    assert receive_calls == 2
    assert created == []
    assert ran == []


@pytest.mark.parametrize("delta", [-1, 1])
def test_single_valid_content_length_must_match_stream(
    monkeypatch,
    tmp_path,
    delta: int,
) -> None:
    _prepare_app(monkeypatch, tmp_path)

    status, _body, receive_calls = _asgi_request(
        app,
        _headers((b"content-length", str(len(VALID_BODY) + delta).encode("ascii"))),
        [VALID_BODY],
    )

    assert status == 400
    assert receive_calls >= 1


def test_owner_can_cancel_queued_root_through_real_router(monkeypatch, tmp_path) -> None:
    created, _ran = _prepare_app(monkeypatch, tmp_path)
    root_id = tasks_module.orchestrator.create_task("Cancel me", "Queued root task.")

    status, body, _receive_calls = _asgi_request(
        app,
        _headers(),
        [],
        path=f"/api/tasks/{root_id}/cancel",
    )

    assert status == 200
    assert b'"status":"cancelled"' in body
    assert TEST_OWNER_TOKEN.encode("ascii") not in body
    assert created == [root_id]
    root = tasks_module.orchestrator.get_task(root_id)
    assert root["task"]["status"] == "cancelled"
    assert sum(event["event_type"] == "TASK_CANCELLED" for event in root["events"]) == 1


@pytest.mark.parametrize(
    "token",
    [None, "wrong-owner-token-" + "z" * 32],
    ids=["missing", "wrong"],
)
def test_cancel_endpoint_rejects_missing_or_wrong_owner_token(
    monkeypatch,
    tmp_path,
    token: str | None,
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    root_id = tasks_module.orchestrator.create_task("Protected", "Owner only.")
    headers = [(b"host", b"testserver")]
    if token is not None:
        headers.append((b"x-owner-token", token.encode("ascii")))

    status, body, _receive_calls = _asgi_request(
        app,
        headers,
        [],
        path=f"/api/tasks/{root_id}/cancel",
    )

    assert status == 401
    assert TEST_OWNER_TOKEN.encode("ascii") not in body
    assert tasks_module.orchestrator.get_task(root_id)["task"]["status"] == "queued"


def test_cancel_endpoint_fails_closed_for_unsafe_owner_configuration(
    monkeypatch, tmp_path
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    root_id = tasks_module.orchestrator.create_task("Protected", "Owner only.")
    monkeypatch.setattr(settings, "owner_token", SecretStr("short-token"))

    status, body, _receive_calls = _asgi_request(
        app,
        _headers(),
        [],
        path=f"/api/tasks/{root_id}/cancel",
    )

    assert status == 503
    assert TEST_OWNER_TOKEN.encode("ascii") not in body
    assert tasks_module.orchestrator.get_task(root_id)["task"]["status"] == "queued"


def test_cancel_endpoint_rejects_duplicate_owner_token_headers(
    monkeypatch, tmp_path
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    root_id = tasks_module.orchestrator.create_task("Protected", "Owner only.")
    headers = [
        (b"host", b"testserver"),
        (b"x-owner-token", TEST_OWNER_TOKEN.encode("ascii")),
        (b"x-owner-token", TEST_OWNER_TOKEN.encode("ascii")),
    ]

    status, _body, _receive_calls = _asgi_request(
        app,
        headers,
        [],
        path=f"/api/tasks/{root_id}/cancel",
    )

    assert status == 401
    assert tasks_module.orchestrator.get_task(root_id)["task"]["status"] == "queued"


def test_cancel_endpoint_maps_missing_task_to_404(monkeypatch, tmp_path) -> None:
    _prepare_app(monkeypatch, tmp_path)

    status, body, _receive_calls = _asgi_request(
        app,
        _headers(),
        [],
        path="/api/tasks/no-such-task/cancel",
    )

    assert status == 404
    assert b"Task not found." in body
    assert TEST_OWNER_TOKEN.encode("ascii") not in body


def test_cancel_endpoint_maps_direct_child_cancellation_to_409(
    monkeypatch, tmp_path
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    root_id = tasks_module.orchestrator.create_task("Root", "Has a child.")
    child_id = _create_child(root_id)

    status, body, _receive_calls = _asgi_request(
        app,
        _headers(),
        [],
        path=f"/api/tasks/{child_id}/cancel",
    )

    assert status == 409
    assert TEST_OWNER_TOKEN.encode("ascii") not in body
    assert tasks_module.orchestrator.get_task(child_id)["task"]["status"] == "queued"
    assert tasks_module.orchestrator.get_task(root_id)["task"]["status"] == "in_progress"


@pytest.mark.parametrize("terminal_status", ["completed", "review"])
def test_cancel_endpoint_maps_terminal_root_to_409(
    monkeypatch, tmp_path, terminal_status: str
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    root_id = tasks_module.orchestrator.create_task("Terminal", "Cannot cancel.")
    _set_task_status(root_id, terminal_status)

    status, body, _receive_calls = _asgi_request(
        app,
        _headers(),
        [],
        path=f"/api/tasks/{root_id}/cancel",
    )

    assert status == 409
    assert TEST_OWNER_TOKEN.encode("ascii") not in body
    root = tasks_module.orchestrator.get_task(root_id)
    assert root["task"]["status"] == terminal_status
    assert root["task"]["cancel_requested_at"] is None
    assert not any(event["event_type"] == "TASK_CANCELLED" for event in root["events"])


def test_cancel_endpoint_maps_bridge_task_to_409_without_mutation(
    monkeypatch, tmp_path
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    root_id = tasks_module.orchestrator.create_task("Bridge", "Bridge-owned task.")
    _set_task_status(root_id, "in_progress", assigned_agent="CODEX")

    status, body, _receive_calls = _asgi_request(
        app,
        _headers(),
        [],
        path=f"/api/tasks/{root_id}/cancel",
    )

    assert status == 409
    assert TEST_OWNER_TOKEN.encode("ascii") not in body
    root = tasks_module.orchestrator.get_task(root_id)["task"]
    assert root["status"] == "in_progress"
    assert root["cancel_requested_at"] is None


def test_cancel_endpoint_returns_202_for_pending_request_and_is_idempotent(
    monkeypatch, tmp_path
) -> None:
    _prepare_app(monkeypatch, tmp_path)
    root_id = tasks_module.orchestrator.create_task("Running", "Still in progress.")
    _set_task_status(root_id, "in_progress")

    first_status, first_body, _ = _asgi_request(
        app,
        _headers(),
        [],
        path=f"/api/tasks/{root_id}/cancel",
    )
    second_status, second_body, _ = _asgi_request(
        app,
        _headers(),
        [],
        path=f"/api/tasks/{root_id}/cancel",
    )

    assert first_status == second_status == 202
    assert b'"cancellation_pending":true' in first_body
    assert b'"already_requested":true' in second_body
    assert TEST_OWNER_TOKEN.encode("ascii") not in first_body + second_body
    root = tasks_module.orchestrator.get_task(root_id)
    assert root["task"]["status"] == "in_progress"
    assert root["task"]["cancel_requested_at"] is not None
    assert sum(event["event_type"] == "TASK_CANCEL_REQUESTED" for event in root["events"]) == 1
    assert not any(event["event_type"] == "TASK_CANCELLED" for event in root["events"])


