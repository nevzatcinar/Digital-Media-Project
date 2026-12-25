"""Bounded, identity-encoded HTTP client for the local Ollama service."""

from __future__ import annotations

import json
from typing import Any, Callable, Literal

import httpcore
import httpx

from app.config import settings


MAX_OLLAMA_RESPONSE_BYTES = 2 * 1024 * 1024
_RESPONSE_CHUNK_BYTES = 64 * 1024


class OllamaClientError(RuntimeError):
    """Controlled Ollama failure with a safe diagnostic category."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class OllamaClient:
    def __init__(
        self,
        transport_factory: Callable[[], httpx.BaseTransport] | None = None,
    ) -> None:
        self.base_url = settings.ollama_base_url.rstrip("/")
        self.model = settings.ollama_model
        self.timeout = settings.ollama_timeout
        self._transport_factory = transport_factory

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        response_format: Literal["json"] | dict[str, Any] | None = None,
    ) -> str:
        url = f"{self.base_url}/api/chat"
        payload = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if response_format is not None:
            payload["format"] = response_format

        try:
            transport = self._transport_factory() if self._transport_factory else None
            with httpx.Client(
                transport=transport,
                timeout=self.timeout,
                trust_env=False,
            ) as client:
                with client.stream(
                    "POST",
                    url,
                    json=payload,
                    headers={"Accept-Encoding": "identity"},
                ) as response:
                    content_length = self._content_length(response.headers)
                    if content_length is not None and content_length > MAX_OLLAMA_RESPONSE_BYTES:
                        raise OllamaClientError(
                            "response_too_large",
                            "Ollama yanıtı izin verilen boyut sınırını aşıyor.",
                        )

                    self._reject_encoded_response(response.headers)
                    response.raise_for_status()

                    body = bytearray()
                    for chunk in response.iter_raw(chunk_size=_RESPONSE_CHUNK_BYTES):
                        if len(body) + len(chunk) > MAX_OLLAMA_RESPONSE_BYTES:
                            raise OllamaClientError(
                                "response_too_large",
                                "Ollama yanıtı izin verilen boyut sınırını aşıyor."
                            )
                        body.extend(chunk)

                    if content_length is not None and len(body) != content_length:
                        raise OllamaClientError(
                            "response_invalid", "Ollama yanıt uzunluğu tutarsız."
                        )

            return self._validated_content(body)
        except (httpx.TimeoutException, httpcore.TimeoutException):
            raise OllamaClientError("timeout", "Ollama yanıt süresi aşıldı.") from None
        except (httpx.ConnectError, httpcore.ConnectError):
            raise OllamaClientError("unavailable", "Ollama sunucusuna bağlanılamadı.") from None
        except (httpx.NetworkError, httpcore.NetworkError):
            raise OllamaClientError("network_error", "Ollama bağlantısı tamamlanamadı.") from None
        except (httpx.ProtocolError, httpcore.ProtocolError):
            raise OllamaClientError("protocol_error", "Ollama yanıtı güvenli biçimde okunamadı.") from None
        except httpx.HTTPStatusError:
            raise OllamaClientError("request_failed", "Ollama isteği başarısız oldu.") from None

    @staticmethod
    def _reject_encoded_response(headers: httpx.Headers) -> None:
        for header in headers.get_list("content-encoding"):
            encodings = header.split(",")
            if not encodings or any(
                encoding.strip().lower() != "identity" for encoding in encodings
            ):
                raise OllamaClientError(
                    "response_invalid",
                    "Ollama yanıtı desteklenmeyen içerik kodlaması kullanıyor.",
                )

    @staticmethod
    def _content_length(headers: httpx.Headers) -> int | None:
        values = headers.get_list("content-length")
        if values and headers.get_list("transfer-encoding"):
            raise OllamaClientError("response_invalid", "Ollama yanıt çerçevelemesi tutarsız.")
        if not values:
            return None
        if len(values) != 1:
            raise OllamaClientError("response_invalid", "Ollama yanıt uzunluğu geçersiz.")

        value = values[0].strip()
        if not value or not value.isascii() or not value.isdecimal():
            raise OllamaClientError("response_invalid", "Ollama yanıt uzunluğu geçersiz.")

        normalized = value.lstrip("0") or "0"
        maximum = str(MAX_OLLAMA_RESPONSE_BYTES)
        if len(normalized) > len(maximum):
            raise OllamaClientError(
                "response_too_large", "Ollama yanıtı izin verilen boyut sınırını aşıyor."
            )
        content_length = int(normalized)
        if content_length > MAX_OLLAMA_RESPONSE_BYTES:
            raise OllamaClientError(
                "response_too_large", "Ollama yanıtı izin verilen boyut sınırını aşıyor."
            )
        return content_length

    @staticmethod
    def _validated_content(body: bytearray) -> str:
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, RecursionError):
            raise OllamaClientError(
                "response_invalid", "Ollama geçerli JSON yanıtı döndürmedi."
            ) from None

        if not isinstance(data, dict):
            raise OllamaClientError("response_invalid", "Ollama yanıt şeması geçersiz.")
        message = data.get("message")
        if not isinstance(message, dict):
            raise OllamaClientError("response_invalid", "Ollama yanıt şeması geçersiz.")
        content = message.get("content")
        if not isinstance(content, str):
            raise OllamaClientError("response_invalid", "Ollama yanıt şeması geçersiz.")
        if not content.strip():
            raise OllamaClientError("empty_response", "Ollama boş veya geçersiz yanıt döndürdü.")
        return content.strip()


ollama_client = OllamaClient()
