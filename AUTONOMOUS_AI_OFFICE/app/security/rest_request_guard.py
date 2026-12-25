"""Authenticate and bound task-creation request bodies before FastAPI parses JSON."""

from __future__ import annotations

from fastapi import HTTPException
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from app.security.permissions import validate_owner_token


MAX_REST_REQUEST_BODY_BYTES = 64 * 1024


class _InvalidRequestFraming(Exception):
    pass


class _RequestBodyTooLarge(Exception):
    pass


class RestTaskRequestGuard:
    """Check owner auth and cap POST /api/tasks before FastAPI reads its body."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") != "http"
            or scope.get("method", "").upper() != "POST"
            or scope.get("path", "").rstrip("/") != "/api/tasks"
        ):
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
            await JSONResponse(
                {"detail": exc.detail},
                status_code=exc.status_code,
            )(scope, receive, send)
            return

        try:
            content_length = self._content_length(scope.get("headers", []))
        except _InvalidRequestFraming:
            await JSONResponse(
                {"detail": "Invalid request framing."},
                status_code=400,
            )(scope, receive, send)
            return
        except _RequestBodyTooLarge:
            await self._send_too_large(scope, receive, send)
            return

        total_bytes = 0
        client_disconnected = False

        async def limited_receive():
            nonlocal total_bytes, client_disconnected
            message = await receive()
            if message.get("type") == "http.disconnect":
                client_disconnected = True
                return message
            if message.get("type") != "http.request":
                return message

            chunk = message.get("body", b"")
            total_bytes += len(chunk)
            if total_bytes > MAX_REST_REQUEST_BODY_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Request body exceeds the 64 KiB limit.",
                )

            if content_length is not None:
                if total_bytes > content_length:
                    raise HTTPException(status_code=400, detail="Invalid request framing.")
                if not message.get("more_body", False) and total_bytes != content_length:
                    raise HTTPException(status_code=400, detail="Invalid request framing.")

            return message

        async def guarded_send(message):
            # FastAPI may turn a truncated body into an HTTP 400 response. Once
            # the ASGI server reports disconnect, there is no client to receive it.
            if client_disconnected:
                return
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except ClientDisconnect:
            # Some Starlette versions surface disconnect directly instead of
            # translating it through FastAPI's request-body error handling.
            return

    @staticmethod
    def _content_length(headers) -> int | None:
        values = [
            value
            for name, value in headers
            if name.lower() == b"content-length"
        ]
        transfer_encodings = [
            value
            for name, value in headers
            if name.lower() == b"transfer-encoding"
        ]

        if len(transfer_encodings) > 1:
            raise _InvalidRequestFraming
        if transfer_encodings:
            transfer_encoding = transfer_encodings[0].strip().lower()
            if values or transfer_encoding != b"chunked":
                raise _InvalidRequestFraming
            # The ASGI server is responsible for removing HTTP chunk framing;
            # the application still counts every decoded body byte below.
            return None

        if not values:
            return None
        if len(values) != 1 or b"," in values[0]:
            raise _InvalidRequestFraming

        value = values[0].strip()
        if not value or any(byte < ord("0") or byte > ord("9") for byte in value):
            raise _InvalidRequestFraming

        normalized = value.lstrip(b"0") or b"0"
        maximum = str(MAX_REST_REQUEST_BODY_BYTES).encode("ascii")
        if len(normalized) > len(maximum):
            raise _RequestBodyTooLarge
        content_length = int(normalized)
        if content_length > MAX_REST_REQUEST_BODY_BYTES:
            raise _RequestBodyTooLarge
        return content_length

    @staticmethod
    async def _send_too_large(scope, receive, send) -> None:
        await JSONResponse(
            {"detail": "Request body exceeds the 64 KiB limit."},
            status_code=413,
        )(scope, receive, send)
