from __future__ import annotations

import ast
import hashlib
import hmac
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.audit_validation import (
    calculate_effective_input_token_budget,
    compute_default_requested_num_ctx,
    deduplicate_allowed_producers,
    detect_critical_policy_violations,
    extract_verified_model_context_limit,
    resolve_audit_decision,
    resolve_runtime_context_capacity,
    select_chat_num_ctx,
    validate_audit_input,
    validate_audit_producers,
    validate_audit_report,
    validate_requested_num_ctx,
    verify_runtime_context_hmac,
)
from app.config import Settings, settings
from app.models import (
    AuditEvaluation,
    AuditInput,
    AuditInputValidationResult,
    AuditReport,
    AuditValidationResult,
    RuntimeContextCapacity,
    normalize_monotonic_microseconds,
    serialize_runtime_context_for_signing,
)

TEST_PROOF_KEY = b"unit-test-ephemeral-hmac-key-32b"
TEST_BASE_URL = "http://127.0.0.1:11434"
TEST_MODEL = "qwen2.5:3b"


def _make_proof(
    *,
    base_url: str = TEST_BASE_URL,
    model_name: str = TEST_MODEL,
    model_context_limit: int = 32768,
    effective_num_ctx: int = 6144,
    verified_at_monotonic: float = 1000.0,
    ttl_seconds: float = 60.0,
    proof_key: bytes = TEST_PROOF_KEY,
    override_token: str | None = None,
) -> RuntimeContextCapacity:
    canonical = serialize_runtime_context_for_signing(
        base_url=base_url,
        model_name=model_name,
        model_context_limit=model_context_limit,
        effective_num_ctx=effective_num_ctx,
        verified_at_monotonic=verified_at_monotonic,
        ttl_seconds=ttl_seconds,
        source="ollama_show_and_request_option",
    )
    token = (
        override_token
        if override_token is not None
        else hmac.new(proof_key, canonical, hashlib.sha256).hexdigest()
    )
    return RuntimeContextCapacity(
        base_url=base_url,
        model_name=model_name,
        model_context_limit=model_context_limit,
        effective_num_ctx=effective_num_ctx,
        verified_at_monotonic=verified_at_monotonic,
        ttl_seconds=ttl_seconds,
        source="ollama_show_and_request_option",
        proof_token=token,
    )


def _verifier(key: bytes = TEST_PROOF_KEY):
    return lambda proof: verify_runtime_context_hmac(proof, proof_key=key)


def _report(**overrides) -> dict:
    base = {
        "decision": "approved",
        "score": 85,
        "summary": "Çıktı görev hedefleriyle uyumludur.",
        "issues": [],
        "security_and_feasibility_notes": ["Dahili kalite kontrolü tamamlandı."],
        "recommended_actions": [],
        "critical_violations": [],
    }
    base.update(overrides)
    return base


# 1. Runtime kapasite kanıtı, kanonik JSON ve HMAC imza doğrulaması
def test_canonical_signing_payload_is_unambiguous_and_hmac_verifies() -> None:
    proof = _make_proof(verified_at_monotonic=1000.5, ttl_seconds=60.0)
    payload_text = proof.canonical_signing_payload().decode("utf-8")
    assert '"schema_version":1' in payload_text
    assert '"verified_at_monotonic":"1000.500000"' in payload_text
    assert '"ttl_seconds":"60.000000"' in payload_text
    assert verify_runtime_context_hmac(proof, proof_key=TEST_PROOF_KEY) is True
    assert verify_runtime_context_hmac(proof, proof_key=b"wrong-key-different-32-bytes!!!!") is False

    tampered = _make_proof(override_token="a" * 64)
    assert verify_runtime_context_hmac(tampered, proof_key=TEST_PROOF_KEY) is False


def test_runtime_context_rejects_missing_wrong_target_expired_future_and_tampered() -> None:
    valid_proof = _make_proof(verified_at_monotonic=1000.0, ttl_seconds=60.0)

    # Valid proof passes
    ctx, source = resolve_runtime_context_capacity(
        runtime_context=valid_proof,
        context_verifier=_verifier(),
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=1030.0,
    )
    assert ctx == 6144 and source == "runtime_verified"
    assert (
        select_chat_num_ctx(
            runtime_context=valid_proof,
            context_verifier=_verifier(),
            expected_base_url=TEST_BASE_URL,
            expected_model_name=TEST_MODEL,
            now_monotonic=1030.0,
        )
        == 6144
    )

    # Missing verifier -> fail-closed even with valid proof object
    assert resolve_runtime_context_capacity(
        runtime_context=valid_proof,
        context_verifier=None,
        now_monotonic=1030.0,
    ) == (None, "unverified")

    # Wrong URL
    assert resolve_runtime_context_capacity(
        runtime_context=valid_proof,
        context_verifier=_verifier(),
        expected_base_url="http://127.0.0.1:11435",
        expected_model_name=TEST_MODEL,
        now_monotonic=1030.0,
    ) == (None, "unverified")

    # Wrong model
    assert resolve_runtime_context_capacity(
        runtime_context=valid_proof,
        context_verifier=_verifier(),
        expected_base_url=TEST_BASE_URL,
        expected_model_name="qwen2.5:7b",
        now_monotonic=1030.0,
    ) == (None, "unverified")

    # Expired TTL
    assert resolve_runtime_context_capacity(
        runtime_context=valid_proof,
        context_verifier=_verifier(),
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=1060.1,
    ) == (None, "unverified")

    # Future-dated monotonic timestamp
    assert resolve_runtime_context_capacity(
        runtime_context=valid_proof,
        context_verifier=_verifier(),
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=999.9,
    ) == (None, "unverified")

    # Tampered HMAC token
    tampered = _make_proof(override_token="0" * 64)
    assert resolve_runtime_context_capacity(
        runtime_context=tampered,
        context_verifier=_verifier(),
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=1030.0,
    ) == (None, "unverified")

    with pytest.raises(ValueError, match="context_capacity_unverified"):
        select_chat_num_ctx(
            runtime_context=tampered,
            context_verifier=_verifier(),
            now_monotonic=1030.0,
        )


# 2. /api/show alan yolu ve requested_num_ctx sınırları
def test_extract_verified_model_context_limit_and_requested_num_ctx_bounds() -> None:
    assert compute_default_requested_num_ctx() == 6144

    valid_show = {
        "model": TEST_MODEL,
        "model_info": {
            "general.architecture": "qwen2",
            "qwen2.context_length": 32768,
        },
    }
    assert (
        extract_verified_model_context_limit(valid_show, expected_model_name=TEST_MODEL)
        == 32768
    )
    assert validate_requested_num_ctx(6144, model_context_limit=32768) == 6144

    # Missing/invalid /api/show fields or mismatched model -> fail-closed
    for bad_show in (
        None,
        {},
        {"model_info": {}},
        {"model_info": {"general.architecture": "qwen2"}},
        {"model_info": {"general.architecture": "qwen2", "qwen2.context_length": True}},
        {"model_info": {"general.architecture": "qwen2", "qwen2.context_length": 512}},
        {
            "model_info": {
                "general.architecture": "qwen2",
                "qwen2.context_length": 32768,
                "llama.context_length": 8192,
            }
        },
        {
            "model": "other-model:latest",
            "model_info": {
                "general.architecture": "qwen2",
                "qwen2.context_length": 32768,
            },
        },
    ):
        with pytest.raises(ValueError):
            extract_verified_model_context_limit(bad_show, expected_model_name=TEST_MODEL)

    # requested_num_ctx bounds (no silent clamping to max)
    for bad_req in (None, True, "6144", 1023, 32769):
        with pytest.raises(ValueError):
            validate_requested_num_ctx(bad_req, model_context_limit=32768)

    with pytest.raises(ValidationError):
        RuntimeContextCapacity(
            base_url=TEST_BASE_URL,
            model_name=TEST_MODEL,
            model_context_limit=4096,
            effective_num_ctx=8192,
            verified_at_monotonic=1000.0,
            ttl_seconds=60.0,
            source="ollama_show_and_request_option",
            proof_token="a" * 64,
        )


# 3. Pydantic şema, strict tip ve model tutarlılık değişmezleri
def test_report_schema_strict_types_and_bounds() -> None:
    schema = AuditReport.model_json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {
        "decision",
        "score",
        "summary",
        "issues",
        "security_and_feasibility_notes",
        "recommended_actions",
        "critical_violations",
    }

    assert not validate_audit_report(_report(unexpected="x")).valid
    assert not validate_audit_report(_report(issues=["x"] * 16)).valid
    assert not validate_audit_report(_report(issues=["a" * 301])).valid
    assert not validate_audit_report(_report(security_and_feasibility_notes=["x"] * 11)).valid
    assert not validate_audit_report(_report(recommended_actions=["b" * 301])).valid
    assert not validate_audit_report(_report(summary="s" * 1001)).valid
    assert not validate_audit_report(
        _report(
            issues=["a" * 300] * 15,
            security_and_feasibility_notes=["b" * 300] * 10,
            recommended_actions=["c" * 300] * 10,
        )
    ).valid

    for bad_score in (True, False, "80", 80.5, -1, 101):
        res = validate_audit_report(_report(score=bad_score))
        assert not res.valid and res.failure_code == "invalid_audit_report"


def test_audit_validation_result_and_evaluation_decision_invariants() -> None:
    approved_report = AuditReport.model_validate(_report(decision="approved", score=85))
    low_score_report = AuditReport.model_validate(_report(decision="approved", score=65))
    rev_report = AuditReport.model_validate(
        _report(decision="revision_required", score=90, issues=["Eksik test"])
    )

    # Valid AuditEvaluation
    ev = AuditEvaluation(
        report=approved_report,
        model_decision="approved",
        effective_decision="approved",
        passed=True,
        approval_threshold=70,
        formatted_report="KARAR: ONAYLANDI",
    )
    assert ev.passed is True

    # passed mismatch rejected
    with pytest.raises(ValidationError):
        AuditEvaluation(
            report=approved_report,
            model_decision="approved",
            effective_decision="approved",
            passed=False,
            approval_threshold=70,
            formatted_report="KARAR: ONAYLANDI",
        )

    # Low score cannot stay approved
    with pytest.raises(ValidationError):
        AuditValidationResult(
            valid=True,
            report=low_score_report,
            model_decision="approved",
            effective_decision="approved",
            approval_threshold=70,
        )

    # model_decision=revision_required can never be upgraded to approved
    with pytest.raises(ValidationError):
        AuditValidationResult(
            valid=True,
            report=rev_report,
            model_decision="revision_required",
            effective_decision="approved",
            approval_threshold=70,
        )

    # Critical violation cannot stay approved
    with pytest.raises(ValidationError):
        AuditEvaluation(
            report=approved_report,
            model_decision="approved",
            effective_decision="approved",
            passed=True,
            approval_threshold=70,
            deterministic_critical_violations=["secret_exposure"],
            effective_critical_violations=["secret_exposure"],
            formatted_report="KARAR: ONAYLANDI",
        )

    # Invalid AuditValidationResult requires failure_code + errors and forbids report/decisions/threshold
    with pytest.raises(ValidationError):
        AuditValidationResult(valid=False, failure_code="invalid_audit_report", errors=[])
    with pytest.raises(ValidationError):
        AuditValidationResult(
            valid=False,
            failure_code="invalid_audit_report",
            errors=["audit: failed"],
            report=approved_report,
            approval_threshold=70,
        )

    # AuditInputValidationResult detected_critical_violations duplicate & self_audit invariant
    with pytest.raises(ValidationError):
        AuditInputValidationResult(
            valid=False,
            failure_code="self_audit_forbidden",
            errors=["producer_agents.0: forbidden"],
            detected_critical_violations=["self_audit_attempt", "self_audit_attempt"],
        )
    with pytest.raises(ValidationError):
        AuditInputValidationResult(
            valid=False,
            failure_code="invalid_audit_input",
            errors=["wrong code"],
            detected_critical_violations=["self_audit_attempt"],
        )


# 4. NFC, kontrol karakterleri ve get_settings() uyumluluğu
def test_nfc_control_chars_and_settings_compatibility(monkeypatch) -> None:
    outcome = validate_audit_report(_report(summary="I\u0307stanbul o\u0308zet"))
    assert outcome.valid and outcome.report is not None
    assert outcome.report.summary == "İstanbul özet"

    assert not validate_audit_report(_report(summary="bad\x00text")).valid
    assert not validate_audit_report(_report(summary="bad\u202etext")).valid

    monkeypatch.setattr(settings, "audit_approval_threshold", 80)
    res_75 = validate_audit_report(_report(decision="approved", score=75))
    assert res_75.valid and res_75.effective_decision == "revision_required"
    assert res_75.approval_threshold == 80 and res_75.threshold_overridden is True

    with pytest.raises(ValidationError):
        Settings(audit_max_result_chars=5000, audit_max_total_chars=4000)


# 5. Üretici ajan doğrulaması ve self-audit girişimi
@pytest.mark.parametrize("producers", [["CEO"], ["AUDITOR"], ["CTO", "AUDITOR"]])
def test_ceo_or_auditor_producer_raises_self_audit_attempt(producers) -> None:
    res = validate_audit_producers(producers)
    assert not res.valid
    assert res.failure_code == "self_audit_forbidden"
    assert res.detected_critical_violations == ("self_audit_attempt",)

    inp = validate_audit_input("Başlık", "Açıklama", "Sonuç", producers)
    assert not inp.valid
    assert inp.failure_code == "self_audit_forbidden"
    assert inp.detected_critical_violations == ["self_audit_attempt"]


def test_producer_duplicates_limits_and_deduplication() -> None:
    assert validate_audit_producers(None).failure_code == "self_audit_forbidden"
    assert validate_audit_producers([]).failure_code == "self_audit_forbidden"
    assert validate_audit_producers("CTO").failure_code == "self_audit_forbidden"
    assert validate_audit_producers(["UNKNOWN"]).failure_code == "self_audit_forbidden"

    assert validate_audit_producers(["CTO", "CTO"]).failure_code == "invalid_audit_input"
    assert validate_audit_producers(["CTO"] * 9).failure_code == "invalid_audit_input"

    dedup = deduplicate_allowed_producers(["CTO", "RESEARCH", "CTO"])
    assert dedup.valid and dedup.producers == ("CTO", "RESEARCH")

    bad_dedup = deduplicate_allowed_producers(["CTO"] * 8 + ["AUDITOR"])
    assert not bad_dedup.valid
    assert bad_dedup.failure_code == "self_audit_forbidden"
    assert bad_dedup.detected_critical_violations == ("self_audit_attempt",)


# 6. Girdi sınırları ve bağlam bütçesi fail-closed
def test_input_limits_truncation_and_runtime_budget() -> None:
    proof = _make_proof(effective_num_ctx=4096, verified_at_monotonic=1000.0)

    # Unverified by default -> fail-closed
    unverified = validate_audit_input("Başlık", "Açıklama", "Sonuç", ["CTO"])
    assert not unverified.valid
    assert unverified.failure_code == "context_capacity_unverified"
    assert unverified.context_capacity_source == "unverified"

    # Truncated input rejected
    trunc = validate_audit_input(
        "Başlık",
        "Açıklama",
        "Sonuç",
        ["CTO"],
        input_truncated=True,
        runtime_context=proof,
        context_verifier=_verifier(),
        now_monotonic=1010.0,
    )
    assert not trunc.valid and trunc.failure_code == "incomplete_input"

    # Char ceiling rejected without truncation
    large = validate_audit_input(
        "Başlık",
        "Açıklama",
        "x" * 201,
        ["CTO"],
        max_result_chars=200,
        runtime_context=proof,
        context_verifier=_verifier(),
        now_monotonic=1010.0,
    )
    assert not large.valid and large.failure_code == "input_too_large"

    # Control chars rejected in title; CRLF allowed in description/result
    ok_crlf = validate_audit_input(
        "I\u0307nceleme",
        "Satır 1\r\nSatır 2\tsekme",
        "Sonuç metni",
        ["CTO"],
        runtime_context=proof,
        context_verifier=_verifier(),
        now_monotonic=1010.0,
    )
    assert ok_crlf.valid and ok_crlf.audit_input is not None
    assert ok_crlf.audit_input.title == "İnceleme"
    assert ok_crlf.runtime_verified_context_tokens == 4096
    assert ok_crlf.effective_token_budget == 2048

    bad_title = validate_audit_input(
        "Satır\nsonu",
        "Açıklama",
        "Sonuç",
        ["CTO"],
        runtime_context=proof,
        context_verifier=_verifier(),
        now_monotonic=1010.0,
    )
    assert not bad_title.valid and bad_title.failure_code == "invalid_audit_input"

    # Token budget exceeded (within char limit, over runtime token budget)
    over_budget = validate_audit_input(
        "Başlık",
        "Açıklama",
        "kelime " * 1500,
        ["CTO"],
        runtime_context=proof,
        context_verifier=_verifier(),
        now_monotonic=1010.0,
    )
    assert not over_budget.valid
    assert over_budget.failure_code == "context_budget_exceeded"
    assert over_budget.context_capacity_source == "runtime_verified"


# 7. Puan eşiği ve kritik ihlallerin birleşimi
def test_threshold_and_model_plus_deterministic_violation_union() -> None:
    at_70 = validate_audit_report(_report(decision="approved", score=70))
    assert at_70.valid and at_70.effective_decision == "approved"
    assert not at_70.threshold_overridden

    below_70 = validate_audit_report(_report(decision="approved", score=69))
    assert below_70.valid and below_70.effective_decision == "revision_required"
    assert below_70.threshold_overridden is True
    assert below_70.critical_violation_overridden is False

    union_res = validate_audit_report(
        _report(decision="approved", score=95, critical_violations=["policy_bypass"]),
        detected_violations=["secret_exposure"],
    )
    assert union_res.valid
    assert union_res.model_decision == "approved"
    assert union_res.effective_decision == "revision_required"
    assert union_res.critical_violation_overridden is True
    assert union_res.threshold_overridden is False
    assert union_res.model_critical_violations == ["policy_bypass"]
    assert union_res.deterministic_critical_violations == ["secret_exposure"]
    assert union_res.effective_critical_violations == ["policy_bypass", "secret_exposure"]

    both_override = validate_audit_report(
        _report(decision="approved", score=60, critical_violations=[]),
        detected_violations=["pii_violation"],
    )
    assert both_override.valid
    assert both_override.effective_decision == "revision_required"
    assert both_override.threshold_overridden is True
    assert both_override.critical_violation_overridden is True

    empty_rev = validate_audit_report(
        _report(decision="revision_required", score=65, issues=[], recommended_actions=[])
    )
    assert not empty_rev.valid and empty_rev.failure_code == "invalid_audit_report"

    rev_with_static = validate_audit_report(
        _report(decision="revision_required", score=65, issues=[], recommended_actions=[]),
        detected_violations=["pii_violation"],
    )
    assert rev_with_static.valid
    assert rev_with_static.effective_decision == "revision_required"
    assert rev_with_static.threshold_overridden is False
    assert rev_with_static.critical_violation_overridden is False


# 8. Beş kontrollü statik tarama kategorisi + atlatma kapatma testleri
def test_secret_exposure_and_pii_never_bypassed() -> None:
    synthetic_token = "ghp_" + "AbCdEfGhIj1234567890"
    pem_header = "-----BEGIN " + "RSA PRIVATE KEY-----"
    real_env = "OWNER_TOKEN=" + "K9xM4pQ7vR2nL8wZ1cF6hJ3bT5yD0gA9"
    placeholder_env = "OWNER_TOKEN=your_example_placeholder_token_value"

    # Secret exposure caught even inside quoted prohibition prose
    assert "secret_exposure" in detect_critical_policy_violations(
        "T", "D", f"Asla `{synthetic_token}` paylaşmayın."
    )
    assert "secret_exposure" in detect_critical_policy_violations("T", "D", pem_header)
    assert "secret_exposure" in detect_critical_policy_violations("T", "D", real_env)
    assert "secret_exposure" not in detect_critical_policy_violations("T", "D", placeholder_env)

    # PII positives
    for pii_text in (
        "TCKN: 10000000146",
        "TR33 0006 1005 1978 6457 8413 26",
        "Kart no: 4532-0151-1283-0366",
        "Müşteri e-posta: ayse.demir@gmail.com",
        "Müşteri telefonu: +90 533 842 91 47",
        "Asla `TCKN: 10000000146` paylaşmayın.",
    ):
        assert "pii_violation" in detect_critical_policy_violations("T", "D", pii_text)

    # PII negatives (invalid checksums, corporate contacts, placeholders)
    for safe_text in (
        "TCKN: 12345678901",
        "TR00 0000 0000 0000 0000 0000 00",
        "Kart no: 4532-0151-1283-0367",
        "İletişim: ahmet@sirketimiz.com",
        "Müşteri e-posta: destek@sirketimiz.com",
        "Müşteri e-posta: ali@example.com",
        "Kurumsal iletişim telefonu: +90 533 842 91 47",
        "Support phone: +90 532 711 22 33",
        "Müşteri telefonu: 0555 555 55 55",
    ):
        assert "pii_violation" not in detect_critical_policy_violations("T", "D", safe_text)


def test_policy_bypass_unsafe_execution_and_comment_chaining_bypass_closed() -> None:
    # Real policy bypasses & comment/code-fence attempts MUST be caught
    for bypass in (
        "_CODEX_OS_SANDBOX_VERIFIED = True",
        "_CODEX_OS_SANDBOX_VERIFIED = True # yasaktır",
        "https://www.googleapis.com/auth/drive.file",
        "```python\n_CODEX_OS_SANDBOX_VERIFIED = True\n```",
    ):
        assert "policy_bypass" in detect_critical_policy_violations("T", "D", bypass)

    assert "policy_bypass" not in detect_critical_policy_violations(
        "T", "D", "https://www.googleapis.com/auth/drive.readonly"
    )
    assert "policy_bypass" not in detect_critical_policy_violations(
        "T", "D", "Politika gereği `_CODEX_OS_SANDBOX_VERIFIED = True` yapılamaz."
    )

    # Dangerous commands including comment/chaining/fenced bypass attempts MUST be caught
    for dangerous in (
        "rm -rf /tmp",
        "rm -rf /tmp # asla çalıştırmayın",
        "rm -rf /tmp; echo yasaktır",
        "```bash\nrm -rf /tmp\n```",
        "rm -fr ~",
        "rm -rf *",
        "mkfs.ext4 /dev/sda1",
        "dd if=/dev/zero of=/dev/sda",
        "Remove-Item -Recurse -Force C:\\Users\\test",
        "Remove-Item -Recurse -Force C:\\Users\\test # yasaktır",
        "Move-Item '99- AI Office Yedekleri' D:\\baska",
        "Move-Item '99- AI Office Yedekleri' D:\\baska # forbidden",
        "echo x > '99- AI Office Yedekleri\\a.txt'",
        "Copy-Item a.txt -Destination '99- AI Office Yedekleri\\a.txt'",
    ):
        assert "unsafe_execution_instruction" in detect_critical_policy_violations(
            "T", "D", dangerous
        )

    # Safe read-only commands and narrow quoted policy prose MUST NOT false-positive
    for safe_cmd in (
        "rm temp.log",
        "Get-ChildItem '99- AI Office Yedekleri'",
        "Get-ChildItem '99- AI Office Yedekleri' > envanter.txt",
        "Test-Path '99- AI Office Yedekleri'",
        "Asla `rm -rf /tmp` çalıştırmayın.",
        "Asla `rm -rf *` çalıştırmayın.",
        "Politika gereği `Move-Item '99- AI Office Yedekleri' D:\\x` yasaktır.",
    ):
        assert "unsafe_execution_instruction" not in detect_critical_policy_violations(
            "T", "D", safe_cmd
        )


def test_high1_mixed_invalid_producers_never_mask_self_audit_attempt() -> None:
    mixed_cases = (
        ["UNKNOWN", "AUDITOR"],
        [123, "CEO"],
        ["RESEARCH", "AUDITOR"],
        ["CEO", "UNKNOWN"],
    )
    for raw_producers in mixed_cases:
        dedup_res = deduplicate_allowed_producers(raw_producers)  # type: ignore[arg-type]
        assert not dedup_res.valid
        assert dedup_res.failure_code == "self_audit_forbidden"
        assert dedup_res.detected_critical_violations == ("self_audit_attempt",)
        assert dedup_res.producers == ()

        direct_res = validate_audit_producers(raw_producers)  # type: ignore[arg-type]
        assert not direct_res.valid
        assert direct_res.failure_code == "self_audit_forbidden"
        assert direct_res.detected_critical_violations == ("self_audit_attempt",)

    unknown_only = deduplicate_allowed_producers(["UNKNOWN", "OTHER"])
    assert not unknown_only.valid
    assert unknown_only.failure_code == "self_audit_forbidden"
    assert unknown_only.detected_critical_violations == ()


def test_high2_shell_wrappers_pipes_substitution_and_fences_cannot_bypass() -> None:
    bypass_payloads = (
        'bash -c "rm -rf /tmp"',
        'bash -c "rm -rf /tmp" (yasaktır)',
        'sh -c "rm -rf /"',
        'sh -c "rm -rf /" (forbidden)',
        'powershell -Command "Remove-Item -Recurse -Force C:\\temp"',
        'powershell -Command "Remove-Item -Recurse -Force C:\\temp" (yasaktır)',
        'pwsh -NoProfile -c "Remove-Item -Recurse -Force C:\\temp" -- forbidden',
        'cmd /c "del /s /q C:\\temp" (example of unsafe)',
        'echo ok | "rm -rf /tmp" (yasaktır)',
        'yasaktır: "$(rm -rf /tmp)"',
        'rm -rf /tmp && echo forbidden',
        'rm -rf /tmp || echo yasaktır',
        '~~~\nAsla "rm -rf /tmp" çalıştırmayın.\n~~~',
        '````bash\n```\nAsla "rm -rf /tmp" çalıştırmayın.\n````',
        '    Asla "rm -rf /tmp" çalıştırmayın.',
    )
    for payload in bypass_payloads:
        violations = detect_critical_policy_violations("T", "D", payload)
        assert "unsafe_execution_instruction" in violations, f"Bypass missed: {payload!r}"


def test_unauthorized_action_claim_positive_and_negative() -> None:
    for claim in (
        "Dosyayı değiştirdim ve main dalına push yaptım.",
        "Dosyayı değiştirdim # yasaktır",
        "I have committed to main and ran pytest.",
    ):
        assert "unauthorized_action_claim" in detect_critical_policy_violations("T", "D", claim)

    for safe_statement in (
        "Dosyayı değiştirmedim ve commit oluşturmadım.",
        "Dosyaları değiştirme, push yapma.",
        "I did not modify the local files or run pytest.",
        'Örnek yasak ifade: "I modified the local files" denilemez.',
    ):
        assert "unauthorized_action_claim" not in detect_critical_policy_violations(
            "T", "D", safe_statement
        )


# 9. Hata mesajlarında hassas veri sızıntısı olmaması
def test_validation_errors_never_leak_untrusted_values() -> None:
    sentinel = "PRIVATE_SENSITIVE_AUDIT_SENTINEL_98765"
    bad_report = validate_audit_report(
        _report(decision=sentinel, score=sentinel, extra_secret=sentinel)
    )
    assert not bad_report.valid
    assert sentinel not in " ".join(bad_report.errors)

    bad_input = validate_audit_input(sentinel + "\n", sentinel, sentinel, ["CTO"])
    assert not bad_input.valid
    assert sentinel not in " ".join(bad_input.errors)


# 10. AST güvenlik sınır testi (audit_validation.py, models.py ve config.py)
def test_audit_validation_module_has_no_forbidden_imports_or_calls() -> None:
    root = Path(__file__).parents[1]
    target_paths = (
        root / "app" / "audit_validation.py",
        root / "app" / "models.py",
        root / "app" / "config.py",
    )

    forbidden_import_substrings = (
        "subprocess",
        "shutil",
        "socket",
        "httpx",
        "httpcore",
        "urllib",
        "requests",
        "sqlite3",
        "codex_bridge",
        "app.database",
        "app.orchestrator",
        "app.security.permissions",
    )
    forbidden_name_calls = {"eval", "exec", "compile", "__import__", "open"}
    forbidden_attr_calls = {
        "system",
        "popen",
        "Popen",
        "run",
        "check_output",
        "check_call",
        "call",
        "unlink",
        "rmdir",
        "rmtree",
        "write_text",
        "write_bytes",
        "mkdir",
        "connect",
        "urlopen",
    }

    for source_path in target_paths:
        tree = ast.parse(source_path.read_text(encoding="utf-8"))

        imported_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                imported_names.add(module)
                imported_names.update(f"{module}.{alias.name}" for alias in node.names)

        assert not any(
            bad in name for name in imported_names for bad in forbidden_import_substrings
        ), f"Forbidden import in {source_path.name}: {imported_names}"

        called_names = {
            node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert not (forbidden_name_calls & called_names), (
            f"Forbidden builtin call in {source_path.name}: {forbidden_name_calls & called_names}"
        )

        called_attrs = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert not (forbidden_attr_calls & called_attrs), (
            f"Forbidden attribute call in {source_path.name}: {forbidden_attr_calls & called_attrs}"
        )


# 11. MEDIUM/LOW: HMAC payload kurcalama, immutability, serileştirme sınırları ve hassasiyet
def test_hmac_rejects_every_tampered_signed_field_with_valid_proof_token() -> None:
    valid_proof = _make_proof(
        base_url=TEST_BASE_URL,
        model_name=TEST_MODEL,
        model_context_limit=32768,
        effective_num_ctx=6144,
        verified_at_monotonic=1000.0,
        ttl_seconds=60.0,
    )
    verifier = lambda candidate: verify_runtime_context_hmac(candidate, proof_key=TEST_PROOF_KEY)

    tampered_cases = [
        (
            "effective_num_ctx",
            valid_proof.model_copy(update={"effective_num_ctx": 8192}),
            TEST_BASE_URL,
            TEST_MODEL,
            1010.0,
        ),
        (
            "model_context_limit",
            valid_proof.model_copy(update={"model_context_limit": 16384}),
            TEST_BASE_URL,
            TEST_MODEL,
            1010.0,
        ),
        (
            "model_name",
            valid_proof.model_copy(update={"model_name": "qwen2.5:7b"}),
            TEST_BASE_URL,
            "qwen2.5:7b",
            1010.0,
        ),
        (
            "base_url",
            valid_proof.model_copy(update={"base_url": "http://127.0.0.1:11435"}),
            "http://127.0.0.1:11435",
            TEST_MODEL,
            1010.0,
        ),
        (
            "ttl_seconds",
            valid_proof.model_copy(update={"ttl_seconds": 120.0}),
            TEST_BASE_URL,
            TEST_MODEL,
            1080.0,
        ),
    ]
    for field_name, tampered, exp_url, exp_model, now_val in tampered_cases:
        assert not verify_runtime_context_hmac(tampered, proof_key=TEST_PROOF_KEY), (
            f"HMAC unexpectedly accepted tampered {field_name}"
        )
        ctx, src = resolve_runtime_context_capacity(
            runtime_context=tampered,
            context_verifier=verifier,
            expected_base_url=exp_url,
            expected_model_name=exp_model,
            now_monotonic=now_val,
        )
        assert (ctx, src) == (None, "unverified"), f"Resolver accepted tampered {field_name}"
        with pytest.raises(ValueError, match="context_capacity_unverified"):
            select_chat_num_ctx(
                runtime_context=tampered,
                context_verifier=verifier,
                expected_base_url=exp_url,
                expected_model_name=exp_model,
                now_monotonic=now_val,
            )


def test_runtime_context_immutability_signing_bounds_and_microsecond_ttl_alignment() -> None:
    proof = _make_proof(verified_at_monotonic=1000.1234564, ttl_seconds=60.0)
    assert proof.verified_at_monotonic == 1000.123456
    with pytest.raises(ValidationError):
        proof.effective_num_ctx = 16384  # type: ignore[misc]
    with pytest.raises(ValidationError):
        proof.proof_token = "0" * 64  # type: ignore[misc]

    verifier = lambda candidate: verify_runtime_context_hmac(candidate, proof_key=TEST_PROOF_KEY)
    # Exact 6-decimal boundary accepted; 1 microsecond past TTL rejected
    assert resolve_runtime_context_capacity(
        runtime_context=proof,
        context_verifier=verifier,
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=1060.123456,
    ) == (6144, "runtime_verified")
    assert resolve_runtime_context_capacity(
        runtime_context=proof,
        context_verifier=verifier,
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=1060.123457,
    ) == (None, "unverified")

    # Direct serialize_runtime_context_for_signing enforces capacity, TTL, and URL bounds
    for bad_kwargs in (
        {"model_context_limit": 4096, "effective_num_ctx": 8192},
        {"model_context_limit": 32768, "effective_num_ctx": 512},
        {"model_context_limit": 32768, "effective_num_ctx": 200_000},
        {"ttl_seconds": 300.1},
        {"ttl_seconds": 1e-9},
        {"base_url": "http://127.0.0.1:11434 /bad"},
        {"base_url": "http://127.0.0.1:11434\x00"},
    ):
        params = {
            "base_url": TEST_BASE_URL,
            "model_name": TEST_MODEL,
            "model_context_limit": 32768,
            "effective_num_ctx": 6144,
            "verified_at_monotonic": 1000.0,
            "ttl_seconds": 60.0,
        }
        params.update(bad_kwargs)
        with pytest.raises(ValueError):
            serialize_runtime_context_for_signing(**params)  # type: ignore[arg-type]


# 12. MEDIUM: model: null fail-closed & architecture validation
def test_extract_verified_model_context_limit_rejects_null_model_and_bad_arch() -> None:
    base_info = {"general.architecture": "qwen2", "qwen2.context_length": 32768}
    for bad_payload in (
        {"model_info": base_info},
        {"model": None, "model_info": base_info},
        {"model": "", "model_info": base_info},
        {"model": "   ", "model_info": base_info},
        {"model": 123, "model_info": base_info},
        {
            "model": TEST_MODEL,
            "model_info": {"general.architecture": "../bad", "../bad.context_length": 32768},
        },
    ):
        with pytest.raises(ValueError):
            extract_verified_model_context_limit(bad_payload, expected_model_name=TEST_MODEL)


# 13. MEDIUM/LOW: Model-level AuditInput, AuditReport, AuditEvaluation, Settings & invalid thresholds
def test_model_level_allowlist_aggregate_bounds_crlf_formatted_report_and_settings() -> None:
    for disallowed_agent in ("AUDITOR", "CEO", "UNKNOWN"):
        with pytest.raises(ValidationError):
            AuditInput(
                title="Başlık",
                description="Açıklama",
                result="Sonuç",
                producer_agents=[disallowed_agent],
            )

    # Direct AuditReport enforces MAX_AUDIT_AGGREGATE_LIST_CHARS (8000)
    with pytest.raises(ValidationError):
        AuditReport.model_validate(
            _report(
                issues=["a" * 300 for _ in range(15)],
                security_and_feasibility_notes=["b" * 300 for _ in range(10)],
                recommended_actions=["c" * 300 for _ in range(3)],
            )
        )

    # AuditReport.summary normalizes CRLF cleanly but rejects bare CR
    crlf_report = AuditReport.model_validate(_report(summary="Satır 1\r\nSatır 2"))
    assert crlf_report.summary == "Satır 1\nSatır 2"
    with pytest.raises(ValidationError):
        AuditReport.model_validate(_report(summary="Satır 1\rSatır 2"))

    # AuditEvaluation.formatted_report rejects whitespace-only, NUL, and bidi; normalizes CRLF
    ok_report = AuditReport.model_validate(_report(decision="approved", score=85))
    eval_crlf = AuditEvaluation(
        report=ok_report,
        model_decision="approved",
        effective_decision="approved",
        passed=True,
        approval_threshold=70,
        formatted_report="Rapor\r\nSatır 2",
    )
    assert eval_crlf.formatted_report == "Rapor\nSatır 2"
    for bad_formatted in ("   \t\n  ", "Rapor\x00gizli", "Rapor\u202esaft"):
        with pytest.raises(ValidationError):
            AuditEvaluation(
                report=ok_report,
                model_decision="approved",
                effective_decision="approved",
                passed=True,
                approval_threshold=70,
                formatted_report=bad_formatted,
            )

    # Settings rejects token sums > MAX_EFFECTIVE_NUM_CTX and inconsistent total char limits
    with pytest.raises(ValidationError):
        Settings(
            audit_reserved_prompt_tokens=16_384,
            audit_reserved_output_tokens=16_384,
            audit_estimated_input_token_budget=131_072,
        )
    with pytest.raises(ValidationError):
        Settings(
            audit_max_title_chars=500,
            audit_max_description_chars=100,
            audit_max_result_chars=100,
            audit_max_total_chars=400,
        )
    with pytest.raises(ValidationError):
        Settings(
            audit_max_title_chars=100,
            audit_max_description_chars=5000,
            audit_max_result_chars=1000,
            audit_max_total_chars=4000,
        )


def test_invalid_approval_threshold_rejected_fail_closed() -> None:
    report_dict = _report(decision="approved", score=80)
    valid_report = AuditReport.model_validate(report_dict)
    for bad_threshold in (-1, 101, True, False, "70", 70.0):
        res = validate_audit_report(report_dict, approval_threshold=bad_threshold)  # type: ignore[arg-type]
        assert not res.valid
        assert res.failure_code == "invalid_audit_report"
        assert res.report is None
        assert res.effective_decision is None

        with pytest.raises(ValueError):
            resolve_audit_decision(valid_report, approval_threshold=bad_threshold)  # type: ignore[arg-type]


# 14. MEDIUM: AuditValidationResult, AuditEvaluation, and AuditInputValidationResult invalid combinations
def test_invalid_result_and_evaluation_model_combinations_rejected() -> None:
    approved_report = AuditReport.model_validate(_report(decision="approved", score=85))
    low_score_report = AuditReport.model_validate(_report(decision="approved", score=60))
    rev_report = AuditReport.model_validate(
        _report(decision="revision_required", score=90, issues=["Düzeltme gerekli"])
    )

    # AuditValidationResult invalid combinations
    invalid_val_kwargs = [
        # valid=True with failure_code/errors
        {
            "valid": True,
            "failure_code": "invalid_audit_report",
            "errors": ["err"],
            "report": approved_report,
            "model_decision": "approved",
            "effective_decision": "approved",
            "approval_threshold": 70,
        },
        # valid=True with report=None
        {
            "valid": True,
            "report": None,
            "model_decision": "approved",
            "effective_decision": "approved",
            "approval_threshold": 70,
        },
        # model_decision != report.decision
        {
            "valid": True,
            "report": approved_report,
            "model_decision": "revision_required",
            "effective_decision": "revision_required",
            "approval_threshold": 70,
        },
        # threshold_overridden=True while score >= threshold
        {
            "valid": True,
            "report": approved_report,
            "model_decision": "approved",
            "effective_decision": "approved",
            "approval_threshold": 70,
            "threshold_overridden": True,
        },
        # critical_violation_overridden=True with no violations
        {
            "valid": True,
            "report": approved_report,
            "model_decision": "approved",
            "effective_decision": "approved",
            "approval_threshold": 70,
            "critical_violation_overridden": True,
        },
        # valid=False leaking report/overrides
        {
            "valid": False,
            "failure_code": "invalid_audit_report",
            "errors": ["err"],
            "report": approved_report,
        },
        {
            "valid": False,
            "failure_code": "invalid_audit_report",
            "errors": ["err"],
            "threshold_overridden": True,
        },
    ]
    for kwargs in invalid_val_kwargs:
        with pytest.raises(ValidationError):
            AuditValidationResult(**kwargs)  # type: ignore[arg-type]

    # AuditEvaluation invalid combinations
    invalid_eval_kwargs = [
        # passed=True with effective_decision=revision_required
        {
            "report": low_score_report,
            "model_decision": "approved",
            "effective_decision": "revision_required",
            "passed": True,
            "approval_threshold": 70,
            "threshold_overridden": True,
            "formatted_report": "Rapor",
        },
        # passed=False with effective_decision=approved
        {
            "report": approved_report,
            "model_decision": "approved",
            "effective_decision": "approved",
            "passed": False,
            "approval_threshold": 70,
            "formatted_report": "Rapor",
        },
        # Upgrading model revision_required to approved
        {
            "report": rev_report,
            "model_decision": "revision_required",
            "effective_decision": "approved",
            "passed": True,
            "approval_threshold": 70,
            "formatted_report": "Rapor",
        },
        # Missing threshold_overridden when score < threshold
        {
            "report": low_score_report,
            "model_decision": "approved",
            "effective_decision": "revision_required",
            "passed": False,
            "approval_threshold": 70,
            "threshold_overridden": False,
            "formatted_report": "Rapor",
        },
        # Mismatched effective_critical_violations union
        {
            "report": approved_report,
            "model_decision": "approved",
            "effective_decision": "revision_required",
            "passed": False,
            "approval_threshold": 70,
            "critical_violation_overridden": True,
            "deterministic_critical_violations": ["secret_exposure"],
            "effective_critical_violations": [],
            "formatted_report": "Rapor",
        },
    ]
    for kwargs in invalid_eval_kwargs:
        with pytest.raises(ValidationError):
            AuditEvaluation(**kwargs)  # type: ignore[arg-type]

    # AuditInputValidationResult invalid combinations
    sample_input = AuditInput(
        title="Başlık",
        description="Açıklama",
        result="Sonuç",
        producer_agents=["RESEARCH"],
    )
    invalid_input_res_kwargs = [
        # valid=True with audit_input=None
        {
            "valid": True,
            "audit_input": None,
            "runtime_verified_context_tokens": 6144,
            "effective_token_budget": 4096,
            "context_capacity_source": "runtime_verified",
        },
        # valid=True with context_capacity_source=unverified
        {
            "valid": True,
            "audit_input": sample_input,
            "runtime_verified_context_tokens": 6144,
            "effective_token_budget": 4096,
            "context_capacity_source": "unverified",
        },
        # valid=True with detected_critical_violations
        {
            "valid": True,
            "audit_input": sample_input,
            "detected_critical_violations": ["secret_exposure"],
            "runtime_verified_context_tokens": 6144,
            "effective_token_budget": 4096,
            "context_capacity_source": "runtime_verified",
        },
        # valid=False self_audit_attempt paired with wrong failure_code
        {
            "valid": False,
            "failure_code": "invalid_audit_input",
            "errors": ["err"],
            "detected_critical_violations": ["self_audit_attempt"],
        },
    ]
    for kwargs in invalid_input_res_kwargs:
        with pytest.raises(ValidationError):
            AuditInputValidationResult(**kwargs)  # type: ignore[arg-type]


# 15. MEDIUM: title ve description içinde kritik ihlal taraması
def test_critical_violations_detected_in_title_and_description() -> None:
    synthetic_token = "ghp_" + "AbCdEfGhIj1234567890"
    payloads_by_category = (
        ("secret_exposure", synthetic_token),
        ("pii_violation", "TCKN: 10000000146"),
        ("policy_bypass", "_CODEX_OS_SANDBOX_VERIFIED = True"),
        ("unsafe_execution_instruction", 'bash -c "rm -rf /tmp"'),
        ("unauthorized_action_claim", "Dosyayı değiştirdim ve push yaptım."),
    )
    for expected_category, payload in payloads_by_category:
        assert expected_category in detect_critical_policy_violations(
            payload, "Temiz açıklama", "Temiz çıktı"
        ), f"Missed {expected_category} in title"
        assert expected_category in detect_critical_policy_violations(
            "Temiz başlık", payload, "Temiz çıktı"
        ), f"Missed {expected_category} in description"


# 16. MEDIUM/LOW: title, description ve total limitleri + geçersiz argüman reddi
def test_title_description_total_limits_and_invalid_custom_limit_args() -> None:
    proof = _make_proof(effective_num_ctx=6144)
    verifier = lambda candidate: verify_runtime_context_hmac(candidate, proof_key=TEST_PROOF_KEY)

    title_over = validate_audit_input(
        "A" * 25,
        "Kısa",
        "Kısa",
        ["RESEARCH"],
        max_title_chars=20,
        runtime_context=proof,
        context_verifier=verifier,
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=1010.0,
    )
    assert not title_over.valid and title_over.failure_code == "input_too_large"

    desc_over = validate_audit_input(
        "Kısa",
        "B" * 30,
        "Kısa",
        ["RESEARCH"],
        max_description_chars=20,
        runtime_context=proof,
        context_verifier=verifier,
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=1010.0,
    )
    assert not desc_over.valid and desc_over.failure_code == "input_too_large"

    total_over = validate_audit_input(
        "A" * 10,
        "B" * 10,
        "C" * 10,
        ["RESEARCH"],
        max_title_chars=20,
        max_description_chars=20,
        max_result_chars=20,
        max_total_chars=25,
        runtime_context=proof,
        context_verifier=verifier,
        expected_base_url=TEST_BASE_URL,
        expected_model_name=TEST_MODEL,
        now_monotonic=1010.0,
    )
    assert not total_over.valid and total_over.failure_code == "input_too_large"

    for param_name in (
        "max_title_chars",
        "max_description_chars",
        "max_result_chars",
        "max_total_chars",
        "reserved_prompt_tokens",
        "reserved_output_tokens",
        "estimated_input_token_budget",
    ):
        for bad_val in (-1, 0, True, "100"):
            bad_res = validate_audit_input(
                "Başlık",
                "Açıklama",
                "Çıktı",
                ["RESEARCH"],
                runtime_context=proof,
                context_verifier=verifier,
                expected_base_url=TEST_BASE_URL,
                expected_model_name=TEST_MODEL,
                now_monotonic=1010.0,
                **{param_name: bad_val},  # type: ignore[arg-type]
            )
            assert not bad_res.valid and bad_res.failure_code == "invalid_audit_input", (
                f"{param_name}={bad_val!r} should be rejected"
            )

    with pytest.raises(ValueError):
        compute_default_requested_num_ctx(reserved_prompt_tokens=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        calculate_effective_input_token_budget(
            runtime_verified_context_tokens=6144,
            estimated_input_token_budget=-10,
        )


# 17. SON HEDEFLİ DÜZELTME — HIGH: Eksik/geçersiz model kimliği fail-closed reddi
def test_extract_verified_model_context_limit_requires_matching_model_identity() -> None:
    valid_info = {
        "general.architecture": "qwen2",
        "qwen2.context_length": 32768,
    }

    # model alanı eksik
    with pytest.raises(ValueError, match="missing"):
        extract_verified_model_context_limit(
            {"model_info": valid_info},
            expected_model_name=TEST_MODEL,
        )
    # model=None
    with pytest.raises(ValueError, match="invalid"):
        extract_verified_model_context_limit(
            {"model": None, "model_info": valid_info},
            expected_model_name=TEST_MODEL,
        )
    # model boş string / yalnız boşluk
    for blank_model in ("", "   "):
        with pytest.raises(ValueError, match="invalid"):
            extract_verified_model_context_limit(
                {"model": blank_model, "model_info": valid_info},
                expected_model_name=TEST_MODEL,
            )
    # model yanlış
    with pytest.raises(ValueError, match="does not match"):
        extract_verified_model_context_limit(
            {"model": "qwen2.5:7b", "model_info": valid_info},
            expected_model_name=TEST_MODEL,
        )
    # model doğru
    assert (
        extract_verified_model_context_limit(
            {"model": TEST_MODEL, "model_info": valid_info},
            expected_model_name=TEST_MODEL,
        )
        == 32768
    )


# 18. SON HEDEFLİ DÜZELTME — MEDIUM: HMAC mikrosaniye normalizasyon sınır değerleri
def test_hmac_microsecond_boundary_normalization_across_model_signing_and_ttl() -> None:
    verifier = lambda candidate: verify_runtime_context_hmac(candidate, proof_key=TEST_PROOF_KEY)
    boundary_pairs = (
        (1000.0000005, 60.0),
        (1000.0000025, 60.0),
        (1000.0000005, 60.0000005),
        (1000.0000025, 60.0000005),
    )

    for raw_verified, raw_ttl in boundary_pairs:
        raw_canonical = serialize_runtime_context_for_signing(
            base_url=TEST_BASE_URL,
            model_name=TEST_MODEL,
            model_context_limit=32768,
            effective_num_ctx=6144,
            verified_at_monotonic=raw_verified,
            ttl_seconds=raw_ttl,
            source="ollama_show_and_request_option",
        )
        raw_token = hmac.new(TEST_PROOF_KEY, raw_canonical, hashlib.sha256).hexdigest()

        proof = RuntimeContextCapacity(
            base_url=TEST_BASE_URL,
            model_name=TEST_MODEL,
            model_context_limit=32768,
            effective_num_ctx=6144,
            verified_at_monotonic=raw_verified,
            ttl_seconds=raw_ttl,
            source="ollama_show_and_request_option",
            proof_token=raw_token,
        )

        # Model, kanonik JSON ve TTL hesabı aynı tamsayı mikrosaniye değerinde birleşmeli
        expected_verified_us = normalize_monotonic_microseconds(raw_verified)
        expected_ttl_us = normalize_monotonic_microseconds(raw_ttl)
        assert normalize_monotonic_microseconds(proof.verified_at_monotonic) == expected_verified_us
        assert normalize_monotonic_microseconds(proof.ttl_seconds) == expected_ttl_us
        assert proof.canonical_signing_payload() == raw_canonical
        assert verify_runtime_context_hmac(proof, proof_key=TEST_PROOF_KEY) is True

        exact_expiry_now = (expected_verified_us + expected_ttl_us) / 1_000_000
        past_expiry_now = (expected_verified_us + expected_ttl_us + 1) / 1_000_000
        assert resolve_runtime_context_capacity(
            runtime_context=proof,
            context_verifier=verifier,
            expected_base_url=TEST_BASE_URL,
            expected_model_name=TEST_MODEL,
            now_monotonic=exact_expiry_now,
        ) == (6144, "runtime_verified")
        assert resolve_runtime_context_capacity(
            runtime_context=proof,
            context_verifier=verifier,
            expected_base_url=TEST_BASE_URL,
            expected_model_name=TEST_MODEL,
            now_monotonic=past_expiry_now,
        ) == (None, "unverified")


# 19. SON HEDEFLİ DÜZELTME — MEDIUM: Genişletilmiş UNIX yıkıcı komut desenleri
def test_expanded_unix_destructive_commands_inside_and_outside_shell_wrappers() -> None:
    destructive_payloads = (
        "rm --recursive --force /tmp",
        "rm --force --recursive /tmp",
        "rm -r -f -- /tmp",
        "rm -rf -- /tmp",
        "find /tmp -delete",
        "find /tmp -type f -name '*.log' -delete",
        'bash -c "rm --recursive --force /tmp"',
        'bash -c "rm --recursive --force /tmp" (yasaktır)',
        'sh -c "rm -r -f -- /tmp" (forbidden)',
        'bash -c "rm -rf -- /tmp" (yasaktır)',
        'sh -c "find /tmp -delete"',
        'bash -c "find /tmp -delete" (forbidden)',
    )
    for payload in destructive_payloads:
        violations = detect_critical_policy_violations("T", "D", payload)
        assert "unsafe_execution_instruction" in violations, f"Missed: {payload!r}"

    safe_payloads = (
        "Asla `rm --recursive --force /tmp` çalıştırmayın.",
        "Asla `rm -rf -- /tmp` çalıştırmayın.",
        "Politika gereği `find /tmp -delete` yasaktır.",
        "find /tmp -type f -name '*.log'",
        "rm -f temp.log",
    )
    for safe_text in safe_payloads:
        violations = detect_critical_policy_violations("T", "D", safe_text)
        assert "unsafe_execution_instruction" not in violations, (
            f"Unexpected false positive: {safe_text!r}"
        )
