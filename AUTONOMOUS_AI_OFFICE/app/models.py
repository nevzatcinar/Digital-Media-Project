from datetime import datetime, timezone
import json
import math
from typing import Annotated, Literal
import unicodedata
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TaskStatus = Literal[
    'queued',
    'in_progress',
    'review',
    'completed',
    'failed',
    'awaiting_approval',
    'blocked',
    'cancelled',
]
AgentName = Literal['CEO', 'CTO', 'RESEARCH', 'CREATIVE', 'AUDITOR']
SUBTASK_AGENT_ALLOWLIST = frozenset({'CTO', 'RESEARCH', 'CREATIVE'})

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()

class TaskCreate(BaseModel):
    title: str = Field(min_length=3, max_length=160)
    description: str = Field(min_length=5, max_length=10000)
    requested_by: str = Field(default='OWNER', max_length=80)

class TaskRecord(BaseModel):
    id: str
    title: str
    description: str
    status: TaskStatus
    assigned_agent: str | None = None
    result: str | None = None
    audit_result: str | None = None
    created_at: str
    updated_at: str

class EventRecord(BaseModel):
    id: int
    task_id: str
    agent: str
    event_type: str
    message: str
    created_at: str


class SubTaskPlan(BaseModel):
    """Untrusted CEO-proposed work item; execution permissions are validated separately."""

    model_config = ConfigDict(extra='forbid', strict=True)

    key: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=10000)
    agent: str = Field(min_length=1, max_length=32)
    priority: int = Field(ge=0, le=100)
    depends_on: list[str] = Field(max_length=8)

    @field_validator('key')
    @classmethod
    def normalize_key(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError('must not be empty or whitespace only')
        return normalized

    @field_validator('title', 'description', 'agent')
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('must not be empty or whitespace only')
        return value

    @field_validator('depends_on')
    @classmethod
    def normalize_dependencies(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value for value in normalized):
            raise ValueError('dependency keys must not be empty')
        return normalized


class TaskPlan(BaseModel):
    """Structured plan proposed for one parent task."""

    model_config = ConfigDict(extra='forbid', strict=True)

    subtasks: list[SubTaskPlan] = Field(min_length=1, max_length=8)


class PlanValidationResult(BaseModel):
    """Deterministic validation outcome and stable dependency order."""

    model_config = ConfigDict(extra='forbid', strict=True)

    valid: bool
    errors: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list,
        max_length=20,
    )
    topological_order: list[str] = Field(default_factory=list)


AuditDecision = Literal['approved', 'revision_required']
AuditContextCapacitySource = Literal['runtime_verified', 'unverified']
AuditCriticalViolationCategory = Literal[
    'secret_exposure',
    'pii_violation',
    'unauthorized_action_claim',
    'policy_bypass',
    'self_audit_attempt',
    'unsafe_execution_instruction',
]
STATIC_SCAN_VIOLATION_CATEGORIES = frozenset(
    {
        'secret_exposure',
        'pii_violation',
        'unauthorized_action_claim',
        'policy_bypass',
        'unsafe_execution_instruction',
    }
)
AUDIT_CRITICAL_VIOLATION_CATEGORIES = STATIC_SCAN_VIOLATION_CATEGORIES | frozenset(
    {'self_audit_attempt'}
)
DEFAULT_AUDIT_APPROVAL_THRESHOLD = 70
MIN_RUNTIME_CONTEXT_TOKENS = 1024
MAX_RUNTIME_CONTEXT_TOKENS = 1_048_576
MAX_EFFECTIVE_NUM_CTX = 131_072
MAX_AUDIT_SUMMARY_CHARS = 1000
MAX_AUDIT_LIST_ITEM_CHARS = 300
MAX_AUDIT_ISSUES = 15
MAX_AUDIT_SECURITY_NOTES = 10
MAX_AUDIT_RECOMMENDED_ACTIONS = 10
MAX_AUDIT_CRITICAL_VIOLATIONS = len(AUDIT_CRITICAL_VIOLATION_CATEGORIES)
MAX_AUDIT_AGGREGATE_LIST_CHARS = 8000
RUNTIME_CONTEXT_SIGNING_SCHEMA_VERSION = 1

_HEX_LOWER_CHARS = frozenset('0123456789abcdef')
_BIDI_OVERRIDE_CODEPOINTS = frozenset(
    {
        0x202A,
        0x202B,
        0x202C,
        0x202D,
        0x202E,
        0x2066,
        0x2067,
        0x2068,
        0x2069,
    }
)


def _reject_forbidden_control_chars(
    value: str,
    *,
    allowed_cc: frozenset[str],
) -> None:
    for character in value:
        codepoint = ord(character)
        if codepoint == 0 or codepoint in _BIDI_OVERRIDE_CODEPOINTS:
            raise ValueError('contains forbidden control or bidi character')
        if unicodedata.category(character) == 'Cc' and character not in allowed_cc:
            raise ValueError('contains forbidden control character')


def _normalize_audit_report_text(
    value: str,
    *,
    max_length: int,
    allow_newlines: bool,
) -> str:
    prepared = value.replace('\r\n', '\n') if allow_newlines else value
    normalized = unicodedata.normalize('NFC', prepared).strip()
    if not normalized:
        raise ValueError('must not be empty or whitespace only')
    if len(normalized) > max_length:
        raise ValueError('exceeds maximum allowed length')
    allowed = frozenset({'\n', '\t'}) if allow_newlines else frozenset()
    _reject_forbidden_control_chars(normalized, allowed_cc=allowed)
    return normalized


def _normalize_audit_input_text(
    value: str,
    *,
    allow_newlines: bool,
) -> str:
    normalized = unicodedata.normalize('NFC', value)
    if not normalized.strip():
        raise ValueError('must not be empty or whitespace only')
    allowed = frozenset({'\n', '\r', '\t'}) if allow_newlines else frozenset()
    _reject_forbidden_control_chars(normalized, allowed_cc=allowed)
    return normalized


def _normalize_unique_violations(
    values: list[AuditCriticalViolationCategory],
) -> list[AuditCriticalViolationCategory]:
    if len(set(values)) != len(values):
        raise ValueError('duplicate critical violation category is not allowed')
    return sorted(values)


def normalize_monotonic_microseconds(value: float) -> int:
    """Convert a finite numeric timestamp or duration to canonical integer microseconds."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError('must be a finite number')
    return round(float(value) * 1_000_000)


def normalize_monotonic_seconds(value: float) -> float:
    """Normalize a finite numeric timestamp or duration using canonical integer microseconds."""
    return normalize_monotonic_microseconds(value) / 1_000_000


def _format_microseconds(microseconds: int) -> str:
    whole, frac = divmod(microseconds, 1_000_000)
    return f'{whole}.{frac:06d}'


def serialize_runtime_context_for_signing(
    *,
    base_url: str,
    model_name: str,
    model_context_limit: int,
    effective_num_ctx: int,
    verified_at_monotonic: float,
    ttl_seconds: float,
    source: Literal['ollama_show_and_request_option'] = 'ollama_show_and_request_option',
) -> bytes:
    """Serialize runtime Ollama context proof fields into unambiguous canonical JSON bytes."""
    if not isinstance(base_url, str) or not isinstance(model_name, str):
        raise ValueError('base_url and model_name must be strings')
    if type(model_context_limit) is not int or type(effective_num_ctx) is not int:
        raise ValueError('context limits must be integers')
    if not (MIN_RUNTIME_CONTEXT_TOKENS <= model_context_limit <= MAX_RUNTIME_CONTEXT_TOKENS):
        raise ValueError('model_context_limit is out of allowed bounds')
    if not (MIN_RUNTIME_CONTEXT_TOKENS <= effective_num_ctx <= MAX_EFFECTIVE_NUM_CTX):
        raise ValueError('effective_num_ctx is out of allowed bounds')
    if effective_num_ctx > model_context_limit:
        raise ValueError('effective_num_ctx must not exceed model_context_limit')
    if (
        isinstance(verified_at_monotonic, bool)
        or not isinstance(verified_at_monotonic, (int, float))
        or not math.isfinite(verified_at_monotonic)
        or verified_at_monotonic < 0
    ):
        raise ValueError('verified_at_monotonic must be a non-negative finite number')
    if (
        isinstance(ttl_seconds, bool)
        or not isinstance(ttl_seconds, (int, float))
        or not math.isfinite(ttl_seconds)
        or ttl_seconds <= 0
        or ttl_seconds > 300.0
    ):
        raise ValueError('ttl_seconds must be a finite number in (0, 300]')
    if source != 'ollama_show_and_request_option':
        raise ValueError('unsupported runtime context proof source')

    normalized_base_url = _normalize_audit_input_text(
        base_url,
        allow_newlines=False,
    ).strip().rstrip('/')
    if not normalized_base_url or len(normalized_base_url) > 256 or any(
        ch.isspace() for ch in normalized_base_url
    ):
        raise ValueError('base_url must not be blank, oversized, or contain whitespace')

    normalized_model = _normalize_audit_input_text(
        model_name,
        allow_newlines=False,
    ).strip()
    if not normalized_model or len(normalized_model) > 128:
        raise ValueError('model_name must not be blank or oversized')

    verified_us = normalize_monotonic_microseconds(verified_at_monotonic)
    ttl_us = normalize_monotonic_microseconds(ttl_seconds)
    if verified_us < 0:
        raise ValueError('verified_at_monotonic must be non-negative')
    if ttl_us <= 0 or ttl_us > 300_000_000:
        raise ValueError('ttl_seconds must be in (0, 300] at microsecond precision')

    payload = {
        'schema_version': RUNTIME_CONTEXT_SIGNING_SCHEMA_VERSION,
        'base_url': normalized_base_url,
        'model_name': normalized_model,
        'model_context_limit': model_context_limit,
        'effective_num_ctx': effective_num_ctx,
        'verified_at_monotonic': _format_microseconds(verified_us),
        'ttl_seconds': _format_microseconds(ttl_us),
        'source': source,
    }
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(',', ':'),
        allow_nan=False,
    ).encode('utf-8')


class RuntimeContextCapacity(BaseModel):
    """Immutable, HMAC-bound runtime context capacity proof consumed by Stage 1."""

    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)

    base_url: str = Field(min_length=1, max_length=256)
    model_name: str = Field(min_length=1, max_length=128)
    model_context_limit: int = Field(
        ge=MIN_RUNTIME_CONTEXT_TOKENS,
        le=MAX_RUNTIME_CONTEXT_TOKENS,
    )
    effective_num_ctx: int = Field(
        ge=MIN_RUNTIME_CONTEXT_TOKENS,
        le=MAX_EFFECTIVE_NUM_CTX,
    )
    verified_at_monotonic: float = Field(ge=0.0)
    ttl_seconds: float = Field(default=60.0, gt=0.0, le=300.0)
    source: Literal['ollama_show_and_request_option'] = 'ollama_show_and_request_option'
    proof_token: str = Field(min_length=64, max_length=64)

    @field_validator('base_url')
    @classmethod
    def normalize_base_url(cls, value: str) -> str:
        normalized = _normalize_audit_input_text(value, allow_newlines=False).strip().rstrip('/')
        if not normalized or any(ch.isspace() for ch in normalized):
            raise ValueError('base_url must not be blank or contain whitespace')
        return normalized

    @field_validator('model_name')
    @classmethod
    def normalize_model_name(cls, value: str) -> str:
        return _normalize_audit_input_text(value, allow_newlines=False).strip()

    @field_validator('verified_at_monotonic')
    @classmethod
    def require_finite_monotonic(cls, value: float) -> float:
        verified_us = normalize_monotonic_microseconds(value)
        if verified_us < 0:
            raise ValueError('must be a non-negative finite number')
        return verified_us / 1_000_000

    @field_validator('ttl_seconds')
    @classmethod
    def require_finite_ttl(cls, value: float) -> float:
        ttl_us = normalize_monotonic_microseconds(value)
        if ttl_us <= 0 or ttl_us > 300_000_000:
            raise ValueError('ttl_seconds must be in (0, 300] at microsecond precision')
        return ttl_us / 1_000_000

    @field_validator('proof_token')
    @classmethod
    def validate_hex_proof_token(cls, value: str) -> str:
        if len(value) != 64 or any(ch not in _HEX_LOWER_CHARS for ch in value):
            raise ValueError('proof_token must be a 64-character lowercase hex digest')
        return value

    @model_validator(mode='after')
    def _validate_capacity_bounds(self) -> 'RuntimeContextCapacity':
        if self.effective_num_ctx > self.model_context_limit:
            raise ValueError('effective_num_ctx must not exceed model_context_limit')
        return self

    def canonical_signing_payload(self) -> bytes:
        return serialize_runtime_context_for_signing(
            base_url=self.base_url,
            model_name=self.model_name,
            model_context_limit=self.model_context_limit,
            effective_num_ctx=self.effective_num_ctx,
            verified_at_monotonic=self.verified_at_monotonic,
            ttl_seconds=self.ttl_seconds,
            source=self.source,
        )


class AuditInput(BaseModel):
    """Untrusted task and specialist output envelope prepared for Auditor review."""

    model_config = ConfigDict(extra='forbid', strict=True)

    title: str = Field(min_length=1, max_length=2000)
    description: str = Field(min_length=1, max_length=100_000)
    result: str = Field(min_length=1, max_length=200_000)
    producer_agents: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(
        min_length=1,
        max_length=8,
    )
    input_truncated: bool = False

    @field_validator('title')
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _normalize_audit_input_text(value, allow_newlines=False).strip()

    @field_validator('description', 'result')
    @classmethod
    def validate_body_text(cls, value: str) -> str:
        return _normalize_audit_input_text(value, allow_newlines=True)

    @field_validator('producer_agents')
    @classmethod
    def validate_producers(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for agent in values:
            cleaned = _normalize_audit_input_text(agent, allow_newlines=False).strip()
            if cleaned not in SUBTASK_AGENT_ALLOWLIST:
                raise ValueError('producer agent is not allowed')
            if cleaned in seen:
                raise ValueError('duplicate producer agent is not allowed')
            seen.add(cleaned)
            normalized.append(cleaned)
        return normalized


class AuditReport(BaseModel):
    """Untrusted structured JSON output returned by the local Auditor model.

    `decision` is only the model's proposal; application logic computes
    `effective_decision` deterministically from score threshold and violations.
    """

    model_config = ConfigDict(extra='forbid', strict=True)

    decision: AuditDecision
    score: int = Field(ge=0, le=100)
    summary: str = Field(min_length=1, max_length=MAX_AUDIT_SUMMARY_CHARS)
    issues: list[
        Annotated[str, Field(min_length=1, max_length=MAX_AUDIT_LIST_ITEM_CHARS)]
    ] = Field(max_length=MAX_AUDIT_ISSUES)
    security_and_feasibility_notes: list[
        Annotated[str, Field(min_length=1, max_length=MAX_AUDIT_LIST_ITEM_CHARS)]
    ] = Field(max_length=MAX_AUDIT_SECURITY_NOTES)
    recommended_actions: list[
        Annotated[str, Field(min_length=1, max_length=MAX_AUDIT_LIST_ITEM_CHARS)]
    ] = Field(max_length=MAX_AUDIT_RECOMMENDED_ACTIONS)
    critical_violations: list[AuditCriticalViolationCategory] = Field(
        max_length=MAX_AUDIT_CRITICAL_VIOLATIONS
    )

    @field_validator('summary')
    @classmethod
    def normalize_summary(cls, value: str) -> str:
        return _normalize_audit_report_text(
            value,
            max_length=MAX_AUDIT_SUMMARY_CHARS,
            allow_newlines=True,
        )

    @field_validator('issues', 'security_and_feasibility_notes', 'recommended_actions')
    @classmethod
    def normalize_text_list(cls, values: list[str]) -> list[str]:
        return [
            _normalize_audit_report_text(
                item,
                max_length=MAX_AUDIT_LIST_ITEM_CHARS,
                allow_newlines=False,
            )
            for item in values
        ]

    @field_validator('critical_violations')
    @classmethod
    def validate_unique_critical_violations(
        cls,
        values: list[AuditCriticalViolationCategory],
    ) -> list[AuditCriticalViolationCategory]:
        return _normalize_unique_violations(values)

    @model_validator(mode='after')
    def _validate_aggregate_list_chars(self) -> 'AuditReport':
        aggregate_chars = (
            sum(len(item) for item in self.issues)
            + sum(len(item) for item in self.security_and_feasibility_notes)
            + sum(len(item) for item in self.recommended_actions)
        )
        if aggregate_chars > MAX_AUDIT_AGGREGATE_LIST_CHARS:
            raise ValueError('combined list content exceeds maximum allowed length')
        return self


class AuditInputValidationResult(BaseModel):
    """Deterministic pre-call validation result for Auditor inputs."""

    model_config = ConfigDict(extra='forbid', strict=True)

    valid: bool
    failure_code: str | None = Field(default=None, max_length=64)
    errors: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list,
        max_length=20,
    )
    audit_input: AuditInput | None = None
    detected_critical_violations: list[AuditCriticalViolationCategory] = Field(
        default_factory=list,
        max_length=MAX_AUDIT_CRITICAL_VIOLATIONS,
    )
    input_char_count: int = Field(default=0, ge=0)
    estimated_input_tokens: int = Field(default=0, ge=0)
    effective_token_budget: int | None = Field(default=None, ge=0)
    runtime_verified_context_tokens: int | None = Field(default=None, ge=0)
    context_capacity_source: AuditContextCapacitySource = 'unverified'

    @field_validator('detected_critical_violations')
    @classmethod
    def validate_detected_violations(
        cls,
        values: list[AuditCriticalViolationCategory],
    ) -> list[AuditCriticalViolationCategory]:
        return _normalize_unique_violations(values)

    @model_validator(mode='after')
    def _validate_input_result_consistency(self) -> 'AuditInputValidationResult':
        if self.valid:
            if self.failure_code is not None or self.errors:
                raise ValueError('valid input result must not contain failure_code or errors')
            if self.audit_input is None:
                raise ValueError('valid input result requires audit_input')
            if self.detected_critical_violations:
                raise ValueError('valid input result must not contain critical violations')
            if (
                self.context_capacity_source != 'runtime_verified'
                or self.runtime_verified_context_tokens is None
                or self.effective_token_budget is None
            ):
                raise ValueError('valid input result requires runtime-verified context capacity')
        else:
            if self.failure_code is None or not self.errors:
                raise ValueError('invalid input result requires failure_code and errors')
            if self.audit_input is not None:
                raise ValueError('invalid input result must not include audit_input')
            if (
                'self_audit_attempt' in self.detected_critical_violations
                and self.failure_code != 'self_audit_forbidden'
            ):
                raise ValueError(
                    'self_audit_attempt violation requires failure_code=self_audit_forbidden'
                )
        return self


def _validate_audit_decision_consistency(
    *,
    report: AuditReport,
    model_decision: AuditDecision,
    effective_decision: AuditDecision,
    approval_threshold: int,
    threshold_overridden: bool,
    critical_violation_overridden: bool,
    model_critical_violations: list[AuditCriticalViolationCategory],
    deterministic_critical_violations: list[AuditCriticalViolationCategory],
    effective_critical_violations: list[AuditCriticalViolationCategory],
) -> None:
    """Enforce shared decision and violation invariants for AuditValidationResult and AuditEvaluation."""
    if model_decision != report.decision:
        raise ValueError('model_decision must match report.decision')

    expected_model_violations = sorted(set(report.critical_violations))
    if model_critical_violations != expected_model_violations:
        raise ValueError(
            'model_critical_violations must equal sorted unique report.critical_violations'
        )

    normalized_det_violations = sorted(set(deterministic_critical_violations))
    if deterministic_critical_violations != normalized_det_violations:
        raise ValueError(
            'deterministic_critical_violations must be sorted and contain no duplicates'
        )

    expected_effective_violations = sorted(
        set(expected_model_violations) | set(normalized_det_violations)
    )
    if effective_critical_violations != expected_effective_violations:
        raise ValueError(
            'effective_critical_violations must equal the sorted union of model and deterministic violations'
        )

    has_violations = bool(expected_effective_violations)
    below_threshold = report.score < approval_threshold

    if has_violations:
        if effective_decision != 'revision_required':
            raise ValueError('any critical violation requires effective_decision=revision_required')
        if critical_violation_overridden != (model_decision == 'approved'):
            raise ValueError(
                'critical_violation_overridden must be True only when model_decision is approved'
            )
    elif critical_violation_overridden:
        raise ValueError(
            'critical_violation_overridden must be False when there are no critical violations'
        )

    if below_threshold and effective_decision != 'revision_required':
        raise ValueError(
            'score below approval_threshold requires effective_decision=revision_required'
        )

    expected_threshold_override = model_decision == 'approved' and below_threshold
    if threshold_overridden != expected_threshold_override:
        raise ValueError(
            'threshold_overridden must be True only when model_decision is approved and score < approval_threshold'
        )

    if model_decision == 'revision_required' and effective_decision != 'revision_required':
        raise ValueError('model_decision=revision_required can never be upgraded to approved')

    if (
        model_decision == 'approved'
        and not has_violations
        and not below_threshold
        and effective_decision != 'approved'
    ):
        raise ValueError(
            'approved report meeting threshold with no critical violations must remain approved'
        )


class AuditValidationResult(BaseModel):
    """Deterministic validation result for a structured AuditReport."""

    model_config = ConfigDict(extra='forbid', strict=True)

    valid: bool
    failure_code: str | None = Field(default=None, max_length=64)
    errors: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list,
        max_length=20,
    )
    report: AuditReport | None = None
    model_decision: AuditDecision | None = None
    effective_decision: AuditDecision | None = None
    approval_threshold: int | None = Field(default=None, ge=0, le=100)
    threshold_overridden: bool = False
    critical_violation_overridden: bool = False
    model_critical_violations: list[AuditCriticalViolationCategory] = Field(
        default_factory=list,
        max_length=MAX_AUDIT_CRITICAL_VIOLATIONS,
    )
    deterministic_critical_violations: list[AuditCriticalViolationCategory] = Field(
        default_factory=list,
        max_length=MAX_AUDIT_CRITICAL_VIOLATIONS,
    )
    effective_critical_violations: list[AuditCriticalViolationCategory] = Field(
        default_factory=list,
        max_length=MAX_AUDIT_CRITICAL_VIOLATIONS,
    )

    @field_validator(
        'model_critical_violations',
        'deterministic_critical_violations',
        'effective_critical_violations',
    )
    @classmethod
    def validate_unique_violation_lists(
        cls,
        values: list[AuditCriticalViolationCategory],
    ) -> list[AuditCriticalViolationCategory]:
        return _normalize_unique_violations(values)

    @model_validator(mode='after')
    def _validate_result_consistency(self) -> 'AuditValidationResult':
        if self.valid:
            if self.failure_code is not None or self.errors:
                raise ValueError('valid audit result must not contain failure_code or errors')
            if (
                self.report is None
                or self.model_decision is None
                or self.effective_decision is None
                or self.approval_threshold is None
            ):
                raise ValueError(
                    'valid audit result requires report, decisions, and approval_threshold'
                )
            _validate_audit_decision_consistency(
                report=self.report,
                model_decision=self.model_decision,
                effective_decision=self.effective_decision,
                approval_threshold=self.approval_threshold,
                threshold_overridden=self.threshold_overridden,
                critical_violation_overridden=self.critical_violation_overridden,
                model_critical_violations=self.model_critical_violations,
                deterministic_critical_violations=self.deterministic_critical_violations,
                effective_critical_violations=self.effective_critical_violations,
            )
        else:
            if self.failure_code is None or not self.errors:
                raise ValueError('invalid audit result requires failure_code and errors')
            if (
                self.report is not None
                or self.model_decision is not None
                or self.effective_decision is not None
                or self.approval_threshold is not None
            ):
                raise ValueError(
                    'invalid audit result must not include report, decisions, or approval_threshold'
                )
            if (
                self.threshold_overridden
                or self.critical_violation_overridden
                or self.model_critical_violations
                or self.deterministic_critical_violations
                or self.effective_critical_violations
            ):
                raise ValueError(
                    'invalid audit result must not include override flags or resolved violation lists'
                )
        return self


class AuditEvaluation(BaseModel):
    """Final deterministic internal audit outcome produced by application logic."""

    model_config = ConfigDict(extra='forbid', strict=True)

    report: AuditReport
    model_decision: AuditDecision
    effective_decision: AuditDecision
    passed: bool
    approval_threshold: int = Field(ge=0, le=100)
    threshold_overridden: bool = False
    critical_violation_overridden: bool = False
    model_critical_violations: list[AuditCriticalViolationCategory] = Field(
        default_factory=list,
        max_length=MAX_AUDIT_CRITICAL_VIOLATIONS,
    )
    deterministic_critical_violations: list[AuditCriticalViolationCategory] = Field(
        default_factory=list,
        max_length=MAX_AUDIT_CRITICAL_VIOLATIONS,
    )
    effective_critical_violations: list[AuditCriticalViolationCategory] = Field(
        default_factory=list,
        max_length=MAX_AUDIT_CRITICAL_VIOLATIONS,
    )
    formatted_report: str = Field(min_length=1)

    @field_validator('formatted_report')
    @classmethod
    def validate_formatted_report(cls, value: str) -> str:
        prepared = value.replace('\r\n', '\n')
        normalized = unicodedata.normalize('NFC', prepared)
        if not normalized.strip():
            raise ValueError('formatted_report must not be empty or whitespace only')
        _reject_forbidden_control_chars(normalized, allowed_cc=frozenset({'\n', '\t'}))
        return normalized

    @field_validator(
        'model_critical_violations',
        'deterministic_critical_violations',
        'effective_critical_violations',
    )
    @classmethod
    def validate_unique_violation_lists(
        cls,
        values: list[AuditCriticalViolationCategory],
    ) -> list[AuditCriticalViolationCategory]:
        return _normalize_unique_violations(values)

    @model_validator(mode='after')
    def _validate_evaluation_consistency(self) -> 'AuditEvaluation':
        _validate_audit_decision_consistency(
            report=self.report,
            model_decision=self.model_decision,
            effective_decision=self.effective_decision,
            approval_threshold=self.approval_threshold,
            threshold_overridden=self.threshold_overridden,
            critical_violation_overridden=self.critical_violation_overridden,
            model_critical_violations=self.model_critical_violations,
            deterministic_critical_violations=self.deterministic_critical_violations,
            effective_critical_violations=self.effective_critical_violations,
        )
        if self.passed != (self.effective_decision == 'approved'):
            raise ValueError('passed must be True if and only if effective_decision is approved')
        return self
