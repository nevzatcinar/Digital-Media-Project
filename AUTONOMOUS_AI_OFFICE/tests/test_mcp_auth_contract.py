import ast
import asyncio
import logging
from importlib import import_module
from pathlib import Path
import re

import httpx2
import pytest
from fastapi import Depends, FastAPI
from app.config import settings
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
from starlette.responses import JSONResponse


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MCP_URL = "http://127.0.0.1:8001"
REST_URL = "http://127.0.0.1:8000"
TEST_OWNER_TOKEN = "test-only-" + "x" * 32
LEGACY_OWNER_TOKEN = "change-this-local-owner-token"


def _counting_downstream():
    calls = []

    async def downstream(scope, receive, send):
        calls.append((scope["method"], scope["path"]))
        await JSONResponse({"downstream": True})(scope, receive, send)

    return downstream, calls


def _set_owner_token(monkeypatch, token: str | None) -> None:
    monkeypatch.setattr(settings, "owner_token", SecretStr(token or ""))


def _load_mcp_app(monkeypatch, owner_token: str | None = TEST_OWNER_TOKEN):
    _set_owner_token(monkeypatch, owner_token)
    server_module = import_module("app.mcp_server")
    server_app = getattr(server_module, "app", None)
    server = getattr(server_module, "mcp", None)

    assert server_app is not None, "MCP server must expose its secured ASGI app."
    assert server is not None, "MCP server instance was not found."
    return server_app, server


def _build_rest_app():
    permissions = import_module("app.security.permissions")
    rest_app = FastAPI()

    @rest_app.get("/protected", dependencies=[Depends(permissions.require_owner)])
    def protected():
        return {"authorized": True}

    return rest_app


def _request(app, url: str, headers=None):
    async def send_request():
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=url,
        ) as client:
            if url == REST_URL:
                return await client.get("/protected", headers=headers)
            return await client.post("/mcp", headers=headers, json={})

    return asyncio.run(send_request())


def test_mcp_sdk_is_declared_with_a_bounded_v2_range():
    requirements = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")
    dependency_lines = [
        line.strip().lower().replace(" ", "")
        for line in requirements.splitlines()
        if re.match(r"\s*mcp(?:\s|[<>=!~])", line, re.IGNORECASE)
    ]

    assert dependency_lines == ["mcp>=2.4,<3.0"]


def test_mcp_transport_rejects_missing_and_wrong_owner_tokens(monkeypatch):
    server_app, _server = _load_mcp_app(monkeypatch)

    async def post_without_or_with_bad_token(token):
        headers = {} if token is None else {"X-Owner-Token": token}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=server_app),
            base_url=MCP_URL,
        ) as client:
            return await client.post("/mcp", headers=headers, json={})

    missing_response = asyncio.run(post_without_or_with_bad_token(None))
    wrong_response = asyncio.run(post_without_or_with_bad_token("incorrect-token"))

    assert missing_response.status_code == 401
    assert wrong_response.status_code == 401


def test_correct_owner_token_allows_local_mcp_tool_call(monkeypatch):
    server_app, server = _load_mcp_app(monkeypatch)

    async def call_status_tool():
        async with server.session_manager.run():
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=server_app),
                base_url=MCP_URL,
                headers={"X-Owner-Token": TEST_OWNER_TOKEN},
            ) as http_client:
                transport = streamable_http_client(
                    f"{MCP_URL}/mcp",
                    http_client=http_client,
                )
                async with Client(transport) as client:
                    return await client.call_tool("office_status", {})

    result = asyncio.run(call_status_tool())

    assert not result.is_error
    assert "online" in str(result.structured_content).lower() or any(
        "online" in getattr(item, "text", "").lower()
        for item in result.content
    )


@pytest.mark.parametrize(
    "token",
    [None, "incorrect-token"],
    ids=["missing-token", "wrong-token"],
)
def test_owner_token_middleware_rejects_without_calling_downstream(monkeypatch, token):
    _set_owner_token(monkeypatch, TEST_OWNER_TOKEN)
    server_module = import_module("app.mcp_server")
    downstream, calls = _counting_downstream()
    middleware = server_module.OwnerTokenMiddleware(downstream)

    async def send_request():
        headers = {} if token is None else {"X-Owner-Token": token}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=middleware),
            base_url=MCP_URL,
        ) as client:
            return await client.post("/mcp", headers=headers, json={})

    response = asyncio.run(send_request())

    assert response.status_code == 401
    assert calls == []


def test_owner_token_middleware_passes_correct_token_to_downstream(monkeypatch):
    _set_owner_token(monkeypatch, TEST_OWNER_TOKEN)
    server_module = import_module("app.mcp_server")
    downstream, calls = _counting_downstream()
    middleware = server_module.OwnerTokenMiddleware(downstream)

    async def send_request():
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=middleware),
            base_url=MCP_URL,
        ) as client:
            return await client.post(
                "/mcp",
                headers={"X-Owner-Token": TEST_OWNER_TOKEN},
                json={},
            )

    response = asyncio.run(send_request())

    assert response.status_code == 200
    assert response.json() == {"downstream": True}
    assert calls == [("POST", "/mcp")]


def test_rest_and_mcp_can_share_owner_token_validation(monkeypatch):
    _set_owner_token(monkeypatch, TEST_OWNER_TOKEN)
    permissions = import_module("app.security.permissions")
    validator = getattr(permissions, "validate_owner_token", None)

    assert callable(validator), "A shared owner-token validator is required."
    assert validator(TEST_OWNER_TOKEN) is True

    with pytest.raises(permissions.HTTPException) as missing:
        validator(None)
    assert missing.value.status_code == 401

    with pytest.raises(permissions.HTTPException) as wrong:
        validator("incorrect-token")
    assert wrong.value.status_code == 401

    with pytest.raises(permissions.HTTPException) as rest_wrong:
        validator("incorrect-token")
    assert rest_wrong.value.status_code == 401


@pytest.mark.parametrize(
    "configured_token",
    [None, "", LEGACY_OWNER_TOKEN, "short-token"],
    ids=["missing", "empty", "legacy-default", "too-short"],
)
def test_invalid_configured_token_fails_closed_for_rest_and_mcp(
    monkeypatch, configured_token
):
    _set_owner_token(monkeypatch, configured_token)
    rest_app = _build_rest_app()
    mcp_app, _server = _load_mcp_app(monkeypatch, configured_token)
    supplied_token = configured_token or TEST_OWNER_TOKEN

    rest_response = _request(
        rest_app,
        REST_URL,
        headers={"X-Owner-Token": supplied_token},
    )
    mcp_response = _request(
        mcp_app,
        MCP_URL,
        headers={"X-Owner-Token": supplied_token},
    )

    assert rest_response.status_code == 503
    assert mcp_response.status_code == 503


def test_rest_and_mcp_accept_the_same_strong_token(monkeypatch):
    _set_owner_token(monkeypatch, TEST_OWNER_TOKEN)
    rest_app = _build_rest_app()
    server_module = import_module("app.mcp_server")
    downstream, calls = _counting_downstream()
    mcp_app = server_module.OwnerTokenMiddleware(downstream)
    headers = {"X-Owner-Token": TEST_OWNER_TOKEN}

    rest_response = _request(rest_app, REST_URL, headers=headers)
    mcp_response = _request(mcp_app, MCP_URL, headers=headers)

    assert rest_response.status_code == 200
    assert rest_response.json() == {"authorized": True}
    assert mcp_response.status_code == 200
    assert calls == [("POST", "/mcp")]


@pytest.mark.parametrize("target", ["rest", "mcp"])
def test_duplicate_owner_token_headers_are_rejected_even_when_equal(monkeypatch, target):
    _set_owner_token(monkeypatch, TEST_OWNER_TOKEN)
    if target == "rest":
        app = _build_rest_app()
        url = REST_URL
    else:
        app, _server = _load_mcp_app(monkeypatch, TEST_OWNER_TOKEN)
        url = MCP_URL
    headers = [
        ("X-Owner-Token", TEST_OWNER_TOKEN),
        ("X-Owner-Token", TEST_OWNER_TOKEN),
    ]

    response = _request(app, url, headers=headers)

    assert response.status_code == 401


def test_secretstr_repr_and_auth_errors_do_not_expose_token(monkeypatch, caplog):
    _set_owner_token(monkeypatch, TEST_OWNER_TOKEN)
    secret = settings.owner_token
    assert TEST_OWNER_TOKEN not in repr(secret)
    assert TEST_OWNER_TOKEN not in repr(settings)
    assert str(secret) == "**********"

    rest_app = _build_rest_app()
    mcp_app, _server = _load_mcp_app(monkeypatch, TEST_OWNER_TOKEN)
    wrong_token = "wrong-test-token-" + "y" * 32
    with caplog.at_level(logging.DEBUG):
        rest_response = _request(
            rest_app,
            REST_URL,
            headers={"X-Owner-Token": wrong_token},
        )
        mcp_response = _request(
            mcp_app,
            MCP_URL,
            headers={"X-Owner-Token": wrong_token},
        )

    assert rest_response.status_code == 401
    assert mcp_response.status_code == 401
    for protected_value in (TEST_OWNER_TOKEN, wrong_token):
        assert protected_value not in rest_response.text
        assert protected_value not in mcp_response.text
        assert protected_value not in caplog.text


def test_owner_token_is_not_exposed_as_a_model_tool_argument():
    server_path = PROJECT_ROOT / "app" / "mcp_server.py"
    tree = ast.parse(server_path.read_text(encoding="utf-8"))
    protected_tool_names = {
        "create_task",
        "list_tasks",
        "get_task",
        "office_status",
        "cancel_task",
    }

    tool_functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in protected_tool_names
    }

    assert tool_functions.keys() == protected_tool_names
    for name, function in tool_functions.items():
        argument_names = {argument.arg.lower() for argument in function.args.args}
        assert not ({"token", "owner_token", "x_owner_token"} & argument_names), (
            f"{name} must authenticate at the HTTP transport boundary, not by "
            "asking the model to provide a secret tool argument."
        )


def test_mcp_test_client_sends_owner_token_as_an_http_header():
    client_path = PROJECT_ROOT / "app" / "mcp_test.py"
    source = client_path.read_text(encoding="utf-8")

    assert '"X-Owner-Token"' in source
    assert "settings.owner_token.get_secret_value()" in source
    assert "streamable_http_client" in source


def test_env_example_does_not_contain_a_usable_default_owner_token():
    example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    owner_token_lines = [
        line.strip()
        for line in example.splitlines()
        if line.strip().startswith("OWNER_TOKEN=")
    ]

    assert owner_token_lines == ["OWNER_TOKEN="]
    assert "secrets.token_urlsafe(32)" in example


def test_mcp_server_and_http_runner_stay_on_loopback():
    server_path = PROJECT_ROOT / "app" / "mcp_server.py"
    tree = ast.parse(server_path.read_text(encoding="utf-8"))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]

    def call_binds_loopback(call):
        return any(
            keyword.arg == "host"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == "127.0.0.1"
            for keyword in call.keywords
        )

    assert any(
        isinstance(call.func, ast.Attribute)
        and call.func.attr == "streamable_http_app"
        and call_binds_loopback(call)
        for call in calls
    )
    assert any(
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "uvicorn"
        and call.func.attr == "run"
        and call_binds_loopback(call)
        for call in calls
    )
