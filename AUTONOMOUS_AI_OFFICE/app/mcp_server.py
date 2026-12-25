from contextlib import asynccontextmanager

import uvicorn
from fastapi import HTTPException
from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError
from starlette.responses import JSONResponse
from uuid import UUID

from app.config import settings
from app.codex_bridge import (
    BridgeError,
    BridgeTask,
    BridgeTaskResult,
    DuplicateTaskConflict,
    FileTaskQueue,
    InvalidQueueRecord,
)
from app.database import init_db
from app.orchestrator import (
    TaskCancellationError,
    TaskNotFoundError,
    orchestrator,
)
from app.security.permissions import validate_owner_token


mcp = MCPServer(
    name="Autonomous AI Office",
    version="0.1.0",
    instructions=(
        "Autonomous AI Office görev yönetim sunucusu. "
        "Kullanıcı adına görev oluşturabilir, görevleri listeleyebilir "
        "ve görev sonuçlarını inceleyebilirsin."
    ),
)
bridge_queue = FileTaskQueue()


class OwnerTokenMiddleware:
    """Require the shared owner token before dispatching MCP HTTP requests."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") != "/mcp":
            await self.app(scope, receive, send)
            return

        token_headers = [
            value
            for name, value in scope.get("headers", [])
            if name.lower() == b"x-owner-token"
        ]
        token = token_headers[0].decode("latin-1") if len(token_headers) == 1 else None

        try:
            validate_owner_token(token, header_count=len(token_headers))
        except HTTPException as exc:
            response = JSONResponse(
                {"detail": exc.detail},
                status_code=exc.status_code,
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


@mcp.tool()
def office_status() -> dict:
    """AI Office sisteminin durumunu ve çalışma modunu gösterir."""
    return {
        "status": "online",
        "app": settings.app_name,
        "demo_mode": settings.demo_mode,
        "available_agents": [
            "CEO",
            "CTO",
            "RESEARCH",
            "CREATIVE",
            "AUDITOR",
        ],
    }


@mcp.tool()
def create_task(title: str, description: str) -> dict:
    """AI Office'e yeni görev gönderir ve çalıştırır."""
    if not title.strip():
        return {"error": "Görev başlığı boş olamaz."}

    if not description.strip():
        return {"error": "Görev açıklaması boş olamaz."}

    task_id = orchestrator.create_task(title, description)
    orchestrator.run_task(task_id)

    return {
        "task_id": task_id,
        "status": "completed_or_review",
        "message": "Görev çalıştırıldı. Sonucu get_task ile kontrol edebilirsin.",
    }


@mcp.tool()
def list_tasks() -> list:
    """AI Office üzerindeki görevlerin listesini getirir."""
    return orchestrator.list_tasks()


@mcp.tool()
def get_task(task_id: str) -> dict:
    """Belirtilen görevin sonucunu ve işlem geçmişini getirir."""
    result = orchestrator.get_task(task_id)

    if result is None:
        return {"error": "Görev bulunamadı."}

    return result


@mcp.tool()
def cancel_task(task_id: str) -> dict:
    """Request safe cancellation of an AI Office root task."""
    try:
        result = orchestrator.cancel_task(task_id)
    except TaskNotFoundError:
        return {"error": "task_not_found"}
    except TaskCancellationError:
        return {"error": "cancellation_rejected"}
    except Exception:
        # Keep database, filesystem, and environment details out of MCP results.
        return {"error": "cancellation_failed"}

    safe_result = {
        "status": result["status"],
        "cancellation_pending": result["cancellation_pending"],
    }
    if "already_requested" in result:
        safe_result["already_requested"] = result["already_requested"]
    return safe_result


def _parse_bridge_task_id(task_id: str) -> UUID | None:
    try:
        return UUID(task_id)
    except (TypeError, ValueError):
        return None


def _sync_bridge_result(result: BridgeTaskResult) -> bool:
    """Idempotently reconcile a durable queue result into the SQLite task."""

    init_db()
    return orchestrator.record_bridge_result(
        str(result.task_id),
        result.status,
        result.summary,
        result.error_code,
    )


@mcp.tool()
def bridge_submit_task(task_id: str, title: str, description: str) -> dict:
    """Queue a Codex task. Execution still requires local terminal approval."""

    try:
        task = BridgeTask(task_id=UUID(task_id), title=title, description=description)
    except (TypeError, ValueError, ValidationError):
        return {"error": "invalid_task"}

    try:
        status, _record = bridge_queue.submit(task)
        init_db()
        orchestrator.create_task(
            task.title,
            task.description,
            task_id=str(task.task_id),
        )
        return {
            "task_id": str(task.task_id),
            "status": status,
            "requires_local_approval": status in {"queued", "processing"},
        }
    except DuplicateTaskConflict:
        return {"error": "duplicate_task_conflict"}
    except InvalidQueueRecord:
        return {"error": "invalid_queue_record"}
    except ValueError:
        return {"error": "task_id_conflict"}
    except BridgeError:
        return {"error": "bridge_unavailable"}
    except Exception:
        # Do not return database, filesystem, or environment details to ChatGPT.
        return {"error": "bridge_unavailable"}


@mcp.tool()
def bridge_task_status(task_id: str) -> dict:
    """Read queue status without approving or starting a local Codex process."""

    parsed_id = _parse_bridge_task_id(task_id)
    if parsed_id is None:
        return {"error": "invalid_task_id"}
    try:
        status = bridge_queue.status(parsed_id)
    except BridgeError:
        return {"error": "invalid_queue_record"}
    if status is None:
        return {"error": "task_not_found"}
    if status.get("result_ready"):
        try:
            result_data = dict(status)
            result_data.pop("result_ready", None)
            result = BridgeTaskResult.model_validate(result_data)
            if not _sync_bridge_result(result):
                return {"error": "result_sync_failed", "task_id": task_id}
        except Exception:
            return {"error": "result_sync_failed", "task_id": task_id}
    return status


@mcp.tool()
def bridge_task_result(task_id: str) -> dict:
    """Read a safe result summary; local patch contents are never returned."""

    parsed_id = _parse_bridge_task_id(task_id)
    if parsed_id is None:
        return {"error": "invalid_task_id"}
    try:
        record = bridge_queue.get(parsed_id)
    except BridgeError:
        return {"error": "invalid_queue_record"}
    if record is None:
        return {"error": "task_not_found"}
    if isinstance(record, BridgeTask):
        status = bridge_queue.status(parsed_id) or {}
        return {
            "error": "result_not_ready",
            "task_id": task_id,
            "status": status.get("status", "queued"),
        }
    try:
        if not _sync_bridge_result(record):
            return {"error": "result_sync_failed", "task_id": task_id}
    except Exception:
        return {"error": "result_sync_failed", "task_id": task_id}
    result = record.model_dump(mode="json")
    result["office_task_status"] = "review" if record.status == "completed" else "failed"
    return result


def _install_database_lifespan(asgi_app):
    """Run central SQLite migrations while preserving the MCP app lifespan."""
    transport_lifespan = asgi_app.router.lifespan_context

    @asynccontextmanager
    async def _mcp_database_lifespan(app):
        init_db()
        async with transport_lifespan(app) as state:
            yield state

    asgi_app.router.lifespan_context = _mcp_database_lifespan
    return asgi_app


mcp_asgi_app = _install_database_lifespan(
    mcp.streamable_http_app(host="127.0.0.1")
)
app = OwnerTokenMiddleware(mcp_asgi_app)


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8001,
    )
