from __future__ import annotations

import importlib.metadata
import gzip
import gc
import ssl
import threading
from pathlib import Path
from typing import Any

import httpx
import httpcore
import pytest
from streamlit.testing.v1 import AppTest

from dashboard.api_client import (
    APIClientError,
    APIResponseCapacityError,
    InvalidAPIPathError,
    RedirectNotAllowedError,
    SafeAPIClient,
    UnsafeAPITargetError,
    PinnedNetworkBackend,
    _Origin,
)


LOCAL_ORIGIN = "http://127.0.0.1:8000"
PUBLIC_ORIGIN = "https://office-api.example"
PUBLIC_IP = "93.184.216.34"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class TrackingByteStream(httpx.SyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.iterated = False
        self.closed = False

    def __iter__(self):
        self.iterated = True
        yield from self.chunks

    def close(self) -> None:
        self.closed = True


class FakeTLSNetworkStream:
    def __init__(self, peer_ip: str) -> None:
        self.peer_ip = peer_ip
        self.tls_hostname: str | None = None
        self.ssl_context: ssl.SSLContext | None = None
        self.request_bytes = bytearray()
        self.response_bytes = bytearray(
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
        )
        self.closed = False

    def get_extra_info(self, info: str) -> Any:
        if info == "server_addr":
            return (self.peer_ip, 443)
        return None

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> FakeTLSNetworkStream:
        self.ssl_context = ssl_context
        self.tls_hostname = server_hostname
        return self

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        chunk = bytes(self.response_bytes[:max_bytes])
        del self.response_bytes[:max_bytes]
        return chunk

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.request_bytes.extend(buffer)

    def close(self) -> None:
        self.closed = True


class FakeTLSNetworkBackend:
    def __init__(self, peer_ip: str) -> None:
        self.peer_ip = peer_ip
        self.calls: list[tuple[str, int]] = []
        self.stream = FakeTLSNetworkStream(peer_ip)

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> FakeTLSNetworkStream:
        self.calls.append((host, port))
        return self.stream

    def connect_unix_socket(self, *args: Any, **kwargs: Any) -> FakeTLSNetworkStream:
        raise AssertionError("Pinned HTTP transport must not use Unix sockets.")

    def sleep(self, seconds: float) -> None:
        return None


def test_dashboard_has_no_editable_api_url_input() -> None:
    dashboard_path = Path(__file__).parents[1] / "dashboard" / "dashboard.py"

    app = AppTest.from_file(str(dashboard_path)).run()

    assert not app.exception
    assert [widget.label for widget in app.text_input] == ["Owner token"]


def make_client(
    handler: Any,
    *,
    api_url: str = LOCAL_ORIGIN,
    allowed_origins: str = LOCAL_ORIGIN,
    owner_token: str = "test-owner-token",
    resolver: Any = None,
) -> SafeAPIClient:
    return SafeAPIClient(
        api_url=api_url,
        allowed_origins=allowed_origins,
        owner_token=owner_token,
        resolver=resolver,
        transport_factory=lambda host, port, address: httpx.MockTransport(handler),
    )


def test_allowed_local_api_origin_is_used_without_token_for_health() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Content-Encoding": "identity",
            },
            stream=TrackingByteStream([b'{"status":"ok"}']),
        )

    response = make_client(handler).request("GET", "/health")

    assert response.json() == {"status": "ok"}
    assert len(observed) == 1
    assert str(observed[0].url) == f"{LOCAL_ORIGIN}/health"
    assert "X-Owner-Token" not in observed[0].headers
    assert observed[0].headers["Accept-Encoding"] == "identity"


def test_normal_json_response_is_returned_with_identity_encoding() -> None:
    observed: list[httpx.Request] = []

    response = make_client(
        lambda request: observed.append(request)
        or httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            stream=TrackingByteStream([b'{"status":"ok"}']),
        )
    ).request("GET", "/health")

    assert response.json() == {"status": "ok"}
    assert observed[0].headers["Accept-Encoding"] == "identity"


def test_response_at_exact_two_mib_limit_is_accepted() -> None:
    body = b"x" * MAX_RESPONSE_BYTES
    stream = TrackingByteStream([body[:65536]] * 31 + [body[31 * 65536 :]])
    client = make_client(
        lambda _request: httpx.Response(200, stream=stream)
    )

    response = client.request("GET", "/api/tasks")

    assert response.is_stream_consumed is True
    assert len(response.content) == MAX_RESPONSE_BYTES
    assert stream.iterated
    assert stream.closed


def test_response_one_byte_over_two_mib_is_rejected_and_closed() -> None:
    body = b"x" * (MAX_RESPONSE_BYTES + 1)
    stream = TrackingByteStream([body[:65536]] * 32 + [body[32 * 65536 :]])
    client = make_client(
        lambda _request: httpx.Response(200, stream=stream)
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "APIResponseTooLargeError"
    assert stream.iterated
    assert stream.closed


def test_content_length_over_limit_is_rejected_without_reading_body() -> None:
    stream = TrackingByteStream([b"body must not be consumed"])
    client = make_client(
        lambda _request: httpx.Response(
            200,
            headers={"Content-Length": str(MAX_RESPONSE_BYTES + 1)},
            stream=stream,
        )
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "APIResponseTooLargeError"
    assert not stream.iterated
    assert stream.closed


def test_missing_content_length_cannot_bypass_actual_stream_limit() -> None:
    body = b"x" * (MAX_RESPONSE_BYTES + 1)
    stream = TrackingByteStream([body[:65536]] * 32 + [body[32 * 65536 :]])
    client = make_client(lambda _request: httpx.Response(200, stream=stream))

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "APIResponseTooLargeError"
    assert stream.iterated
    assert stream.closed


def test_underreported_content_length_cannot_bypass_actual_stream_limit() -> None:
    body = b"x" * (MAX_RESPONSE_BYTES + 1)
    stream = TrackingByteStream([body[:65536]] * 32 + [body[32 * 65536 :]])
    client = make_client(
        lambda _request: httpx.Response(
            200,
            headers={"Content-Length": "1"},
            stream=stream,
        )
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "APIResponseTooLargeError"
    assert stream.iterated
    assert stream.closed


@pytest.mark.parametrize("content_length", ["invalid", "1, 1", "-1"])
def test_malformed_content_length_is_rejected_before_body_consumption(
    content_length: str,
) -> None:
    stream = TrackingByteStream([b"body must not be consumed"])
    client = make_client(
        lambda _request: httpx.Response(
            200,
            headers=[("Content-Length", content_length)],
            stream=stream,
        )
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "APIResponseProtocolError"
    assert not stream.iterated
    assert stream.closed


def test_separate_duplicate_content_length_headers_are_rejected() -> None:
    stream = TrackingByteStream([b"body must not be consumed"])
    client = make_client(
        lambda _request: httpx.Response(
            200,
            headers=[("Content-Length", "1"), ("Content-Length", "1")],
            stream=stream,
        )
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "APIResponseProtocolError"
    assert not stream.iterated
    assert stream.closed


def test_content_length_mismatch_is_rejected_after_bounded_read() -> None:
    stream = TrackingByteStream([b"actual body"])
    client = make_client(
        lambda _request: httpx.Response(
            200,
            headers={"Content-Length": "1"},
            stream=stream,
        )
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "APIResponseProtocolError"
    assert stream.iterated
    assert stream.closed


def test_compressed_response_is_rejected_before_body_consumption() -> None:
    compressed_expansion = gzip.compress(b"x" * (MAX_RESPONSE_BYTES + 1))
    stream = TrackingByteStream([compressed_expansion])
    observed: list[httpx.Request] = []
    client = make_client(
        lambda request: observed.append(request)
        or httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            stream=stream,
        )
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "UnsupportedAPIContentEncodingError"
    assert observed[0].headers["Accept-Encoding"] == "identity"
    assert not stream.iterated
    assert stream.closed


def test_transfer_encoding_and_content_length_conflict_is_rejected() -> None:
    stream = TrackingByteStream([b"body must not be consumed"])
    client = make_client(
        lambda _request: httpx.Response(
            200,
            headers={"Content-Length": "1", "Transfer-Encoding": "chunked"},
            stream=stream,
        )
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/api/tasks")

    assert type(raised.value).__name__ == "APIResponseProtocolError"
    assert not stream.iterated
    assert stream.closed


@pytest.mark.parametrize(
    "failure,expected_type",
    [
        (httpx.ReadTimeout("timed out"), "APIRequestTimeoutError"),
        (httpx.ConnectError("connection refused"), "APIConnectionError"),
        (httpcore.ReadTimeout("timed out"), "APIRequestTimeoutError"),
        (httpcore.ConnectError("connection refused"), "APIConnectionError"),
    ],
)
def test_timeout_and_connection_failures_are_controlled(
    failure: Exception,
    expected_type: str,
) -> None:
    def fail(_request: httpx.Request) -> httpx.Response:
        raise failure

    with pytest.raises(APIClientError) as raised:
        make_client(fail).request("GET", "/health", authenticated=True)

    assert type(raised.value).__name__ == expected_type
    assert str(raised.value) not in {str(failure), repr(failure)}


def test_disallowed_external_origin_is_rejected_before_transport_creation() -> None:
    transport_calls: list[tuple[str, int, str]] = []

    with pytest.raises(UnsafeAPITargetError):
        SafeAPIClient(
            api_url=PUBLIC_ORIGIN,
            allowed_origins=LOCAL_ORIGIN,
            owner_token="test-owner-token",
            transport_factory=lambda host, port, address: transport_calls.append(
                (host, port, address)
            ),
        )

    assert transport_calls == []


@pytest.mark.parametrize(
    "api_url",
    [
        "http://10.0.0.8:8000",
        "http://192.168.1.23:8000",
        "http://169.254.169.254:8000",
        "http://172.16.4.2:8000",
    ],
)
def test_non_loopback_private_ip_literals_are_rejected(api_url: str) -> None:
    with pytest.raises(UnsafeAPITargetError):
        SafeAPIClient(
            api_url=api_url,
            allowed_origins=api_url,
            owner_token="test-owner-token",
        )


@pytest.mark.parametrize(
    "api_url",
    [
        "ftp://127.0.0.1:8000",
        "http://office-api.example",
        "http://user:password@127.0.0.1:8000",
        "http://127.0.0.1:8000/?next=https://attacker.example",
        "http://127.0.0.1:8000/#fragment",
        "http://127.0.0.1:8000?",
        "http://127.0.0.1:8000#",
        "not-a-url",
    ],
)
def test_invalid_url_or_unsafe_protocol_is_rejected(api_url: str) -> None:
    with pytest.raises(UnsafeAPITargetError):
        SafeAPIClient(
            api_url=api_url,
            allowed_origins=api_url,
            owner_token="test-owner-token",
        )


def test_cloud_hostname_is_resolved_and_pinned_to_validated_public_ip() -> None:
    resolved: list[tuple[str, int]] = []
    connected_origins: list[tuple[str, int, str]] = []
    observed: list[httpx.Request] = []

    def resolver(host: str, port: int) -> list[str]:
        resolved.append((host, port))
        return [PUBLIC_IP]

    def transport_factory(host: str, port: int, address: str) -> httpx.BaseTransport:
        connected_origins.append((host, port, address))
        return httpx.MockTransport(
            lambda request: observed.append(request)
            or httpx.Response(200, stream=TrackingByteStream([]))
        )

    client = SafeAPIClient(
        api_url=PUBLIC_ORIGIN,
        allowed_origins=PUBLIC_ORIGIN,
        owner_token="test-owner-token",
        resolver=resolver,
        transport_factory=transport_factory,
    )

    client.request("GET", "/api/tasks", authenticated=True)

    assert resolved == [("office-api.example", 443)]
    assert connected_origins == [("office-api.example", 443, PUBLIC_IP)]
    assert len(observed) == 1
    assert observed[0].url.host == "office-api.example"
    assert observed[0].headers["Host"] == "office-api.example"
    assert observed[0].headers["X-Owner-Token"] == "test-owner-token"


@pytest.mark.parametrize(
    "addresses",
    [
        ["10.0.0.4"],
        ["93.184.216.34", "127.0.0.1"],
        ["169.254.169.254"],
    ],
)
def test_cloud_dns_with_private_or_mixed_answers_fails_closed(addresses: list[str]) -> None:
    transport_calls: list[str] = []
    client = SafeAPIClient(
        api_url=PUBLIC_ORIGIN,
        allowed_origins=PUBLIC_ORIGIN,
        owner_token="test-owner-token",
        resolver=lambda host, port: addresses,
        transport_factory=lambda host, port, address: transport_calls.append(address),
    )

    with pytest.raises(UnsafeAPITargetError):
        client.request("GET", "/api/tasks", authenticated=True)

    assert transport_calls == []


def test_dns_resolution_failure_fails_closed() -> None:
    client = make_client(
        lambda request: httpx.Response(200),
        api_url=PUBLIC_ORIGIN,
        allowed_origins=PUBLIC_ORIGIN,
        resolver=lambda host, port: (_ for _ in ()).throw(OSError("DNS unavailable")),
    )

    with pytest.raises(UnsafeAPITargetError):
        client.request("GET", "/api/tasks", authenticated=True)


class FakeStream:
    def __init__(self, peer_ip: str) -> None:
        self.peer_ip = peer_ip
        self.closed = False

    def get_extra_info(self, info: str) -> Any:
        if info == "server_addr":
            return (self.peer_ip, 443)
        return None

    def close(self) -> None:
        self.closed = True


class FakeNetworkBackend:
    def __init__(self, peer_ip: str) -> None:
        self.peer_ip = peer_ip
        self.calls: list[tuple[str, int]] = []
        self.stream = FakeStream(peer_ip)

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> FakeStream:
        self.calls.append((host, port))
        return self.stream


def test_pinned_backend_connects_to_numeric_ip_and_checks_actual_peer() -> None:
    backend = FakeNetworkBackend(PUBLIC_IP)
    pinned = PinnedNetworkBackend(
        hostname="office-api.example",
        port=443,
        address=PUBLIC_IP,
        backend=backend,
    )

    assert pinned.connect_tcp("office-api.example", 443) is backend.stream
    assert backend.calls == [(PUBLIC_IP, 443)]


def test_pinned_backend_rejects_unexpected_peer_and_closes_stream() -> None:
    backend = FakeNetworkBackend("10.0.0.8")
    pinned = PinnedNetworkBackend(
        hostname="office-api.example",
        port=443,
        address=PUBLIC_IP,
        backend=backend,
    )

    with pytest.raises(httpcore.ConnectError):
        pinned.connect_tcp("office-api.example", 443)

    assert backend.calls == [(PUBLIC_IP, 443)]
    assert backend.stream.closed


def test_pinned_backend_rejects_origin_mismatch_before_connecting() -> None:
    backend = FakeNetworkBackend(PUBLIC_IP)
    pinned = PinnedNetworkBackend(
        hostname="office-api.example",
        port=443,
        address=PUBLIC_IP,
        backend=backend,
    )

    with pytest.raises(httpcore.ConnectError):
        pinned.connect_tcp("attacker.example", 443)

    assert backend.calls == []


def test_mock_transport_records_ip_host_sni_and_tls_validation_configuration() -> None:
    api_client_module = __import__("dashboard.api_client", fromlist=["api_client"])
    transport_class = getattr(api_client_module, "PinnedHTTPTransport", None)
    assert transport_class is not None, "Pinned transport must use a public transport API."
    backend = FakeTLSNetworkBackend(PUBLIC_IP)
    transport = transport_class(
        _Origin("https", "office-api.example", 443),
        PUBLIC_IP,
        backend=backend,
    )
    try:
        with httpx.Client(transport=transport, trust_env=False) as client:
            response = client.get(f"{PUBLIC_ORIGIN}/health")

        assert response.status_code == 200
        assert response.text == "ok"
        assert backend.calls == [(PUBLIC_IP, 443)]
        assert backend.stream.tls_hostname == "office-api.example"
        assert backend.stream.ssl_context is not None
        assert backend.stream.ssl_context.check_hostname is True
        assert backend.stream.ssl_context.verify_mode == ssl.CERT_REQUIRED
        assert backend.stream.ssl_context.get_ca_certs()
        assert b"host: office-api.example" in backend.stream.request_bytes.lower()
    finally:
        transport.close()


def test_httpx_httpcore_versions_are_pinned_to_the_tested_pair() -> None:
    project_root = Path(__file__).parents[1]
    requirements = (project_root / "requirements.txt").read_text(encoding="utf-8")
    dependency_lines = {
        line.strip().lower().replace(" ", "")
        for line in requirements.splitlines()
        if line.strip().lower().startswith(("httpx", "httpcore"))
    }

    assert "httpx==0.29.0" in dependency_lines
    assert "httpcore==1.0.9" in dependency_lines
    assert "certifi>=2024.2.2" in {
        line.strip().lower().replace(" ", "")
        for line in requirements.splitlines()
        if line.strip().lower().startswith("certifi")
    }
    assert importlib.metadata.version("httpx") == "0.29.0"
    assert importlib.metadata.version("httpcore") == "1.0.9"
    importlib.metadata.version("certifi")


def test_response_budget_is_held_until_response_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    import dashboard.api_client as api_client_module

    budget = threading.BoundedSemaphore(1)
    monkeypatch.setattr(api_client_module, "_RESPONSE_BUDGET", budget)
    client = make_client(
        lambda _request: httpx.Response(
            200,
            stream=TrackingByteStream([b'{"ok":true}']),
        )
    )

    first = client.request("GET", "/health", timeout=0)
    with pytest.raises(APIResponseCapacityError):
        client.request("GET", "/health", timeout=0)

    first.close()
    third = client.request("GET", "/health", timeout=0)
    assert third.json() == {"ok": True}
    third.close()


def test_response_budget_is_released_when_response_is_collected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dashboard.api_client as api_client_module

    budget = threading.BoundedSemaphore(1)
    monkeypatch.setattr(api_client_module, "_RESPONSE_BUDGET", budget)
    client = make_client(
        lambda _request: httpx.Response(
            200,
            stream=TrackingByteStream([b'{"ok":true}']),
        )
    )

    response = client.request("GET", "/health", timeout=0)
    del response
    gc.collect()

    next_response = client.request("GET", "/health", timeout=0)
    next_response.close()


def test_redirect_is_not_followed_and_owner_token_never_reaches_redirect_host() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(
            302,
            headers={"Location": "https://attacker.example/steal"},
        )

    client = make_client(handler)

    with pytest.raises(RedirectNotAllowedError):
        client.request("GET", "/api/tasks", authenticated=True)

    assert len(observed) == 1
    assert observed[0].url.host == "127.0.0.1"
    assert observed[0].headers["X-Owner-Token"] == "test-owner-token"


def test_authenticated_request_cannot_target_another_host() -> None:
    observed: list[httpx.Request] = []
    client = make_client(
        lambda request: observed.append(request)
        or httpx.Response(200, stream=TrackingByteStream([]))
    )

    with pytest.raises(InvalidAPIPathError):
        client.request(
            "GET", "https://attacker.example/steal", authenticated=True
        )

    assert observed == []


def test_httpx_environment_proxy_settings_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9999")
    observed: list[httpx.Request] = []
    client = make_client(
        lambda request: observed.append(request)
        or httpx.Response(200, stream=TrackingByteStream([]))
    )
    original_client = httpx.Client
    client_options: list[dict[str, Any]] = []

    class ClientSpy:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            client_options.append(kwargs)
            self._client = original_client(*args, **kwargs)

        def __enter__(self) -> ClientSpy:
            self._client.__enter__()
            return self

        def __exit__(self, *args: Any) -> None:
            self._client.__exit__(*args)

        def request(self, *args: Any, **kwargs: Any) -> httpx.Response:
            return self._client.request(*args, **kwargs)

        def stream(self, *args: Any, **kwargs: Any) -> Any:
            return self._client.stream(*args, **kwargs)

    monkeypatch.setattr("dashboard.api_client.httpx.Client", ClientSpy)

    client.request("GET", "/health")

    assert len(observed) == 1
    assert observed[0].url.host == "127.0.0.1"
    assert client_options[0]["trust_env"] is False
    assert client_options[0]["follow_redirects"] is False

