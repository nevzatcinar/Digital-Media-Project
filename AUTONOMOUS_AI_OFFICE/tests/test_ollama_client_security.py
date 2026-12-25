from __future__ import annotations

import json
from typing import Any

import httpcore
import httpx
import pytest

from app.llm.ollama_client import MAX_OLLAMA_RESPONSE_BYTES, OllamaClient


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


def _client(handler: Any) -> OllamaClient:
    return OllamaClient(transport_factory=lambda: httpx.MockTransport(handler))


def _valid_body(content: bytes = b"hello") -> bytes:
    return b'{"message":{"content":"' + content + b'"}}'


def test_normal_json_response_uses_identity_and_validates_ollama_shape() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json", "Content-Length": str(len(_valid_body()))},
            stream=TrackingByteStream([_valid_body()]),
        )

    assert _client(handler).generate("system", "user") == "hello"
    assert len(requests) == 1
    assert requests[0].headers["Accept-Encoding"] == "identity"


def test_json_schema_response_format_is_sent_to_local_chat_api() -> None:
    requests: list[httpx.Request] = []
    schema = {
        "type": "object",
        "properties": {"subtasks": {"type": "array"}},
        "required": ["subtasks"],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=TrackingByteStream([_valid_body()]))

    assert _client(handler).generate(
        "system", "user", response_format=schema
    ) == "hello"
    assert json.loads(requests[0].content)["format"] == schema


def test_response_at_exact_limit_is_accepted() -> None:
    prefix = b'{"message":{"content":"'
    suffix = b'"}}'
    body = prefix + (b"x" * (MAX_OLLAMA_RESPONSE_BYTES - len(prefix) - len(suffix))) + suffix
    assert len(body) == MAX_OLLAMA_RESPONSE_BYTES
    stream = TrackingByteStream(
        [body[index : index + 65536] for index in range(0, len(body), 65536)]
    )

    result = _client(lambda _request: httpx.Response(200, stream=stream)).generate("s", "u")

    assert len(result) == MAX_OLLAMA_RESPONSE_BYTES - len(prefix) - len(suffix)
    assert stream.iterated
    assert stream.closed


def test_actual_stream_over_limit_is_rejected_and_closed() -> None:
    stream = TrackingByteStream([b"x" * (MAX_OLLAMA_RESPONSE_BYTES + 1)])

    with pytest.raises(RuntimeError, match="limit|boyut|büyük"):
        _client(lambda _request: httpx.Response(200, stream=stream)).generate("s", "u")

    assert stream.iterated
    assert stream.closed


def test_large_content_length_is_rejected_without_reading_body() -> None:
    stream = TrackingByteStream([_valid_body()])
    response = httpx.Response(
        200,
        headers={"Content-Length": str(MAX_OLLAMA_RESPONSE_BYTES + 1)},
        stream=stream,
    )

    with pytest.raises(RuntimeError):
        _client(lambda _request: response).generate("s", "u")

    assert not stream.iterated
    assert stream.closed


@pytest.mark.parametrize("content_length", ["bad", "1, 1", "-1"])
def test_malformed_content_length_is_rejected_before_reading(content_length: str) -> None:
    stream = TrackingByteStream([_valid_body()])
    response = httpx.Response(
        200,
        headers=[("Content-Length", content_length)],
        stream=stream,
    )

    with pytest.raises(RuntimeError):
        _client(lambda _request: response).generate("s", "u")

    assert not stream.iterated
    assert stream.closed


def test_duplicate_content_length_headers_are_rejected_before_reading() -> None:
    stream = TrackingByteStream([_valid_body()])
    response = httpx.Response(
        200,
        headers=[("Content-Length", "1"), ("Content-Length", "1")],
        stream=stream,
    )

    with pytest.raises(RuntimeError):
        _client(lambda _request: response).generate("s", "u")

    assert not stream.iterated
    assert stream.closed


def test_missing_content_length_does_not_bypass_actual_limit() -> None:
    stream = TrackingByteStream([b"x" * (MAX_OLLAMA_RESPONSE_BYTES + 1)])

    with pytest.raises(RuntimeError):
        _client(lambda _request: httpx.Response(200, stream=stream)).generate("s", "u")

    assert stream.iterated
    assert stream.closed


@pytest.mark.parametrize("encoding", ["gzip", "gzip, identity"])
def test_compressed_or_multi_encoded_responses_are_rejected_without_reading(
    encoding: str,
) -> None:
    stream = TrackingByteStream([b"not consumed"])
    response = httpx.Response(
        200,
        headers={"Content-Encoding": encoding},
        stream=stream,
    )

    with pytest.raises(RuntimeError):
        _client(lambda _request: response).generate("s", "u")

    assert not stream.iterated
    assert stream.closed


def test_invalid_json_is_rejected_and_stream_is_closed() -> None:
    stream = TrackingByteStream([b"{invalid json"])

    with pytest.raises(RuntimeError):
        _client(lambda _request: httpx.Response(200, stream=stream)).generate("s", "u")

    assert stream.closed


@pytest.mark.parametrize(
    "body",
    [b"[]", b"{}", b'{"message":{}}', b'{"message":{"content":3}}', b'{"message":{"content":"   "}}'],
)
def test_invalid_ollama_response_schema_is_rejected(body: bytes) -> None:
    stream = TrackingByteStream([body])

    with pytest.raises(RuntimeError):
        _client(lambda _request: httpx.Response(200, stream=stream)).generate("s", "u")

    assert stream.closed


@pytest.mark.parametrize("length_delta", [-1, 1])
def test_content_length_mismatch_is_rejected(length_delta: int) -> None:
    body = _valid_body()
    stream = TrackingByteStream([body])
    response = httpx.Response(
        200,
        headers={"Content-Length": str(len(body) + length_delta)},
        stream=stream,
    )

    with pytest.raises(RuntimeError):
        _client(lambda _request: response).generate("s", "u")

    assert stream.closed


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("secret timeout detail"),
        httpx.ConnectError("secret connection detail"),
        httpcore.ReadTimeout("secret core timeout"),
        httpcore.ConnectError("secret core connection detail"),
        httpcore.RemoteProtocolError("secret protocol detail"),
    ],
)
def test_transport_failures_are_controlled_without_leaking_details(
    failure: Exception,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise failure

    with pytest.raises(RuntimeError) as raised:
        _client(handler).generate("s", "u")

    assert "secret" not in str(raised.value)
    assert str(failure) not in str(raised.value)
    assert raised.value.__cause__ is None
