"""Origin-restricted HTTP client for the Streamlit dashboard."""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import threading
import weakref
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import quote, urlsplit

import certifi
import httpcore
import httpx


class APIClientError(RuntimeError):
    """Base class for dashboard API client errors."""


class UnsafeAPITargetError(APIClientError):
    """The configured API target cannot be safely verified."""


class InvalidAPIPathError(APIClientError):
    """A request path attempted to leave the configured API origin."""


class RedirectNotAllowedError(APIClientError):
    """The API returned a redirect, which the dashboard does not follow."""


class APIResponseTooLargeError(APIClientError):
    """The API response exceeded the dashboard's in-memory response limit."""


class APIResponseCapacityError(APIClientError):
    """Too many bounded API responses are currently retained by the process."""


class APIResponseProtocolError(APIClientError):
    """The API response had malformed or inconsistent framing headers."""


class UnsupportedAPIContentEncodingError(APIClientError):
    """The API response used an encoding that the dashboard does not decode."""


class APIRequestTimeoutError(APIClientError):
    """The API did not complete the request within the configured timeout."""


class APIConnectionError(APIClientError):
    """The dashboard could not complete its connection to the configured API."""


MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_RESPONSE_CHUNK_BYTES = 64 * 1024
_MAX_BUFFERED_RESPONSES = 4
# Four retained response bodies cap fully materialized API response storage at
# approximately 8 MiB. Temporary assembly and parsed JSON objects add overhead.
_RESPONSE_BUDGET = threading.BoundedSemaphore(_MAX_BUFFERED_RESPONSES)


@dataclass(frozen=True)
class _Origin:
    scheme: str
    host: str
    port: int

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"

    @property
    def is_loopback(self) -> bool:
        try:
            return ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            return self.host == "localhost"


def _normalise_host(host: str) -> str:
    if "%" in host:
        raise UnsafeAPITargetError("Scoped IP addresses are not allowed.")
    try:
        return ipaddress.ip_address(host).compressed.lower()
    except ValueError:
        try:
            host = host.encode("idna").decode("ascii").lower().rstrip(".")
        except UnicodeError as exc:
            raise UnsafeAPITargetError("The API hostname is invalid.") from exc
        labels = host.split(".")
        label_pattern = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
        if (
            not host
            or len(host) > 253
            or any(not label_pattern.fullmatch(label) for label in labels)
        ):
            raise UnsafeAPITargetError("The API hostname is invalid.")
        return host


def _is_global_unicast(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if not address.is_global:
        return False
    return not (
        isinstance(address, ipaddress.IPv6Address)
        and (
            address.ipv4_mapped is not None
            or address.sixtofour is not None
            or address.teredo is not None
        )
    )


def _parse_origin(value: str) -> _Origin:
    if not isinstance(value, str) or not value or value != value.strip():
        raise UnsafeAPITargetError("The API origin is invalid.")
    if any(ord(character) < 32 for character in value):
        raise UnsafeAPITargetError("The API origin is invalid.")

    try:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        explicit_port = parsed.port
    except ValueError as exc:
        raise UnsafeAPITargetError("The API origin is invalid.") from exc

    if (
        scheme not in {"http", "https"}
        or not parsed.netloc
        or host is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or "?" in value
        or "#" in value
    ):
        raise UnsafeAPITargetError("Use an HTTP(S) origin without credentials or a URL path.")

    host = _normalise_host(host)
    port = explicit_port if explicit_port is not None else (443 if scheme == "https" else 80)
    if port == 0:
        raise UnsafeAPITargetError("The API port is invalid.")

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        is_localhost = host == "localhost"
    else:
        is_localhost = address.is_loopback
        if not is_localhost and not _is_global_unicast(address):
            raise UnsafeAPITargetError("Non-loopback private or reserved IP targets are not allowed.")

    if scheme == "http" and not is_localhost:
        raise UnsafeAPITargetError("HTTP is allowed only for loopback development targets.")

    return _Origin(scheme=scheme, host=host, port=port)


def _parse_allowed_origins(value: str | Sequence[str]) -> set[_Origin]:
    if isinstance(value, str):
        entries = [entry.strip() for entry in value.split(",") if entry.strip()]
    else:
        entries = [entry.strip() for entry in value if entry.strip()]
    if not entries:
        raise UnsafeAPITargetError("At least one API origin must be allowlisted.")
    return {_parse_origin(entry) for entry in entries}


def _resolve_addresses(host: str, port: int) -> list[str]:
    """Resolve a hostname without leaving the HTTP client to resolve it again."""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        try:
            results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeAPITargetError("The configured API hostname could not be verified.") from exc
        return list(dict.fromkeys(result[4][0] for result in results))
    return [literal.compressed]


def _validated_addresses(origin: _Origin, resolver: Callable[[str, int], Iterable[str]]) -> list[str]:
    try:
        values = list(resolver(origin.host, origin.port))
        addresses = list(
            dict.fromkeys(ipaddress.ip_address(value).compressed for value in values)
        )
    except (OSError, TypeError, ValueError) as exc:
        raise UnsafeAPITargetError("The configured API hostname could not be verified.") from exc

    if not addresses:
        raise UnsafeAPITargetError("The configured API hostname has no verified addresses.")

    address_objects = [ipaddress.ip_address(value) for value in addresses]
    if origin.is_loopback:
        if any(not address.is_loopback for address in address_objects):
            raise UnsafeAPITargetError("A loopback API name resolved outside loopback.")
    elif any(not _is_global_unicast(address) for address in address_objects):
        raise UnsafeAPITargetError("The API hostname resolved to a private or reserved address.")

    return addresses


class PinnedNetworkBackend(httpcore.NetworkBackend):
    """Connect to a vetted numeric address while retaining the URL hostname for TLS."""

    def __init__(
        self,
        hostname: str,
        port: int,
        address: str,
        backend: httpcore.NetworkBackend | None = None,
    ) -> None:
        self._hostname = hostname.lower()
        self._port = port
        self._address = ipaddress.ip_address(address).compressed
        self._backend = backend or httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        if host.lower() != self._hostname or port != self._port:
            raise httpcore.ConnectError("Connection origin did not match the verified API origin.")

        stream = self._backend.connect_tcp(
            host=self._address,
            port=self._port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        peer = stream.get_extra_info("server_addr")
        try:
            peer_ip = ipaddress.ip_address(peer[0]).compressed if peer else None
            peer_port = peer[1] if peer else None
        except (IndexError, TypeError, ValueError):
            peer_ip = None
            peer_port = None

        if peer_ip != self._address or peer_port != self._port:
            stream.close()
            raise httpcore.ConnectError("The TCP peer did not match the verified API address.")
        return stream

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("Unix socket API targets are not allowed.")

    def sleep(self, seconds: float) -> None:
        self._backend.sleep(seconds)


class _HTTPcoreResponseStream(httpx.SyncByteStream):
    """Adapt a public httpcore response stream to HTTPX's public stream API."""

    def __init__(self, stream: Iterable[bytes]) -> None:
        self._stream = stream

    def __iter__(self):
        yield from self._stream

    def close(self) -> None:
        close = getattr(self._stream, "close", None)
        if close is not None:
            close()


class _BudgetedResponse(httpx.Response):
    """Release one process response slot on close or when the response is collected."""

    def __init__(self, *args: Any, release: Callable[[], None], **kwargs: Any) -> None:
        self._budget_finalizer = None
        super().__init__(*args, **kwargs)
        self._budget_finalizer = weakref.finalize(self, release)

    def close(self) -> None:
        try:
            super().close()
        finally:
            finalizer = self._budget_finalizer
            if finalizer is not None:
                finalizer()


class PinnedHTTPTransport(httpx.BaseTransport):
    """HTTPX transport backed by an httpcore pool with a pinned network backend."""

    def __init__(
        self,
        origin: _Origin,
        address: str,
        *,
        backend: httpcore.NetworkBackend | None = None,
        ca_bundle: str | None = None,
    ) -> None:
        # HTTPX verify=True uses certifi's roots. Keep that trust policy explicit
        # while preserving hostname checks and SNI in httpcore's TLS handshake.
        self._ssl_context = ssl.create_default_context(cafile=ca_bundle or certifi.where())
        network_backend = PinnedNetworkBackend(
            origin.host,
            origin.port,
            address,
            backend=backend,
        )
        self.connection_pool = httpcore.ConnectionPool(
            ssl_context=self._ssl_context,
            max_connections=1,
            max_keepalive_connections=0,
            retries=0,
            network_backend=network_backend,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        core_response = self.connection_pool.handle_request(core_request)
        return httpx.Response(
            status_code=core_response.status,
            headers=core_response.headers,
            stream=_HTTPcoreResponseStream(core_response.stream),
            extensions=core_response.extensions,
            request=request,
        )

    def close(self) -> None:
        self.connection_pool.close()


TransportFactory = Callable[[str, int, str], httpx.BaseTransport]


class SafeAPIClient:
    """Dashboard API client restricted to configured origins and verified addresses."""

    def __init__(
        self,
        api_url: str,
        allowed_origins: str | Sequence[str],
        owner_token: str,
        resolver: Callable[[str, int], Iterable[str]] | None = None,
        transport_factory: TransportFactory | None = None,
        ca_bundle: str | None = None,
    ) -> None:
        self._origin = _parse_origin(api_url)
        if self._origin not in _parse_allowed_origins(allowed_origins):
            raise UnsafeAPITargetError("The configured API origin is not allowlisted.")
        self._owner_token = owner_token
        self._resolver = resolver or _resolve_addresses
        self._transport_factory = transport_factory or (
            lambda host, port, address: PinnedHTTPTransport(
                _Origin(self._origin.scheme, host, port), address, ca_bundle=ca_bundle
            )
        )

    @property
    def origin_url(self) -> str:
        return self._origin.url

    def request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = False,
        json_body: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> httpx.Response:
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or path.startswith("//")
            or "\\" in path
            or "?" in path
            or "#" in path
            or any(ord(character) < 32 for character in path)
        ):
            raise InvalidAPIPathError("API requests must use a path on the configured origin.")
        if authenticated and not self._owner_token:
            raise APIClientError("Owner token is required for this API request.")

        if not _RESPONSE_BUDGET.acquire(timeout=max(0.0, timeout)):
            raise APIResponseCapacityError("Dashboard API response capacity is temporarily full.")
        response_keeps_budget = False

        try:
            addresses = _validated_addresses(self._origin, self._resolver)
            transport = self._transport_factory(
                self._origin.host,
                self._origin.port,
                addresses[0],
            )
            headers = {"Accept-Encoding": "identity"}
            if authenticated:
                headers["X-Owner-Token"] = self._owner_token

            with httpx.Client(
                transport=transport,
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
            ) as client:
                with client.stream(
                    method,
                    f"{self._origin.url}{path}",
                    headers=headers,
                    json=json_body,
                ) as response:
                    if 300 <= response.status_code < 400:
                        raise RedirectNotAllowedError(
                            "The API returned a redirect; it was not followed."
                        )

                    self._reject_encoded_response(response.headers)
                    content_length = self._content_length(response.headers)
                    if content_length is not None and content_length > MAX_RESPONSE_BYTES:
                        raise APIResponseTooLargeError(
                            "The API response exceeds the 2 MiB limit."
                        )

                    chunks: list[bytes] = []
                    body_size = 0
                    for chunk in response.iter_raw(chunk_size=_RESPONSE_CHUNK_BYTES):
                        body_size += len(chunk)
                        if body_size > MAX_RESPONSE_BYTES:
                            raise APIResponseTooLargeError(
                                "The API response exceeds the 2 MiB limit."
                            )
                        chunks.append(chunk)

                    response_has_body = (
                        method.upper() != "HEAD"
                        and response.status_code not in {204, 205, 304}
                        and not 100 <= response.status_code < 200
                    )
                    if (
                        response_has_body
                        and content_length is not None
                        and body_size != content_length
                    ):
                        raise APIResponseProtocolError(
                            "The API response length did not match its Content-Length."
                        )

                    # Join once into HTTPX's normal bytes-backed response. This
                    # avoids first copying all chunks into bytearray and then
                    # copying that full buffer again with bytes(body).
                    body = b"".join(chunks)
                    chunks.clear()
                    result = _BudgetedResponse(
                        status_code=response.status_code,
                        headers=response.headers,
                        content=body,
                        extensions=response.extensions,
                        request=response.request,
                        release=_RESPONSE_BUDGET.release,
                    )
                    response_keeps_budget = True
                    return result
        except (httpx.TimeoutException, httpcore.TimeoutException):
            raise APIRequestTimeoutError("The API request timed out.") from None
        except (httpx.NetworkError, httpcore.NetworkError):
            raise APIConnectionError("The API connection failed.") from None
        except (httpx.ProtocolError, httpcore.ProtocolError):
            raise APIResponseProtocolError("The API response could not be read safely.") from None
        finally:
            if not response_keeps_budget:
                _RESPONSE_BUDGET.release()

    @staticmethod
    def _reject_encoded_response(headers: httpx.Headers) -> None:
        encodings = headers.get_list("content-encoding")
        for header_value in encodings:
            for encoding in header_value.split(","):
                if encoding.strip().lower() != "identity":
                    raise UnsupportedAPIContentEncodingError(
                        "The API returned an unsupported content encoding."
                    )

    @staticmethod
    def _content_length(headers: httpx.Headers) -> int | None:
        values = headers.get_list("content-length")
        if values and headers.get_list("transfer-encoding"):
            raise APIResponseProtocolError(
                "The API returned conflicting response framing headers."
            )
        if not values:
            return None
        if len(values) != 1:
            raise APIResponseProtocolError("The API returned an invalid Content-Length.")

        value = values[0].strip()
        if not value or not value.isascii() or not value.isdecimal():
            raise APIResponseProtocolError("The API returned an invalid Content-Length.")

        normalized = value.lstrip("0") or "0"
        maximum = str(MAX_RESPONSE_BYTES)
        if len(normalized) > len(maximum):
            raise APIResponseTooLargeError("The API response exceeds the 2 MiB limit.")
        content_length = int(normalized)
        if content_length > MAX_RESPONSE_BYTES:
            raise APIResponseTooLargeError("The API response exceeds the 2 MiB limit.")
        return content_length

    def get_health(self) -> httpx.Response:
        return self.request("GET", "/health", timeout=3.0)

    def list_tasks(self) -> httpx.Response:
        return self.request("GET", "/api/tasks", authenticated=True)

    def create_task(self, title: str, description: str) -> httpx.Response:
        return self.request(
            "POST",
            "/api/tasks",
            authenticated=True,
            json_body={"title": title, "description": description},
        )

    def get_task(self, task_id: str) -> httpx.Response:
        safe_task_id = quote(str(task_id), safe="")
        return self.request(
            "GET",
            f"/api/tasks/{safe_task_id}",
            authenticated=True,
        )
