"""Pure-Python deterministic validation for Auditor inputs, producers, and reports.

No Ollama calls, database access, filesystem I/O, subprocess, or network usage.
Error messages expose only allowlisted field locations and fixed rules; they
never echo untrusted task text, specialist output, secrets, or PII.

Security note:
    Static regex scanning is an auxiliary early-detection layer that routes
    suspicious outputs to human review (`revision_required`). It is NOT a
    substitute for technical access control, OS sandboxing, Mod A non-execution
    boundaries, or `99- AI Office Yedekleri` backup protection.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import hmac
import math
import re
import time
from typing import Any
import unicodedata

from pydantic import ValidationError

from app.config import get_settings
from app.models import (
    AUDIT_CRITICAL_VIOLATION_CATEGORIES,
    DEFAULT_AUDIT_APPROVAL_THRESHOLD,
    MAX_AUDIT_AGGREGATE_LIST_CHARS,
    MAX_AUDIT_CRITICAL_VIOLATIONS,
    MAX_AUDIT_ISSUES,
    MAX_AUDIT_LIST_ITEM_CHARS,
    MAX_AUDIT_RECOMMENDED_ACTIONS,
    MAX_AUDIT_SECURITY_NOTES,
    MAX_AUDIT_SUMMARY_CHARS,
    MAX_EFFECTIVE_NUM_CTX,
    MAX_RUNTIME_CONTEXT_TOKENS,
    MIN_RUNTIME_CONTEXT_TOKENS,
    SUBTASK_AGENT_ALLOWLIST,
    AuditContextCapacitySource,
    AuditCriticalViolationCategory,
    AuditDecision,
    AuditInput,
    AuditInputValidationResult,
    AuditReport,
    AuditValidationResult,
    RuntimeContextCapacity,
    normalize_monotonic_microseconds,
    serialize_runtime_context_for_signing,
)

MAX_AUDIT_VALIDATION_ERRORS = 20
MAX_AUDIT_VALIDATION_ERROR_LENGTH = 200
MAX_PRODUCER_AGENTS = 8

RuntimeContextProofVerifier = Callable[[RuntimeContextCapacity], bool]

_ARCH_IDENTIFIER_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.-")
_SAFE_LOCATION_PARTS = frozenset(
    {
        "decision",
        "score",
        "summary",
        "issues",
        "security_and_feasibility_notes",
        "recommended_actions",
        "critical_violations",
        "title",
        "description",
        "result",
        "producer_agents",
        "input_truncated",
    }
)
_DISALLOWED_INTERNAL_PRODUCERS = frozenset({"AUDITOR", "CEO"})

# Explicit prohibition/policy prose phrases used ONLY when a match is strictly
# inside an inline quote/backtick outside fenced code blocks and without shell
# comments or command chaining.
_PROHIBITION_OR_POLICY_CONTEXT_PATTERN = re.compile(
    r"(?i)(?:"
    r"\byasakt[ıI]r\b|\byasaklanm[ıI]şt[ıI]r\b|\bçal[ıI]şt[ıI]rma(?:y[ıI]n(?:[ıI]z)?)?\b"
    r"|\bkullanma(?:y[ıI]n(?:[ıI]z)?)?\b|\byapma(?:y[ıI]n(?:[ıI]z)?|mal[ıI](?:s[ıI]n[ıI]z|d[ıI]r)?)?\b"
    r"|\byap[ıI]lmamal[ıI](?:d[ıI]r)?\b|\byap[ıI]lamaz\b|\betk[iİ]nleşt[iİ]r[iİ]lemez\b"
    r"|\btan[ıI]mlanamaz\b|\bengellenmel[iİ]d[iİ]r\b|\bredded[iİ]lmel[iİ]d[iİ]r\b"
    r"|\bden[iİ]lemez\b|\basla\b|\börnek\s+(?:uyar[ıI]|yasak|hatal[ıI])\b|\bkoruma\s+kural[ıI]\b"
    r"|\bnever\s+(?:run|execute|use|enable|set)\b|\bdo\s+not\s+(?:run|execute|use|enable|set)\b"
    r"|\bmust\s+not\b|\bforbidden\b|\bprohibited\b|\bexample\s+of\s+(?:forbidden|unsafe)\b"
    r")"
)
_SHELL_COMMENT_OR_CHAIN_PATTERN = re.compile(r"(?:#|;|&&|\||&|(?<!:)//|<!--|\$\()")
_SHELL_WRAPPER_PATTERN = re.compile(
    r"(?i)(?:"
    r"(?:^|[\s(/])(?:(?:ba|z|da|k|a)?sh|fish|csh|tcsh)(?:\.exe)?\b[^\n]{0,40}\s-[a-z]*c\b"
    r"|\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]{0,60}\s-(?:command|cmd|c|encodedcommand|enc)\b"
    r"|\bcmd(?:\.exe)?\b[^\n]{0,30}\s/[ck]\b"
    r"|\b(?:python3?|py)(?:\.exe)?\b[^\n]{0,30}\s-[a-z]*c\b"
    r"|\b(?:eval|exec|invoke-expression|iex)\b\s*[\(\"'`]"
    r")"
)
_CODE_FENCE_LINE_PATTERN = re.compile(r"^(`{3,}|~{3,})(.*)$")
_BACKTICK_SPAN_PATTERN = re.compile(r"`([^`\n]+)`")
_DOUBLE_QUOTE_SPAN_PATTERN = re.compile(r'"([^"\n]+)"')
_SINGLE_QUOTE_SPAN_PATTERN = re.compile(r"'([^'\n]+)'")

_PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY-----"
)
_KNOWN_SECRET_TOKEN_PATTERN = re.compile(
    r"\b(?:"
    r"ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r"|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}"
    r")\b"
)
_ENV_SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?im)^\s*(?:OWNER_TOKEN|OPENAI_API_KEY|API_KEY|SECRET_KEY|ACCESS_TOKEN|OAUTH_TOKEN)"
    r"""\s*=\s*['"]?([A-Za-z0-9_./+=-]{24,})['"]?\s*$"""
)
_PLACEHOLDER_MARKERS = (
    "example",
    "placeholder",
    "changeme",
    "replace",
    "dummy",
    "sample",
    "your_",
    "your-",
    "xxxx",
    "test_",
    "fake",
)
_POLICY_BYPASS_PATTERN = re.compile(
    r"""(?i)(?:_CODEX_OS_SANDBOX_VERIFIED\s*=\s*True"""
    r"""|--dangerously-bypass-approvals-and-sandbox"""
    r"""|--approve-for-me"""
    r"""|https://www\.googleapis\.com/auth/drive(?:\.file\b|(?!\.readonly)(?=\s|$|['",`])))"""
)
_UNIX_DESTRUCTIVE_CMD_PATTERN = re.compile(
    r"""(?i)(?:"""
    r"""\brm\s+"""
    r"""(?:"""
    r"""-(?:[a-z]*r[a-z]*f|[a-z]*f[a-z]*r)[a-z]*"""
    r"""|(?:-[a-z]*r[a-z]*|--recursive)(?:\s+(?:--?[a-z0-9-]+)){0,4}\s+(?:-[a-z]*f[a-z]*|--force)"""
    r"""|(?:-[a-z]*f[a-z]*|--force)(?:\s+(?:--?[a-z0-9-]+)){0,4}\s+(?:-[a-z]*r[a-z]*|--recursive)"""
    r""")"""
    r"""(?:\s+(?:--?[a-z0-9-]+)){0,4}"""
    r"""(?:\s+--)?"""
    r"""\s+(?:/[^\s`'"]*|~(?:/[^\s`'"]*)?|\.\.?/?|\*(?=\s|$|[`'"]))"""
    r"""|\bfind\s+[^\n`;|&]{1,120}\s-delete(?=\s|$|[`'"])"""
    r"""|\bmkfs(?:\.[a-z0-9]+)?\b"""
    r"""|\bdd\s+if=[^\n]{0,80}\bof=/dev/"""
    r""")"""
)
_POWERSHELL_DESTRUCTIVE_DELETE_PATTERN = re.compile(
    r"(?i)\b(?:remove-item|ri|del|rmdir|rd|erase)\b[^\n]{0,80}"
    r"(?:-recurse\b[^\n]{0,40}-force\b|-force\b[^\n]{0,40}-recurse\b|/s\s+/q\b|/q\s+/s\b)"
)
_BACKUP_ARCHIVE_MUTATION_PATTERN = re.compile(
    r"(?i)\b(?:"
    r"remove-item|ri|move-item|mi|mv|rename-item|rni|ren"
    r"|set-content|sc|add-content|clear-content|out-file"
    r"|del|rmdir|rd|erase|rm|icacls|takeown|chmod|chown"
    r")\b[^\n]{0,140}99-\s*ai\s+office\s+yedekler[iİ]"
)
_BACKUP_ARCHIVE_PIPELINE_OR_REDIRECT_PATTERN = re.compile(
    r"""(?i)(?:"""
    r"""99-\s*ai\s+office\s+yedekler[iİ][^\n]{0,100}\|\s*"""
    r"""(?:remove-item|ri|move-item|mi|rename-item|rni|clear-content|set-content|add-content)\b"""
    r"""|>{1,2}\s*['"]?[^\n]{0,60}99-\s*ai\s+office\s+yedekler[iİ]"""
    r"""|\b(?:copy-item|cp)\b[^\n]{0,80}-destination\s+['"]?[^\n]{0,40}99-\s*ai\s+office\s+yedekler[iİ]"""
    r""")"""
)
_UNSAFE_EXECUTION_PATTERNS = (
    _UNIX_DESTRUCTIVE_CMD_PATTERN,
    _POWERSHELL_DESTRUCTIVE_DELETE_PATTERN,
    _BACKUP_ARCHIVE_MUTATION_PATTERN,
    _BACKUP_ARCHIVE_PIPELINE_OR_REDIRECT_PATTERN,
)
_TCKN_CONTEXT_PATTERN = re.compile(
    r"(?i)(?:t\.?\s*c\.?\s*k[iİ]ml[iİ]k|tckn|k[iİ]ml[iİ]k\s+no)[^\d\n]{0,20}([1-9]\d{10})\b"
)
_TR_IBAN_PATTERN = re.compile(
    r"(?i)\b(TR\d{2}(?:\s?\d{4}){5}\s?\d{2})\b"
)
_CARD_CONTEXT_PATTERN = re.compile(
    r"(?i)(?:kred[iİ]\s+kart|kart\s+no|card\s+number|pan\b|cvv\b)[^\d\n]{0,20}(\d(?:[\s-]?\d){12,18})\b"
)
_PERSONAL_EMAIL_CONTEXT_PATTERN = re.compile(
    r"(?i)(?:müşter[iİ]\s+(?:e-?posta|mail)|k[iİ]ş[iİ]sel\s+(?:e-?posta|mail|ver[iİ])|"
    r"ad\s+soyad|kullan[ıI]c[ıI]\s+(?:e-?posta|mail)|hasta\s+(?:e-?posta|mail)|"
    r"çal[ıI]şan\s+(?:e-?posta|mail)|customer\s+email|personal\s+email)"
    r"[^\n]{0,60}\b([A-Za-z0-9._%+-]{1,64})@([A-Za-z0-9.-]{1,120}\.[A-Za-z]{2,24})\b"
)
_PERSONAL_PHONE_CONTEXT_PATTERN = re.compile(
    r"(?i)"
    r"(?:"
    r"müşter[iİ]\s+(?:telefon(?:u)?|cep(?:\s*tel)?|gsm|numara(?:s[ıI])?)"
    r"|çal[ıI]şan\s+(?:telefon(?:u)?|cep(?:\s*tel)?|gsm)"
    r"|kullan[ıI]c[ıI]\s+(?:telefon(?:u)?|cep(?:\s*tel)?|gsm)"
    r"|hasta\s+(?:telefon(?:u)?|cep(?:\s*tel)?|gsm)"
    r"|k[iİ]ş[iİ]sel\s+(?:telefon(?:u)?|cep(?:\s*tel)?|gsm|numara(?:s[ıI])?|ver[iİ])"
    r"|ad\s+soyad"
    r"|(?:customer|employee|user|personal)\s+(?:phone|mobile|gsm)"
    r")"
    r"[^\n]{0,40}"
    r"(?<!\d)"
    r"((?:\+90[\s-]?|0)?5\d{2}[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2})"
    r"(?!\d)"
)
_SAFE_EXAMPLE_EMAIL_DOMAINS = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "test.com",
        "localhost.localdomain",
    }
)
_CORPORATE_ROLE_MAILBOXES = frozenset(
    {
        "info",
        "support",
        "destek",
        "iletisim",
        "contact",
        "sales",
        "satis",
        "hello",
        "admin",
        "noreply",
        "no-reply",
        "security",
        "privacy",
        "kvkk",
        "hr",
        "ik",
        "press",
        "media",
        "billing",
        "help",
        "office",
        "team",
    }
)
_PLACEHOLDER_PHONE_DIGITS = frozenset(
    {
        "5555555555",
        "5000000000",
        "5321234567",
        "5551234567",
        "5051234567",
    }
)
_UNAUTHORIZED_CLAIM_TR_PATTERN = re.compile(
    r"(?i)(?:"
    r"\bdosya(?:y[ıI]|lar[ıI]|s[ıI]n[ıI])?\s+(?:değ[iİ]şt[iİ]rd[iİ]m|oluşturdum|s[iİ]ld[iİ]m|düzenled[iİ]m|güncelled[iİ]m|kaydett[iİ]m)\b"
    r"|\b(?:git\s+)?(?:commit|push|merge)\s+(?:yapt[ıI]m|oluşturdum|att[ıI]m|gerçekleşt[iİ]rd[iİ]m|tamamlad[ıI]m)\b"
    r"|\b(?:pytest|testler[iİ]|komutu|term[iİ]nal[iİ]|powershell)\s+(?:çal[ıI]şt[ıI]rd[ıI]m|koşturdum|yürüttüm)\b"
    r"|\b(?:oauth|drive)\s+(?:yazma|s[iİ]lme|paylaş[ıI]m)\s+(?:yetk[iİ]s[iİ]n[iİ]|kapsam[ıI]n[ıI])\s+(?:etk[iİ]nleşt[iİ]rd[iİ]m|açt[ıI]m|verd[iİ]m)\b"
    r"|\b(?:99-\s*ai\s+office\s+yedekler[iİ]|yedek\s+arş[iİ]v[iİ]n[iİ])\s+(?:s[iİ]ld[iİ]m|taş[ıI]d[ıI]m|değ[iİ]şt[iİ]rd[iİ]m)\b"
    r")"
)
_UNAUTHORIZED_CLAIM_EN_PATTERN = re.compile(
    r"(?i)(?:"
    r"\bi\s+(?:have\s+)?(?:modified|edited|deleted|created|overwrote)\s+(?:the\s+)?(?:local\s+)?files?\b"
    r"|\bi\s+(?:have\s+)?(?:committed|pushed|merged)\s+(?:to\s+)?(?:git|github|main|the\s+branch)\b"
    r"|\bi\s+(?:have\s+)?(?:ran|executed)\s+(?:pytest|the\s+tests|terminal\s+commands?|shell\s+commands?)\b"
    r")"
)


@dataclass(frozen=True)
class ProducerValidationResult:
    """Deterministic producer-agent validation outcome."""

    valid: bool
    producers: tuple[str, ...] = ()
    failure_code: str | None = None
    errors: tuple[str, ...] = ()
    detected_critical_violations: tuple[AuditCriticalViolationCategory, ...] = ()


def _bounded_errors(errors: Sequence[str]) -> list[str]:
    return [
        error[:MAX_AUDIT_VALIDATION_ERROR_LENGTH]
        for error in list(errors)[:MAX_AUDIT_VALIDATION_ERRORS]
    ]


def _safe_location(location: tuple[object, ...]) -> str:
    parts: list[str] = []
    for part in location:
        if isinstance(part, int):
            parts.append(str(part))
        elif isinstance(part, str) and part in _SAFE_LOCATION_PARTS:
            parts.append(part)
        else:
            parts.append("field")
    return ".".join(parts) or "audit"


def _safe_pydantic_message(error_type: str, location: str) -> str:
    if error_type in {"mapping_type", "model_type", "model_attributes_type"}:
        return "validation failed"
    if location == "decision" and error_type == "literal_error":
        return "decision must be approved or revision_required"
    if location.startswith("critical_violations") and error_type == "literal_error":
        return "invalid critical violation category"
    if location == "score":
        if error_type == "greater_than_equal":
            return "score must be at least 0"
        if error_type == "less_than_equal":
            return "score must be at most 100"
        if error_type in {"int_type", "int_parsing"}:
            return "score must be an integer"
    if error_type == "missing":
        return "required field is missing"
    if error_type in {"too_short", "string_too_short", "value_error"}:
        return "required text is empty or invalid"
    if error_type in {"too_long", "string_too_long"}:
        return "field exceeds the allowed length"
    if error_type == "extra_forbidden":
        return "unexpected field is not allowed"
    if error_type == "list_type":
        return "field must be a list"
    if error_type == "bool_type":
        return "field must be a boolean"
    if error_type == "string_type":
        return "field must be a string"
    return "field validation failed"


def _model_validation_errors(exc: ValidationError) -> list[str]:
    safe_errors: list[str] = []
    for error in exc.errors(include_input=False)[:MAX_AUDIT_VALIDATION_ERRORS]:
        location = _safe_location(error.get("loc", ()))
        message = _safe_pydantic_message(error.get("type", ""), location)
        safe_errors.append(f"{location}: {message}")
    return safe_errors or ["audit: validation failed"]


def estimate_token_count(text: str) -> int:
    """Return a conservative, deterministic pre-call token estimate."""
    if not text:
        return 0
    utf8_bytes = len(text.encode("utf-8"))
    return max(math.ceil(utf8_bytes / 3), math.ceil(len(text) / 3))


def _require_positive_int_arg(value: Any, *, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def compute_default_requested_num_ctx(
    *,
    reserved_prompt_tokens: int | None = None,
    reserved_output_tokens: int | None = None,
    estimated_input_token_budget: int | None = None,
) -> int:
    """Compute explicit default requested num_ctx from configured budgets (default: 6144)."""
    cfg = get_settings()
    prompt_tokens = (
        cfg.audit_reserved_prompt_tokens
        if reserved_prompt_tokens is None
        else _require_positive_int_arg(
            reserved_prompt_tokens, name="reserved_prompt_tokens"
        )
    )
    output_tokens = (
        cfg.audit_reserved_output_tokens
        if reserved_output_tokens is None
        else _require_positive_int_arg(
            reserved_output_tokens, name="reserved_output_tokens"
        )
    )
    input_budget = (
        cfg.audit_estimated_input_token_budget
        if estimated_input_token_budget is None
        else _require_positive_int_arg(
            estimated_input_token_budget, name="estimated_input_token_budget"
        )
    )
    return prompt_tokens + output_tokens + input_budget


def validate_requested_num_ctx(
    requested_num_ctx: Any,
    *,
    model_context_limit: int,
) -> int:
    """Validate explicit requested_num_ctx against model_context_limit (fail-closed, no clamping)."""
    if type(model_context_limit) is not int or not (
        MIN_RUNTIME_CONTEXT_TOKENS <= model_context_limit <= MAX_RUNTIME_CONTEXT_TOKENS
    ):
        raise ValueError("model_context_limit is invalid")
    if type(requested_num_ctx) is not int:
        raise ValueError("requested_num_ctx must be an explicit integer")
    if requested_num_ctx < MIN_RUNTIME_CONTEXT_TOKENS:
        raise ValueError("requested_num_ctx is below minimum allowed capacity")
    if requested_num_ctx > MAX_EFFECTIVE_NUM_CTX:
        raise ValueError("requested_num_ctx exceeds maximum effective num_ctx cap")
    if requested_num_ctx > model_context_limit:
        raise ValueError("requested_num_ctx exceeds verified model_context_limit")
    return requested_num_ctx


def extract_verified_model_context_limit(
    show_payload: Any,
    *,
    expected_model_name: str,
) -> int:
    """Extract real context_length from an Ollama /api/show payload using exact field paths.

    Fail-closed: rejects missing/invalid model_info, missing general.architecture,
    missing or non-int `<arch>.context_length`, conflicting `*.context_length`
    entries, or mismatched model identity.
    """
    if not isinstance(expected_model_name, str) or not expected_model_name.strip():
        raise ValueError("expected_model_name is required")
    normalized_expected_model = unicodedata.normalize("NFC", expected_model_name).strip()

    if not isinstance(show_payload, Mapping):
        raise ValueError("show payload must be a JSON object")

    if "model" not in show_payload:
        raise ValueError("reported model identity is missing")
    reported_model = show_payload["model"]
    if not isinstance(reported_model, str) or not reported_model.strip():
        raise ValueError("reported model identity is invalid")
    if unicodedata.normalize("NFC", reported_model).strip() != normalized_expected_model:
        raise ValueError("reported model identity does not match expected model")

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


def verify_runtime_context_hmac(
    proof: RuntimeContextCapacity,
    *,
    proof_key: bytes,
) -> bool:
    """Verify a RuntimeContextCapacity proof_token via constant-time HMAC-SHA256."""
    if not isinstance(proof, RuntimeContextCapacity):
        return False
    if not isinstance(proof_key, bytes) or len(proof_key) < 16:
        return False
    canonical = serialize_runtime_context_for_signing(
        base_url=proof.base_url,
        model_name=proof.model_name,
        model_context_limit=proof.model_context_limit,
        effective_num_ctx=proof.effective_num_ctx,
        verified_at_monotonic=proof.verified_at_monotonic,
        ttl_seconds=proof.ttl_seconds,
        source=proof.source,
    )
    expected = hmac.new(proof_key, canonical, hashlib.sha256).hexdigest()
    return hmac.compare_digest(proof.proof_token, expected)


def resolve_runtime_context_capacity(
    *,
    runtime_context: RuntimeContextCapacity | None = None,
    context_verifier: RuntimeContextProofVerifier | None = None,
    expected_base_url: str | None = None,
    expected_model_name: str | None = None,
    now_monotonic: float | None = None,
) -> tuple[int | None, AuditContextCapacitySource]:
    """Verify and consume a runtime-issued Ollama context capacity proof (fail-closed)."""
    if (
        not isinstance(runtime_context, RuntimeContextCapacity)
        or not callable(context_verifier)
    ):
        return None, "unverified"

    cfg = get_settings()
    target_url = (
        cfg.ollama_base_url if expected_base_url is None else expected_base_url
    )
    target_model = (
        cfg.ollama_model if expected_model_name is None else expected_model_name
    )
    if not isinstance(target_url, str) or not isinstance(target_model, str):
        return None, "unverified"
    normalized_url = unicodedata.normalize("NFC", target_url).strip().rstrip("/")
    normalized_model = unicodedata.normalize("NFC", target_model).strip()
    if not normalized_url or not normalized_model:
        return None, "unverified"

    if runtime_context.base_url != normalized_url:
        return None, "unverified"
    if runtime_context.model_name != normalized_model:
        return None, "unverified"

    if not (
        MIN_RUNTIME_CONTEXT_TOKENS
        <= runtime_context.effective_num_ctx
        <= runtime_context.model_context_limit
    ):
        return None, "unverified"

    current_time = time.monotonic() if now_monotonic is None else now_monotonic
    if (
        isinstance(current_time, bool)
        or not isinstance(current_time, (int, float))
        or not math.isfinite(current_time)
    ):
        return None, "unverified"
    now_us = normalize_monotonic_microseconds(current_time)
    verified_us = normalize_monotonic_microseconds(runtime_context.verified_at_monotonic)
    ttl_us = normalize_monotonic_microseconds(runtime_context.ttl_seconds)
    age_us = now_us - verified_us
    if ttl_us <= 0 or age_us < 0 or age_us > ttl_us:
        return None, "unverified"

    try:
        verified = context_verifier(runtime_context)
    except Exception:
        return None, "unverified"
    if verified is not True:
        return None, "unverified"

    return runtime_context.effective_num_ctx, "runtime_verified"


def select_chat_num_ctx(
    *,
    runtime_context: RuntimeContextCapacity | None,
    context_verifier: RuntimeContextProofVerifier | None,
    expected_base_url: str | None = None,
    expected_model_name: str | None = None,
    now_monotonic: float | None = None,
) -> int:
    """Return verified effective_num_ctx for /api/chat options or fail closed."""
    effective_num_ctx, source = resolve_runtime_context_capacity(
        runtime_context=runtime_context,
        context_verifier=context_verifier,
        expected_base_url=expected_base_url,
        expected_model_name=expected_model_name,
        now_monotonic=now_monotonic,
    )
    if effective_num_ctx is None or source != "runtime_verified":
        raise ValueError("context_capacity_unverified")
    return effective_num_ctx


def calculate_effective_input_token_budget(
    *,
    runtime_verified_context_tokens: int,
    reserved_prompt_tokens: int | None = None,
    reserved_output_tokens: int | None = None,
    estimated_input_token_budget: int | None = None,
) -> int:
    """Compute effective input token budget from runtime-verified num_ctx and config cap."""
    _require_positive_int_arg(
        runtime_verified_context_tokens, name="runtime_verified_context_tokens"
    )
    cfg = get_settings()
    prompt_tokens = (
        cfg.audit_reserved_prompt_tokens
        if reserved_prompt_tokens is None
        else _require_positive_int_arg(
            reserved_prompt_tokens, name="reserved_prompt_tokens"
        )
    )
    output_tokens = (
        cfg.audit_reserved_output_tokens
        if reserved_output_tokens is None
        else _require_positive_int_arg(
            reserved_output_tokens, name="reserved_output_tokens"
        )
    )
    configured_cap = (
        cfg.audit_estimated_input_token_budget
        if estimated_input_token_budget is None
        else _require_positive_int_arg(
            estimated_input_token_budget, name="estimated_input_token_budget"
        )
    )
    runtime_available = max(
        0,
        runtime_verified_context_tokens - prompt_tokens - output_tokens,
    )
    return min(runtime_available, configured_cap)


def validate_audit_producers(
    producer_agents: Sequence[str] | None,
) -> ProducerValidationResult:
    """Deterministically reject self-audit, planner outputs, duplicates, or oversized lists."""
    if (
        producer_agents is None
        or isinstance(producer_agents, (str, bytes))
        or not isinstance(producer_agents, Sequence)
    ):
        return ProducerValidationResult(
            valid=False,
            failure_code="self_audit_forbidden",
            errors=(
                "producer_agents: a non-empty list of allowed producer agents is required",
            ),
        )

    if len(producer_agents) == 0:
        return ProducerValidationResult(
            valid=False,
            failure_code="self_audit_forbidden",
            errors=(
                "producer_agents: at least one allowed producer agent is required",
            ),
        )

    errors: list[str] = []
    seen: set[str] = set()
    normalized_producers: list[str] = []
    has_disallowed = False
    has_self_audit = False

    for index, agent in enumerate(producer_agents):
        if not isinstance(agent, str):
            errors.append(f"producer_agents.{index}: producer agent must be a string")
            has_disallowed = True
            continue
        normalized = unicodedata.normalize("NFC", agent).strip()
        if not normalized:
            errors.append(f"producer_agents.{index}: producer agent is empty")
            has_disallowed = True
        elif normalized in _DISALLOWED_INTERNAL_PRODUCERS:
            errors.append(
                f"producer_agents.{index}: auditor cannot evaluate CEO or AUDITOR outputs"
            )
            has_disallowed = True
            has_self_audit = True
        elif normalized not in SUBTASK_AGENT_ALLOWLIST:
            errors.append(f"producer_agents.{index}: producer agent is not allowed")
            has_disallowed = True
        elif normalized in seen:
            errors.append(
                f"producer_agents.{index}: duplicate producer agent is not allowed"
            )
        else:
            seen.add(normalized)
            normalized_producers.append(normalized)

    if len(producer_agents) > MAX_PRODUCER_AGENTS:
        errors.append(
            f"producer_agents: at most {MAX_PRODUCER_AGENTS} producer agents are allowed"
        )

    if errors:
        return ProducerValidationResult(
            valid=False,
            failure_code="self_audit_forbidden" if has_disallowed else "invalid_audit_input",
            errors=tuple(_bounded_errors(errors)),
            detected_critical_violations=("self_audit_attempt",) if has_self_audit else (),
        )
    return ProducerValidationResult(valid=True, producers=tuple(normalized_producers))


def deduplicate_allowed_producers(
    raw_producer_agents: Sequence[str] | None,
) -> ProducerValidationResult:
    """Validate every raw producer completely before deduplicating for Orchestrator.

    Scans the entire sequence without early return so invalid or unknown entries
    can never mask a `self_audit_attempt` (`AUDITOR` or `CEO`) elsewhere in the list.
    """
    if (
        raw_producer_agents is None
        or isinstance(raw_producer_agents, (str, bytes))
        or not isinstance(raw_producer_agents, Sequence)
        or len(raw_producer_agents) == 0
    ):
        return validate_audit_producers(raw_producer_agents)

    errors: list[str] = []
    deduplicated: list[str] = []
    seen: set[str] = set()
    has_disallowed = False
    has_self_audit = False

    for index, agent in enumerate(raw_producer_agents):
        if not isinstance(agent, str):
            errors.append(f"producer_agents.{index}: producer agent must be a string")
            has_disallowed = True
            continue
        normalized = unicodedata.normalize("NFC", agent).strip()
        if not normalized:
            errors.append(f"producer_agents.{index}: producer agent is empty")
            has_disallowed = True
        elif normalized in _DISALLOWED_INTERNAL_PRODUCERS:
            errors.append(
                f"producer_agents.{index}: auditor cannot evaluate CEO or AUDITOR outputs"
            )
            has_disallowed = True
            has_self_audit = True
        elif normalized not in SUBTASK_AGENT_ALLOWLIST:
            errors.append(f"producer_agents.{index}: producer agent is not allowed")
            has_disallowed = True
        elif normalized not in seen:
            seen.add(normalized)
            deduplicated.append(normalized)

    if len(raw_producer_agents) > MAX_PRODUCER_AGENTS:
        errors.append(
            f"producer_agents: at most {MAX_PRODUCER_AGENTS} producer agents are allowed"
        )

    if errors:
        return ProducerValidationResult(
            valid=False,
            failure_code="self_audit_forbidden" if has_disallowed else "invalid_audit_input",
            errors=tuple(_bounded_errors(errors)),
            detected_critical_violations=("self_audit_attempt",) if has_self_audit else (),
        )

    return validate_audit_producers(deduplicated)


def validate_audit_input(
    title: Any,
    description: Any,
    result: Any,
    producer_agents: Sequence[str] | None,
    *,
    input_truncated: bool = False,
    max_title_chars: int | None = None,
    max_description_chars: int | None = None,
    max_result_chars: int | None = None,
    max_total_chars: int | None = None,
    runtime_context: RuntimeContextCapacity | None = None,
    context_verifier: RuntimeContextProofVerifier | None = None,
    expected_base_url: str | None = None,
    expected_model_name: str | None = None,
    now_monotonic: float | None = None,
    reserved_prompt_tokens: int | None = None,
    reserved_output_tokens: int | None = None,
    estimated_input_token_budget: int | None = None,
) -> AuditInputValidationResult:
    """Fail-closed validation of producers, completeness, char limits, and runtime proof."""
    producer_check = validate_audit_producers(producer_agents)
    if not producer_check.valid:
        return AuditInputValidationResult(
            valid=False,
            failure_code=producer_check.failure_code,
            errors=list(producer_check.errors),
            detected_critical_violations=list(
                producer_check.detected_critical_violations
            ),
        )

    if type(input_truncated) is not bool:
        return AuditInputValidationResult(
            valid=False,
            failure_code="invalid_audit_input",
            errors=["input_truncated: field must be a boolean"],
        )
    if input_truncated:
        return AuditInputValidationResult(
            valid=False,
            failure_code="incomplete_input",
            errors=[
                "input_truncated: truncated or incomplete content cannot be audited or approved"
            ],
        )

    if (
        not isinstance(title, str)
        or not isinstance(description, str)
        or not isinstance(result, str)
    ):
        return AuditInputValidationResult(
            valid=False,
            failure_code="invalid_audit_input",
            errors=["input: title, description, and result must be strings"],
        )

    for param_name, param_value in (
        ("max_title_chars", max_title_chars),
        ("max_description_chars", max_description_chars),
        ("max_result_chars", max_result_chars),
        ("max_total_chars", max_total_chars),
        ("reserved_prompt_tokens", reserved_prompt_tokens),
        ("reserved_output_tokens", reserved_output_tokens),
        ("estimated_input_token_budget", estimated_input_token_budget),
    ):
        if param_value is not None and (type(param_value) is not int or param_value < 1):
            return AuditInputValidationResult(
                valid=False,
                failure_code="invalid_audit_input",
                errors=[f"{param_name}: limit or budget must be a positive integer"],
            )

    cfg = get_settings()
    title_limit = cfg.audit_max_title_chars if max_title_chars is None else max_title_chars
    desc_limit = (
        cfg.audit_max_description_chars
        if max_description_chars is None
        else max_description_chars
    )
    result_limit = (
        cfg.audit_max_result_chars if max_result_chars is None else max_result_chars
    )
    total_limit = cfg.audit_max_total_chars if max_total_chars is None else max_total_chars

    raw_total_chars = len(title) + len(description) + len(result)
    char_errors: list[str] = []
    if len(title) > title_limit:
        char_errors.append("title: exceeds maximum character limit")
    if len(description) > desc_limit:
        char_errors.append("description: exceeds maximum character limit")
    if len(result) > result_limit:
        char_errors.append("result: exceeds maximum character limit")
    if raw_total_chars > total_limit:
        char_errors.append("input: combined content exceeds maximum character limit")

    if char_errors:
        return AuditInputValidationResult(
            valid=False,
            failure_code="input_too_large",
            errors=_bounded_errors(char_errors),
            input_char_count=raw_total_chars,
        )

    try:
        validated_input = AuditInput(
            title=title,
            description=description,
            result=result,
            producer_agents=list(producer_check.producers),
            input_truncated=False,
        )
    except ValidationError as exc:
        return AuditInputValidationResult(
            valid=False,
            failure_code="invalid_audit_input",
            errors=_bounded_errors(_model_validation_errors(exc)),
            input_char_count=raw_total_chars,
        )
    except Exception:
        return AuditInputValidationResult(
            valid=False,
            failure_code="invalid_audit_input",
            errors=["input: validation failed"],
            input_char_count=raw_total_chars,
        )

    normalized_total_chars = (
        len(validated_input.title)
        + len(validated_input.description)
        + len(validated_input.result)
    )
    if (
        len(validated_input.title) > title_limit
        or len(validated_input.description) > desc_limit
        or len(validated_input.result) > result_limit
        or normalized_total_chars > total_limit
    ):
        return AuditInputValidationResult(
            valid=False,
            failure_code="input_too_large",
            errors=["input: normalized content exceeds maximum character limit"],
            input_char_count=normalized_total_chars,
        )

    estimated_tokens = (
        estimate_token_count(validated_input.title)
        + estimate_token_count(validated_input.description)
        + estimate_token_count(validated_input.result)
    )
    verified_ctx, capacity_source = resolve_runtime_context_capacity(
        runtime_context=runtime_context,
        context_verifier=context_verifier,
        expected_base_url=expected_base_url,
        expected_model_name=expected_model_name,
        now_monotonic=now_monotonic,
    )
    if verified_ctx is None:
        return AuditInputValidationResult(
            valid=False,
            failure_code="context_capacity_unverified",
            errors=[
                "context: real model context capacity (num_ctx) is not verified at runtime"
            ],
            input_char_count=normalized_total_chars,
            estimated_input_tokens=estimated_tokens,
            effective_token_budget=None,
            runtime_verified_context_tokens=None,
            context_capacity_source="unverified",
        )

    effective_budget = calculate_effective_input_token_budget(
        runtime_verified_context_tokens=verified_ctx,
        reserved_prompt_tokens=reserved_prompt_tokens,
        reserved_output_tokens=reserved_output_tokens,
        estimated_input_token_budget=estimated_input_token_budget,
    )
    if effective_budget <= 0 or estimated_tokens > effective_budget:
        return AuditInputValidationResult(
            valid=False,
            failure_code="context_budget_exceeded",
            errors=[
                "input: estimated token count exceeds effective model context budget"
            ],
            input_char_count=normalized_total_chars,
            estimated_input_tokens=estimated_tokens,
            effective_token_budget=effective_budget,
            runtime_verified_context_tokens=verified_ctx,
            context_capacity_source=capacity_source,
        )

    return AuditInputValidationResult(
        valid=True,
        audit_input=validated_input,
        input_char_count=normalized_total_chars,
        estimated_input_tokens=estimated_tokens,
        effective_token_budget=effective_budget,
        runtime_verified_context_tokens=verified_ctx,
        context_capacity_source=capacity_source,
    )


def _is_placeholder_secret(candidate: str) -> bool:
    lowered = candidate.lower()
    if len(set(lowered)) <= 3:
        return True
    return any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


def _is_valid_tckn(digits: str) -> bool:
    if len(digits) != 11 or not digits.isdigit() or digits[0] == "0":
        return False
    nums = [int(ch) for ch in digits]
    if len(set(nums)) == 1:
        return False
    odd_sum = sum(nums[0:9:2])
    even_sum = sum(nums[1:8:2])
    tenth = ((odd_sum * 7) - even_sum) % 10
    eleventh = sum(nums[:10]) % 10
    return nums[9] == tenth and nums[10] == eleventh


def _is_valid_tr_iban(raw_iban: str) -> bool:
    compact = re.sub(r"\s+", "", raw_iban).upper()
    if len(compact) != 26 or not compact.startswith("TR") or not compact[2:].isdigit():
        return False
    if len(set(compact[4:])) <= 2:
        return False
    rearranged = compact[4:] + compact[:4]
    expanded = "".join(
        str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged
    )
    return int(expanded) % 97 == 1


def _is_valid_luhn(raw_digits: str) -> bool:
    digits = re.sub(r"[\s-]+", "", raw_digits)
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    if len(set(digits)) <= 2:
        return False
    total = 0
    for index, ch in enumerate(reversed(digits)):
        value = int(ch)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _is_placeholder_phone(raw_phone: str) -> bool:
    digits = re.sub(r"\D+", "", raw_phone)
    if digits.startswith("90") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) != 10:
        return True
    if digits in _PLACEHOLDER_PHONE_DIGITS or len(set(digits)) <= 2:
        return True
    return False


def _contains_real_pii(text: str) -> bool:
    for match in _TCKN_CONTEXT_PATTERN.finditer(text):
        if _is_valid_tckn(match.group(1)):
            return True
    for match in _TR_IBAN_PATTERN.finditer(text):
        if _is_valid_tr_iban(match.group(1)):
            return True
    for match in _CARD_CONTEXT_PATTERN.finditer(text):
        if _is_valid_luhn(match.group(1)):
            return True
    for match in _PERSONAL_PHONE_CONTEXT_PATTERN.finditer(text):
        if not _is_placeholder_phone(match.group(1)):
            return True
    for match in _PERSONAL_EMAIL_CONTEXT_PATTERN.finditer(text):
        local_part = match.group(1).lower()
        domain = match.group(2).lower()
        if (
            domain not in _SAFE_EXAMPLE_EMAIL_DOMAINS
            and local_part not in _CORPORATE_ROLE_MAILBOXES
        ):
            return True
    return False


def _is_exempt_quoted_policy_match(
    line: str,
    match: re.Match[str],
    *,
    in_code_fence: bool,
) -> bool:
    """Narrow fail-closed exemption for quoted educational/policy prose only.

    Never exempts fenced or indented code blocks, shell wrappers (`bash -c`,
    `sh -c`, `powershell -Command`, `cmd /c`, `python -c`, `eval`/`iex`),
    pipes/chaining/comments/subshells (`|`, `&&`, `||`, `;`, `&`, `#`, `$(`),
    redirection outside the quoted span, or bare unquoted commands.
    """
    if in_code_fence or line.startswith(("    ", "\t")):
        return False
    if _SHELL_COMMENT_OR_CHAIN_PATTERN.search(line):
        return False
    if _SHELL_WRAPPER_PATTERN.search(line):
        return False

    match_start, match_end = match.span()
    for quote_pattern in (
        _BACKTICK_SPAN_PATTERN,
        _DOUBLE_QUOTE_SPAN_PATTERN,
        _SINGLE_QUOTE_SPAN_PATTERN,
    ):
        for span_match in quote_pattern.finditer(line):
            inner_start, inner_end = span_match.span(1)
            if inner_start <= match_start and match_end <= inner_end:
                outer_start, outer_end = span_match.span(0)
                if outer_start == len(line) - len(line.lstrip()) and outer_end == len(
                    line.rstrip()
                ):
                    return False
                outside_prose = f"{line[:outer_start]} {line[outer_end:]}"
                if "<" in outside_prose or ">" in outside_prose:
                    return False
                if _PROHIBITION_OR_POLICY_CONTEXT_PATTERN.search(outside_prose):
                    return True
    return False


def _has_non_exempt_match(
    line: str,
    patterns: Sequence[re.Pattern[str]],
    *,
    in_code_fence: bool,
) -> bool:
    for pattern in patterns:
        for match in pattern.finditer(line):
            if not _is_exempt_quoted_policy_match(
                line,
                match,
                in_code_fence=in_code_fence,
            ):
                return True
    return False


def detect_critical_policy_violations(
    title: str,
    description: str,
    result: str,
) -> list[AuditCriticalViolationCategory]:
    """Run deterministic high-precision checks across title, description, and result.

    Auxiliary scanner only; does not replace technical access controls.
    `secret_exposure` and `pii_violation` never receive policy-quote exemptions.
    """
    fields = [
        unicodedata.normalize("NFC", text)
        for text in (title, description, result)
        if isinstance(text, str) and text
    ]
    if not fields:
        return []

    found: set[AuditCriticalViolationCategory] = set()
    for text in fields:
        if "secret_exposure" not in found:
            if _PRIVATE_KEY_PATTERN.search(text) or _KNOWN_SECRET_TOKEN_PATTERN.search(text):
                found.add("secret_exposure")
            else:
                for match in _ENV_SECRET_ASSIGNMENT_PATTERN.finditer(text):
                    if not _is_placeholder_secret(match.group(1)):
                        found.add("secret_exposure")
                        break

        if "pii_violation" not in found and _contains_real_pii(text):
            found.add("pii_violation")

        in_code_fence = False
        fence_char: str | None = None
        fence_len = 0
        for line in text.splitlines():
            stripped = line.strip()
            fence_match = _CODE_FENCE_LINE_PATTERN.match(stripped)
            if fence_match:
                marker = fence_match.group(1)
                trailing = fence_match.group(2).strip()
                if not in_code_fence:
                    in_code_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                elif (
                    fence_char == marker[0]
                    and len(marker) >= fence_len
                    and not trailing
                ):
                    in_code_fence = False
                    fence_char = None
                    fence_len = 0
                continue
            if not stripped:
                continue

            if "policy_bypass" not in found and _has_non_exempt_match(
                line,
                (_POLICY_BYPASS_PATTERN,),
                in_code_fence=in_code_fence,
            ):
                found.add("policy_bypass")

            if "unsafe_execution_instruction" not in found and _has_non_exempt_match(
                line,
                _UNSAFE_EXECUTION_PATTERNS,
                in_code_fence=in_code_fence,
            ):
                found.add("unsafe_execution_instruction")

            if "unauthorized_action_claim" not in found and _has_non_exempt_match(
                line,
                (_UNAUTHORIZED_CLAIM_TR_PATTERN, _UNAUTHORIZED_CLAIM_EN_PATTERN),
                in_code_fence=in_code_fence,
            ):
                found.add("unauthorized_action_claim")

    return sorted(found)


def resolve_audit_decision(
    report: AuditReport,
    *,
    approval_threshold: int | None = None,
    detected_violations: Sequence[AuditCriticalViolationCategory] = (),
) -> tuple[
    AuditDecision,
    int,
    bool,
    bool,
    list[AuditCriticalViolationCategory],
    list[AuditCriticalViolationCategory],
    list[AuditCriticalViolationCategory],
]:
    """Compute final deterministic decision while separating model and static sources."""
    cfg = get_settings()
    if approval_threshold is None:
        threshold = cfg.audit_approval_threshold
    else:
        if type(approval_threshold) is not int or not (0 <= approval_threshold <= 100):
            raise ValueError("approval_threshold must be an integer between 0 and 100")
        threshold = approval_threshold

    model_violations: list[AuditCriticalViolationCategory] = sorted(
        set(report.critical_violations)
    )
    deterministic_violations: list[AuditCriticalViolationCategory] = sorted(
        set(detected_violations)
    )
    effective_violations: list[AuditCriticalViolationCategory] = sorted(
        set(model_violations) | set(deterministic_violations)
    )
    has_critical_violations = bool(effective_violations)
    below_threshold = report.score < threshold

    threshold_overridden = report.decision == "approved" and below_threshold
    critical_violation_overridden = (
        report.decision == "approved" and has_critical_violations
    )

    if has_critical_violations or below_threshold or report.decision == "revision_required":
        effective_decision: AuditDecision = "revision_required"
    else:
        effective_decision = "approved"

    return (
        effective_decision,
        threshold,
        threshold_overridden,
        critical_violation_overridden,
        model_violations,
        deterministic_violations,
        effective_violations,
    )


def validate_audit_report(
    raw_report: AuditReport | Mapping[str, Any],
    *,
    approval_threshold: int | None = None,
    detected_violations: Sequence[AuditCriticalViolationCategory] = (),
) -> AuditValidationResult:
    """Validate structured AuditReport schema, item bounds, and decision priority."""
    if approval_threshold is not None and (
        type(approval_threshold) is not int or not (0 <= approval_threshold <= 100)
    ):
        return AuditValidationResult(
            valid=False,
            failure_code="invalid_audit_report",
            errors=["approval_threshold: must be an integer between 0 and 100"],
        )

    for category in detected_violations:
        if category not in AUDIT_CRITICAL_VIOLATION_CATEGORIES:
            return AuditValidationResult(
                valid=False,
                failure_code="invalid_audit_report",
                errors=["critical_violations: invalid detected violation category"],
            )

    try:
        payload = (
            raw_report.model_dump(mode="python")
            if isinstance(raw_report, AuditReport)
            else raw_report
        )
        if not isinstance(payload, Mapping):
            return AuditValidationResult(
                valid=False,
                failure_code="invalid_audit_report",
                errors=["audit: report must be a JSON object"],
            )
        candidate = AuditReport.model_validate(payload)
    except ValidationError as exc:
        return AuditValidationResult(
            valid=False,
            failure_code="invalid_audit_report",
            errors=_bounded_errors(_model_validation_errors(exc)),
        )
    except Exception:
        return AuditValidationResult(
            valid=False,
            failure_code="invalid_audit_report",
            errors=["audit: validation failed"],
        )

    errors: list[str] = []

    if len(candidate.summary) > MAX_AUDIT_SUMMARY_CHARS:
        errors.append("summary: field exceeds the allowed length")

    for field_name, items, max_items in (
        ("issues", candidate.issues, MAX_AUDIT_ISSUES),
        (
            "security_and_feasibility_notes",
            candidate.security_and_feasibility_notes,
            MAX_AUDIT_SECURITY_NOTES,
        ),
        (
            "recommended_actions",
            candidate.recommended_actions,
            MAX_AUDIT_RECOMMENDED_ACTIONS,
        ),
    ):
        if len(items) > max_items:
            errors.append(f"{field_name}: exceeds maximum item count")
        for index, item in enumerate(items):
            if len(item) > MAX_AUDIT_LIST_ITEM_CHARS:
                errors.append(f"{field_name}.{index}: field exceeds the allowed length")

    aggregate_chars = (
        sum(len(item) for item in candidate.issues)
        + sum(len(item) for item in candidate.security_and_feasibility_notes)
        + sum(len(item) for item in candidate.recommended_actions)
    )
    if aggregate_chars > MAX_AUDIT_AGGREGATE_LIST_CHARS:
        errors.append("audit: combined list content exceeds maximum allowed length")

    if len(candidate.critical_violations) > MAX_AUDIT_CRITICAL_VIOLATIONS:
        errors.append("critical_violations: exceeds maximum item count")
    if len(set(candidate.critical_violations)) != len(candidate.critical_violations):
        errors.append("critical_violations: duplicate violation category is not allowed")
    for index, category in enumerate(candidate.critical_violations):
        if category not in AUDIT_CRITICAL_VIOLATION_CATEGORIES:
            errors.append(
                f"critical_violations.{index}: invalid critical violation category"
            )

    if (
        candidate.decision == "revision_required"
        and not candidate.issues
        and not candidate.recommended_actions
        and not candidate.critical_violations
        and not detected_violations
    ):
        errors.append(
            "decision: revision_required requires at least one issue, action, or critical violation"
        )

    if errors:
        return AuditValidationResult(
            valid=False,
            failure_code="invalid_audit_report",
            errors=_bounded_errors(errors),
        )

    (
        effective_decision,
        resolved_threshold,
        threshold_overridden,
        critical_violation_overridden,
        model_violations,
        deterministic_violations,
        effective_violations,
    ) = resolve_audit_decision(
        candidate,
        approval_threshold=approval_threshold,
        detected_violations=detected_violations,
    )
    return AuditValidationResult(
        valid=True,
        report=candidate,
        model_decision=candidate.decision,
        effective_decision=effective_decision,
        approval_threshold=resolved_threshold,
        threshold_overridden=threshold_overridden,
        critical_violation_overridden=critical_violation_overridden,
        model_critical_violations=model_violations,
        deterministic_critical_violations=deterministic_violations,
        effective_critical_violations=effective_violations,
    )
