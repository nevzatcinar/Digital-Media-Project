from __future__ import annotations

import base64
import socket
import ssl
import threading
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest

from dashboard.api_client import (
    APIClientError,
    SafeAPIClient,
    PinnedHTTPTransport,
    _Origin,
)


# Static, test-only root and localhost server certificate. The CA private key is
# intentionally not included; the leaf key is used only by this local test server.
_CA_PEM_B64 = "LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tCk1JSUJmVENDQVNPZ0F3SUJBZ0lVYmdLT1d6MytaQkpLV2RXN0pDS3Rjb0pVd3FNd0NnWUlLb1pJemowRUF3SXcKR3pFWk1CY0dBMVVFQXd3UVFVRlBJRlJsYzNRZ1VtOXZkQ0JEUVRBZUZ3MHlOakV5TWpFeU16TTVORFJhRncwMApNREE0TWpreU16TTVORFJhTUJzeEdUQVhCZ05WQkFNTUVFRkJUeUJVWlhOMElGSnZiM1FnUTBFd1dUQVRCZ2NxCmhrak9QUUlCQmdncWhrak9QUU1CQndOQ0FBUXJ1emx4VnphS0ZBb3BUSTJRUmpGektRTGc3bmx2NWRwQitVdUYKZGFkYmZBMXpDMmJrb1Blc3pXVm1FNHluMjY1NFl6RDhCVDVJaDdtVmgveVFVb3p0bzBVd1F6QVNCZ05WSFJNQgpBZjhFQ0RBR0FRSC9BZ0VBTUE0R0ExVWREd0VCL3dRRUF3SUJCakFkQmdOVkhRNEVGZ1FVWTV1V2EyOEpjb2VNCng0SE9NTnh0endsL3JVOHdDZ1lJS29aSXpqMEVBd0lEU0FBd1JRSWhBSlNoSnQrd2JGTHJBLzRFL2E2RG8zdG8KUWlFN0ZFMGFpdThKVVl2dmhueWFBaUJSQnRrdGl2bnpFTlA2U0IyNDZ1bGRLaFpuODFscWJkSzArOUp1VXR5NgpvUT09Ci0tLS0tRU5EIENFUlRJRklDQVRFLS0tLS0K"
_SERVER_CERT_PEM_B64 = "LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tCk1JSUIxakNDQVh5Z0F3SUJBZ0lVSW4ySTZWNG1nY2NHcnFVbDZuTVFrOFM2eklNd0NnWUlLb1pJemowRUF3SXcKR3pFWk1CY0dBMVVFQXd3UVFVRlBJRlJsYzNRZ1VtOXZkQ0JEUVRBZUZ3MHlOakV5TWpFeU16TTVORFJhRncwMApNREE0TWpreU16TTVORFJhTUIweEd6QVpCZ05WQkFNTUVtOW1abWxqWlMxaGNHa3VaWGhoYlhCc1pUQlpNQk1HCkJ5cUdTTTQ5QWdFR0NDcUdTTTQ5QXdFSEEwSUFCTnRxQStRdXdQdzdPa3hzeWh1eEttV0piZ1hES3JKYUp0dVIKRmNuSWtUdHpXbWFlS1U4NjZZUWcxYkMvZFdBbkZ5SGpNOVFLbVNRc3c2TWJ2REttd1Eyamdac3dnWmd3REFZRApWUjBUQVFIL0JBSXdBREFPQmdOVkhROEJBZjhFQkFNQ0JhQXdFd1lEVlIwbEJBd3dDZ1lJS3dZQkJRVUhBd0V3CkhRWURWUjBPQkJZRUZKVFFJV2tDR0lsZzRkdVNSc3RrRndRQnVZWExNQjhHQTFVZEl3UVlNQmFBRkdPYmxtdHYKQ1hLSGpNZUJ6akRjYmM4SmY2MVBNQ01HQTFVZEVRUWNNQnFDRW05bVptbGpaUzFoY0drdVpYaGhiWEJzWlljRQpmd0FBQVRBS0JnZ3Foa2pPUFFRREFnTklBREJGQWlFQTdBQzNCb0YyTlh4c1pFOUhKNURiNEkwZGJHdHA4YjZhClBtajQ2L3ByNG9RQ0lBamxJcUlBYlhqV1lIR0gvMno4bEd3YldvL0FZL1hlWFhFQ1RoMHV5SlA2Ci0tLS0tRU5EIENFUlRJRklDQVRFLS0tLS0K"
_SERVER_KEY_PEM_B64 = "LS0tLS1CRUdJTiBQUklWQVRFIEtFWS0tLS0tCk1JR0hBZ0VBTUJNR0J5cUdTTTQ5QWdFR0NDcUdTTTQ5QXdFSEJHMHdhd0lCQVFRZ2cvSnJzRzFjMUc0SC9qL0IKQU1ITWF0aE1WdWpNYk91M1MzTzg0NzMvOFpxaFJBTkNBQVRiYWdQa0xzRDhPenBNYk1vYnNTcGxpVzRGd3lxeQpXaWJia1JYSnlKRTdjMXBtbmlsUE91bUVJTld3djNWZ0p4Y2g0elBVQ3Bra0xNT2pHN3d5cHNFTgotLS0tLUVORCBQUklWQVRFIEtFWS0tLS0tCg=="
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


@pytest.fixture
def local_test_certificates(tmp_path: Path) -> tuple[Path, Path, Path]:
    ca = tmp_path / "test-ca.pem"
    cert = tmp_path / "server-cert.pem"
    key = tmp_path / "server-key.pem"
    ca.write_bytes(base64.b64decode(_CA_PEM_B64))
    cert.write_bytes(base64.b64decode(_SERVER_CERT_PEM_B64))
    key.write_bytes(base64.b64decode(_SERVER_KEY_PEM_B64))
    return ca, cert, key


def _start_local_tls_server(
    cert: Path,
    key: Path,
    body: bytes = b"ok",
) -> tuple[int, list[str | None], threading.Event, threading.Thread]:
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(certfile=str(cert), keyfile=str(key))
    sni_names: list[str | None] = []
    server_context.set_servername_callback(
        lambda _socket, server_name, _context: sni_names.append(server_name)
    )
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    connection_closed = threading.Event()

    def serve() -> None:
        try:
            listener.settimeout(5)
            raw_socket, _ = listener.accept()
            with raw_socket:
                raw_socket.settimeout(5)
                with server_context.wrap_socket(raw_socket, server_side=True) as tls_socket:
                    request = bytearray()
                    while b"\r\n\r\n" not in request:
                        chunk = tls_socket.recv(4096)
                        if not chunk:
                            return
                        request.extend(chunk)
                    response_head = (
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                        + f"Content-Length: {len(body)}\r\n".encode("ascii")
                        + b"Connection: close\r\n\r\n"
                    )
                    tls_socket.sendall(response_head + body)
                    while tls_socket.recv(4096):
                        pass
        except (OSError, ssl.SSLError, TimeoutError):
            pass
        finally:
            listener.close()
            connection_closed.set()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return port, sni_names, connection_closed, thread


def _transport(hostname: str, port: int, address: str, ca: Path) -> PinnedHTTPTransport:
    return PinnedHTTPTransport(
        _Origin("https", hostname, port),
        address,
        ca_bundle=str(ca),
    )


def test_real_local_tls_accepts_valid_hostname_and_sends_sni(
    local_test_certificates: tuple[Path, Path, Path],
) -> None:
    ca, cert, key = local_test_certificates
    port, sni_names, connection_closed, thread = _start_local_tls_server(cert, key)
    transport = _transport("office-api.example", port, "127.0.0.1", ca)

    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
        response = client.get(f"https://office-api.example:{port}/health")

    assert response.status_code == 200
    assert response.content == b"ok"
    assert sni_names == ["office-api.example"]
    assert connection_closed.wait(2)
    thread.join(timeout=1)


def test_real_local_tls_rejects_hostname_mismatch(
    local_test_certificates: tuple[Path, Path, Path],
) -> None:
    ca, cert, key = local_test_certificates
    port, sni_names, connection_closed, thread = _start_local_tls_server(cert, key)
    transport = _transport("wrong-api.example", port, "127.0.0.1", ca)

    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
        with pytest.raises(httpcore.ConnectError):
            client.get(f"https://wrong-api.example:{port}/health")

    assert sni_names == ["wrong-api.example"]
    assert connection_closed.wait(2)
    thread.join(timeout=1)


def test_custom_pinned_transport_rejects_oversized_tls_response_and_closes_source(
    local_test_certificates: tuple[Path, Path, Path],
) -> None:
    ca, cert, key = local_test_certificates
    body = b"x" * (MAX_RESPONSE_BYTES + 1)
    port, _sni_names, connection_closed, thread = _start_local_tls_server(cert, key, body)
    api_url = f"https://127.0.0.1:{port}"
    client = SafeAPIClient(
        api_url=api_url,
        allowed_origins=api_url,
        owner_token="test-token",
        transport_factory=lambda host, port, address: _transport(host, port, address, ca),
    )

    with pytest.raises(APIClientError) as raised:
        client.request("GET", "/health")

    assert type(raised.value).__name__ == "APIResponseTooLargeError"
    assert connection_closed.wait(2)
    thread.join(timeout=1)
