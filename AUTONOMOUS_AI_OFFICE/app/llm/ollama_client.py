"""Bounded, identity-encoded HTTP client for the local Ollama service."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Callable, Literal
import unicodedata

import httpcore
import httpx

from app.audit_validation import (
    compute_default_requested_num_ctx,
    extract_verified_model_context_limit,
    select_chat_num_ctx,
    validate_requested_num_ctx,
    verify_runtime_context_hmac,
)
from app.config import settings
from app.models import (
    MAX_RUNTIME_CONTEXT_TOKENS,
    MIN_RUNTIME_CONTEXT_TOKENS,
    RuntimeContextCapacity,
    serialize_runtime_context_for_signing,
)


MAX_OLLAMA_RESPONSE_BYTES = 2 * 1024 * 1024
_RESPONSE_CHUNK_BYTES = 64 * 1024
DEFAULT_RUNTIME_CONTEXT_TTL_SECONDS = 60.0
_ARCH_IDENTIFIER_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.-")


class OllamaClientError(RuntimeError):
    """Controlled Ollama failure with a safe diagnostic category."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON property")
        result[key] = value
    return result


def _extract_request_bound_show_context_limit(show_payload: Mapping[str, Any]) -> int:
    """Extract real context_length from a standard Ollama /api/show response.

    Standard Ollama POST /api/show responses omit a top-level `model` field and
    carry model metadata bound to the synchronous request context (`{"model": ...}`).
    This helper does NOT fabricate a `model` field; it enforces the exact same
    model_info architecture, context_length bounds, and conflict checks as Stage 1.
    If a `model` key IS present in the response, callers must route through Stage 1's
    `extract_verified_model_context_limit` so mismatched/null/blank identities fail closed.
    """
    if "details" in show_payload and show_payload["details"] is not None:
        if not isinstance(show_payload["details"], Mapping):
            raise ValueError("details field is invalid")

    model_info = show_payload.get("model_info")
    if not isinstance(model_info, Mapping):
        raise ValueError("model_info is missing or invalid")

    architecture = model_info.get("general.architecture")
    if (
        not isinstance(architecture, str)
        or not (1 <= len(architecture) <= 64)
        or any(ch not in _ARCH_IDENTIFIER_CHARS for ch in architecture)
    ):
        raise ValueError("general.architecture is missing or invalid")

    exact_key = f"{architecture}.context_length"
    if exact_key not in model_info:
        raise ValueError("architecture context_length field is missing")

    context_limit = model_info[exact_key]
    if type(context_limit) is not int or not (
        MIN_RUNTIME_CONTEXT_TOKENS <= context_limit <= MAX_RUNTIME_CONTEXT_TOKENS
    ):
        raise ValueError("architecture context_length is invalid")

    for key, value in model_info.items():
        if isinstance(key, str) and key.endswith(".context_length") and key != exact_key:
            if type(value) is not int or value != context_limit:
                raise ValueError("conflicting context_length fields in model_info")

    return context_limit


class OllamaClient:
    def __init__(
        self,
        transport_factory: Callable[[], httpx.BaseTransport] | None = None,
    ) -> None:
        self.base_url = settings.ollama_base_url.rstrip("/")
        self.model = settings.ollama_model
        self.timeout = settings.ollama_timeout
        self._transport_factory = transport_factory
        self._proof_key: bytes = secrets.token_bytes(32)

    def verify_runtime_context_proof(self, proof: RuntimeContextCapacity) -> bool:
        """Verify a RuntimeContextCapacity proof using the Stage 1 HMAC helper."""
        return verify_runtime_context_hmac(proof, proof_key=self._proof_key)

    def verify_runtime_context_capacity(
        self,
        *,
        requested_num_ctx: int | None = None,
        ttl_seconds: float = DEFAULT_RUNTIME_CONTEXT_TTL_SECONDS,
    ) -> RuntimeContextCapacity:
        """Query Ollama /api/show, validate real context_length, and issue an HMAC proof.

        Fail-closed: never trusts operator declarations, never fabricates a fake
        `model` field, rejects redirects, and never silently clamps requested_num_ctx.
        """
        if not isinstance(self.model, str) or not self.model.strip():
            raise OllamaClientError(
                "context_capacity_unverified",
                "Hedef Ollama model kimliği geçersiz.",
            )
        normalized_model = unicodedata.normalize("NFC", self.model).strip()
        normalized_base_url = unicodedata.normalize("NFC", self.base_url).strip().rstrip("/")
        if not normalized_base_url:
            raise OllamaClientError(
                "context_capacity_unverified",
                "Hedef Ollama sunucu adresi geçersiz.",
            )

        try:
            target_num_ctx = (
                compute_default_requested_num_ctx()
                if requested_num_ctx is None
                else requested_num_ctx
            )
        except ValueError:
            raise OllamaClientError(
                "context_capacity_unverified",
                "İstenen context kapasitesi geçersiz.",
            ) from None

        show_request_payload = {"model": normalized_model}
        show_payload = self._post_json(
            "/api/show",
            show_request_payload,
            reject_duplicate_keys=True,
        )

        try:
            if "model" in show_payload:
                # Response explicitly carries a `model` key: delegate directly to Stage 1
                # so null, empty, non-string, or mismatched model identities fail closed.
                model_context_limit = extract_verified_model_context_limit(
                    show_payload,
                    expected_model_name=normalized_model,
                )
            else:
                # Standard official Ollama POST /api/show response omits top-level `model`.
                # Correlate strictly with the non-redirected POST /api/show request context
                # (`{"model": normalized_model}`) without injecting a fake field.
                model_context_limit = _extract_request_bound_show_context_limit(
                    show_payload
                )

            effective_num_ctx = validate_requested_num_ctx(
                target_num_ctx,
                model_context_limit=model_context_limit,
            )
            verified_at = time.monotonic()
            canonical = serialize_runtime_context_for_signing(
                base_url=normalized_base_url,
                model_name=normalized_model,
                model_context_limit=model_context_limit,
                effective_num_ctx=effective_num_ctx,
                verified_at_monotonic=verified_at,
                ttl_seconds=ttl_seconds,
                source="ollama_show_and_request_option",
            )
            proof_token = hmac.new(
                self._proof_key,
                canonical,
                hashlib.sha256,
            ).hexdigest()
            return RuntimeContextCapacity(
                base_url=normalized_base_url,
                model_name=normalized_model,
                model_context_limit=model_context_limit,
                effective_num_ctx=effective_num_ctx,
                verified_at_monotonic=verified_at,
                ttl_seconds=ttl_seconds,
                source="ollama_show_and_request_option",
                proof_token=proof_token,
            )
        except Exception:
            raise OllamaClientError(
                "context_capacity_unverified",
                "Ollama model context kapasitesi çalışma zamanında doğrulanamadı.",
            ) from None

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        response_format: Literal["json"] | dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        runtime_context: RuntimeContextCapacity | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if response_format is not None:
            payload["format"] = response_format

        merged_options: dict[str, Any] = {}
        if options is not None:
            if not isinstance(options, dict):
                raise OllamaClientError(
                    "request_failed",
                    "Ollama seçenek biçimi geçersiz.",
                )
            merged_options.update(options)

        if runtime_context is not None:
            try:
                verified_num_ctx = select_chat_num_ctx(
                    runtime_context=runtime_context,
                    context_verifier=self.verify_runtime_context_proof,
                    expected_base_url=self.base_url,
                    expected_model_name=self.model,
                )
            except ValueError:
                raise OllamaClientError(
                    "context_capacity_unverified",
                    "Doğrulanmış Ollama context kanıtı geçersiz veya süresi dolmuş.",
                ) from None

            if "num_ctx" in merged_options and merged_options["num_ctx"] != verified_num_ctx:
                raise OllamaClientError(
                    "context_capacity_unverified",
                    "İstenen options.num_ctx doğrulanmış runtime kapasitesi ile eşleşmiyor.",
                )
            merged_options["num_ctx"] = verified_num_ctx

        if merged_options:
            payload["options"] = merged_options

        data = self._post_json("/api/chat", payload, reject_duplicate_keys=False)
        return self._extract_chat_content(data)

    def _post_json(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        reject_duplicate_keys: bool,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{endpoint}"
        try:
            transport = self._transport_factory() if self._transport_factory else None
            with httpx.Client(
                transport=transport,
                timeout=self.timeout,
                trust_env=False,
                follow_redirects=False,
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
                    if response.status_code != 200 or response.history:
                        raise OllamaClientError(
                            "request_failed", "Ollama isteği başarısız oldu."
                        )
                    if (
                        response.request.method != "POST"
                        or str(response.request.url) != url
                    ):
                        raise OllamaClientError(
                            "response_invalid", "Ollama yanıt kaynağı beklenen uç nokta ile uyuşmuyor."
                        )

                    body = bytearray()
                    for chunk in response.iter_raw(chunk_size=_RESPONSE_CHUNK_BYTES):
                        if len(body) + len(chunk) > MAX_OLLAMA_RESPONSE_BYTES:
                            raise OllamaClientError(
                                "response_too_large",
                                "Ollama yanıtı izin verilen boyut sınırını aşıyor.",
                            )
                        body.extend(chunk)

                    if content_length is not None and len(body) != content_length:
                        raise OllamaClientError(
                            "response_invalid", "Ollama yanıt uzunluğu tutarsız."
                        )

            return self._parse_json_object(
                body,
                reject_duplicate_keys=reject_duplicate_keys,
            )
        except OllamaClientError:
            raise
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
    def _parse_json_object(
        body: bytearray,
        *,
        reject_duplicate_keys: bool,
    ) -> dict[str, Any]:
        try:
            if reject_duplicate_keys:
                data = json.loads(body, object_pairs_hook=_unique_json_object)
            else:
                data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, RecursionError):
            raise OllamaClientError(
                "response_invalid", "Ollama geçerli JSON yanıtı döndürmedi."
            ) from None

        if not isinstance(data, dict):
            raise OllamaClientError("response_invalid", "Ollama yanıt şeması geçersiz.")
        return data

    @staticmethod
    def _extract_chat_content(data: dict[str, Any]) -> str:
        message = data.get("message")
        if not isinstance(message, dict):
            raise OllamaClientError("response_invalid", "Ollama yanıt şeması geçersiz.")
        content = message.get("content")
        if not isinstance(content, str):
            raise OllamaClientError("response_invalid", "Ollama yanıt şeması geçersiz.")
        if not content.strip():
            raise OllamaClientError("empty_response", "Ollama boş veya geçersiz yanıt döndürdü.")
        return content.strip()

    @staticmethod
    def _validated_content(body: bytearray) -> str:
        data = OllamaClient._parse_json_object(body, reject_duplicate_keys=False)
        return OllamaClient._extract_chat_content(data)


ollama_client = OllamaClient()
