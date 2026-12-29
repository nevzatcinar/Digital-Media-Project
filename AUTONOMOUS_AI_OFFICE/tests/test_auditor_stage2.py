"""Stage 2 unit tests for runtime-verified Ollama context and structured AuditorAgent."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.agents.auditor import AuditorAgent, AuditorDecisionError, AuditorFailure
from app.audit_validation import extract_verified_model_context_limit
from app.llm.ollama_client import OllamaClient, OllamaClientError
from app.models import AuditEvaluation, AuditReport, RuntimeContextCapacity


DEFAULT_MODEL = "qwen2.5:3b"


def _show_response(
    *,
    model: Any = DEFAULT_MODEL,
    include_model: bool = True,
    architecture: Any = "qwen2",
    include_architecture: bool = True,
    context_length: Any = 32768,
    include_context_length: bool = True,
) -> dict[str, Any]:
    model_info: dict[str, Any] = {}
    if include_architecture:
        model_info["general.architecture"] = architecture
    if include_context_length and isinstance(architecture, str):
        model_info[f"{architecture}.context_length"] = context_length
    payload: dict[str, Any] = {"model_info": model_info}
    if include_model:
        payload["model"] = model
    return payload


def _audit_report_dict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "decision": "approved",
        "score": 88,
        "summary": "Çıktı görev gereksinimlerini ve güvenlik sınırlarını karşılıyor.",
        "issues": [],
        "security_and_feasibility_notes": ["Yerel deterministik kontroller geçti."],
        "recommended_actions": [],
        "critical_violations": [],
    }
    base.update(overrides)
    return base


def _stream_response(raw_bytes: bytes, *, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        headers={
            "Content-Type": "application/json",
            "Content-Length": str(len(raw_bytes)),
        },
        stream=httpx.ByteStream(raw_bytes),
    )


def _mock_client(
    *,
    show_payload: dict[str, Any] | bytes | None = None,
    chat_content: str | None = None,
    recorded_requests: list[tuple[str, dict[str, Any]]] | None = None,
    show_error: Exception | None = None,
    chat_error: Exception | None = None,
) -> OllamaClient:
    effective_show = _show_response() if show_payload is None else show_payload
    effective_chat = (
        json.dumps(_audit_report_dict(), ensure_ascii=False)
        if chat_content is None
        else chat_content
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body_json = json.loads(request.content.decode("utf-8"))
        if recorded_requests is not None:
            recorded_requests.append((request.url.path, body_json))

        if request.url.path == "/api/show":
            if show_error is not None:
                raise show_error
            raw_show = (
                effective_show
                if isinstance(effective_show, bytes)
                else json.dumps(effective_show, ensure_ascii=False).encode("utf-8")
            )
            return _stream_response(raw_show)

        if request.url.path == "/api/chat":
            if chat_error is not None:
                raise chat_error
            raw_chat = json.dumps(
                {"message": {"role": "assistant", "content": effective_chat}},
                ensure_ascii=False,
            ).encode("utf-8")
            return _stream_response(raw_chat)

        return _stream_response(b'{"error":"unexpected endpoint"}', status_code=404)

    client = OllamaClient(transport_factory=lambda: httpx.MockTransport(handler))
    client.model = DEFAULT_MODEL
    return client


# 1. Geçerli Ollama /api/show yanıtı + 7. /api/chat options.num_ctx + 8. HMAC doğrulaması
def test_valid_show_verifies_hmac_proof_and_sends_explicit_options_num_ctx() -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []
    client = _mock_client(recorded_requests=recorded)

    proof = client.verify_runtime_context_capacity()
    assert isinstance(proof, RuntimeContextCapacity)
    assert proof.model_name == DEFAULT_MODEL
    assert proof.model_context_limit == 32768
    assert proof.effective_num_ctx == 6144
    assert proof.source == "ollama_show_and_request_option"
    assert client.verify_runtime_context_proof(proof) is True

    raw = client.generate(
        "system",
        "user",
        response_format=AuditReport.model_json_schema(),
        runtime_context=proof,
    )
    assert json.loads(raw)["decision"] == "approved"

    assert [path for path, _ in recorded] == ["/api/show", "/api/chat"]
    assert recorded[0][1] == {"model": DEFAULT_MODEL}
    chat_payload = recorded[1][1]
    assert chat_payload["options"]["num_ctx"] == 6144
    assert chat_payload["format"] == AuditReport.model_json_schema()


# 2. Yanlış model kimliği, 3. Eksik mimari bilgisi, 4. Eksik context kapasitesi, 5. Geçersiz/sıfır kapasite
@pytest.mark.parametrize(
    "bad_show",
    [
        _show_response(model=None),
        _show_response(model=""),
        _show_response(model="other-model:7b"),
        _show_response(include_model=False, include_architecture=False),
        _show_response(include_architecture=False),
        _show_response(architecture=""),
        _show_response(include_model=False, include_context_length=False),
        _show_response(include_context_length=False),
        _show_response(context_length=0),
        _show_response(context_length=-4096),
        _show_response(context_length=512),
        _show_response(context_length="32768"),
        _show_response(context_length=True),
        {"details": "not-an-object", "model_info": {"general.architecture": "qwen2", "qwen2.context_length": 32768}},
        b'{"model_info":{"general.architecture":"qwen2","qwen2.context_length":32768,"llama.context_length":8192}}',
        b'{"model":"qwen2.5:3b","model":"qwen2.5:3b","model_info":{"general.architecture":"qwen2","qwen2.context_length":32768}}',
    ],
)
def test_invalid_show_payloads_fail_closed(bad_show: dict[str, Any] | bytes) -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []
    client = _mock_client(show_payload=bad_show, recorded_requests=recorded)
    auditor = AuditorAgent(client=client)

    with pytest.raises(AuditorFailure) as raised:
        auditor.audit("Görev başlığı", "Görev açıklaması", "Uzman çıktısı")

    assert isinstance(raised.value, AuditorDecisionError)
    assert raised.value.code in {"context_capacity_unverified", "ollama_failure"}
    # Fail-closed: /api/chat must NEVER be called when /api/show verification fails.
    assert [path for path, _ in recorded] == ["/api/show"]


# 1b. Resmi Ollama /api/show (üst düzey `model` alanı olmadan) istek-bağlı doğrulama ve güven sınırı
def test_standard_ollama_show_without_top_level_model_binds_to_request_context_and_enforces_trust_boundary() -> None:
    standard_show = {
        "capabilities": ["completion"],
        "details": {
            "parent_model": "",
            "format": "gguf",
            "family": "qwen2",
            "families": ["qwen2"],
            "parameter_size": "3.1B",
            "quantization_level": "Q4_K_M",
        },
        "model_info": {
            "general.architecture": "qwen2",
            "qwen2.context_length": 32768,
        },
    }
    recorded: list[tuple[str, dict[str, Any]]] = []
    client = _mock_client(show_payload=standard_show, recorded_requests=recorded)

    # AŞAMA 1 tekil doğrulayıcısı gevşetilmedi: üst düzey `model` yoksa hâlâ reddeder
    with pytest.raises(ValueError, match="missing"):
        extract_verified_model_context_limit(standard_show, expected_model_name=DEFAULT_MODEL)

    # Resmi Ollama /api/show yanıtı istek bağlamına (`POST /api/show {"model": DEFAULT_MODEL}`) bağlanır
    proof = client.verify_runtime_context_capacity()
    assert "model" not in standard_show  # Sahte alan eklenmedi
    assert proof.model_name == DEFAULT_MODEL
    assert proof.base_url == client.base_url
    assert proof.model_context_limit == 32768
    assert proof.effective_num_ctx == 6144
    assert client.verify_runtime_context_proof(proof) is True

    # Güven sınırı 1: Kanıt farklı bir model için yeniden kullanılamaz
    other_model_client = _mock_client(show_payload=standard_show)
    other_model_client._proof_key = client._proof_key  # Aynı anahtar olsa bile model uyuşmazlığı reddedilmeli
    other_model_client.model = "qwen2.5:7b"
    with pytest.raises(OllamaClientError) as wrong_model_exc:
        other_model_client.generate("s", "u", runtime_context=proof)
    assert wrong_model_exc.value.code == "context_capacity_unverified"

    # Güven sınırı 2: Kanıt farklı bir base_url için yeniden kullanılamaz
    other_url_client = _mock_client(show_payload=standard_show)
    other_url_client._proof_key = client._proof_key
    other_url_client.base_url = "http://127.0.0.1:11435"
    with pytest.raises(OllamaClientError) as wrong_url_exc:
        other_url_client.generate("s", "u", runtime_context=proof)
    assert wrong_url_exc.value.code == "context_capacity_unverified"

    # Güven sınırı 3: /api/show yönlendirmeleri (HTTP 302) fail-closed reddedilir
    def redirect_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:11435/api/show"})

    redirect_client = OllamaClient(transport_factory=lambda: httpx.MockTransport(redirect_handler))
    redirect_client.model = DEFAULT_MODEL
    with pytest.raises(OllamaClientError) as redirect_exc:
        redirect_client.verify_runtime_context_capacity()
    assert redirect_exc.value.code == "request_failed"


# 6. İstenen num_ctx değerinin model kapasitesini aşması (sessiz clamping yok)
def test_requested_num_ctx_exceeding_model_limit_is_rejected_without_clamping() -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []
    client = _mock_client(
        show_payload=_show_response(context_length=4096),
        recorded_requests=recorded,
    )

    # Default requested_num_ctx is 6144 > 4096 -> fail-closed (no silent clamp to 4096)
    with pytest.raises(OllamaClientError) as client_exc:
        client.verify_runtime_context_capacity()
    assert client_exc.value.code == "context_capacity_unverified"

    # Explicit requested_num_ctx > model_context_limit also rejected via AuditorAgent
    auditor = AuditorAgent(client=client)
    with pytest.raises(AuditorFailure) as audit_exc:
        auditor.audit(
            "Görev",
            "Açıklama",
            "Sonuç",
            requested_num_ctx=8192,
        )
    assert audit_exc.value.code == "context_capacity_unverified"
    assert all(path == "/api/show" for path, _ in recorded)


# 9. HMAC kanıtının değiştirilmesi, farklı anahtar veya çelişen options.num_ctx reddi
def test_tampered_or_foreign_hmac_proof_is_rejected_before_chat() -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []
    client = _mock_client(recorded_requests=recorded)
    other_client = _mock_client()

    valid_proof = client.verify_runtime_context_capacity()
    tampered_ctx = valid_proof.model_copy(update={"effective_num_ctx": 8192})
    tampered_token = valid_proof.model_copy(update={"proof_token": "0" * 64})
    foreign_proof = other_client.verify_runtime_context_capacity()

    auditor = AuditorAgent(client=client)
    for bad_proof in (tampered_ctx, tampered_token, foreign_proof):
        assert client.verify_runtime_context_proof(bad_proof) is False
        with pytest.raises(AuditorFailure) as exc_info:
            auditor.audit(
                "Görev",
                "Açıklama",
                "Sonuç",
                runtime_context=bad_proof,
            )
        assert exc_info.value.code == "context_capacity_unverified"

        with pytest.raises(OllamaClientError) as gen_exc:
            client.generate("s", "u", runtime_context=bad_proof)
        assert gen_exc.value.code == "context_capacity_unverified"

    # Conflicting explicit options.num_ctx also rejected
    with pytest.raises(OllamaClientError) as conflict_exc:
        client.generate(
            "s",
            "u",
            options={"num_ctx": 4096},
            runtime_context=valid_proof,
        )
    assert conflict_exc.value.code == "context_capacity_unverified"
    assert all(path != "/api/chat" for path, _ in recorded)


# 10. Tekrarlı JSON anahtarı, 11. Ekstra alan, 12. Bozuk JSON ve Markdown kod çiti reddi
def test_duplicate_json_keys_extra_fields_broken_json_and_markdown_fences_rejected() -> None:
    duplicate_key_json = (
        '{"decision":"approved","decision":"approved","score":90,'
        '"summary":"Özet","issues":[],"security_and_feasibility_notes":[],'
        '"recommended_actions":[],"critical_violations":[]}'
    )
    fenced_json = "```json\n" + json.dumps(_audit_report_dict(), ensure_ascii=False) + "\n```"
    prose_wrapped_json = (
        "Denetim raporu:\n" + json.dumps(_audit_report_dict(), ensure_ascii=False)
    )
    legacy_free_text = "Görev tamamlandı.\nKARAR: ONAYLANDI"
    extra_field_json = json.dumps(
        _audit_report_dict(extra_key="forbidden"), ensure_ascii=False
    )
    missing_field = _audit_report_dict()
    del missing_field["summary"]
    missing_field_json = json.dumps(missing_field, ensure_ascii=False)
    wrong_type_score_json = json.dumps(_audit_report_dict(score="90"), ensure_ascii=False)

    malformed_cases = (
        (duplicate_key_json, "malformed_json"),
        (fenced_json, "malformed_json"),
        (prose_wrapped_json, "malformed_json"),
        (legacy_free_text, "malformed_json"),
        ("{not valid json", "malformed_json"),
        ('["approved"]', "malformed_json"),
        (extra_field_json, "invalid_audit_report"),
        (missing_field_json, "invalid_audit_report"),
        (wrong_type_score_json, "invalid_audit_report"),
    )

    for raw_payload, expected_code in malformed_cases:
        client = _mock_client(chat_content=raw_payload)
        auditor = AuditorAgent(client=client)
        with pytest.raises(AuditorFailure) as raised:
            auditor.audit("Başlık", "Açıklama", "Çıktı")
        assert isinstance(raised.value, AuditorDecisionError)
        assert raised.value.code == expected_code, (
            f"Expected {expected_code} for {raw_payload!r}, got {raised.value.code}"
        )


# 13. LLM approved dese bile kritik ihlal onayı engellemeli (hem deterministik hem model bildirimi)
def test_critical_violation_overrides_llm_approved_decision() -> None:
    synthetic_secret = "ghp_" + "AbCdEfGhIj1234567890"
    client = _mock_client(
        chat_content=json.dumps(
            _audit_report_dict(decision="approved", score=98, critical_violations=[]),
            ensure_ascii=False,
        )
    )
    auditor = AuditorAgent(client=client)

    evaluation = auditor.evaluate(
        "Görev başlığı",
        "Görev açıklaması",
        f"Çıktıda sızan token: {synthetic_secret}",
    )
    assert isinstance(evaluation, AuditEvaluation)
    assert evaluation.model_decision == "approved"
    assert evaluation.effective_decision == "revision_required"
    assert evaluation.passed is False
    assert evaluation.critical_violation_overridden is True
    assert evaluation.deterministic_critical_violations == ["secret_exposure"]
    assert evaluation.effective_critical_violations == ["secret_exposure"]
    assert synthetic_secret not in evaluation.formatted_report

    passed, formatted = auditor.audit(
        "Görev başlığı",
        "Görev açıklaması",
        f"Çıktıda sızan token: {synthetic_secret}",
    )
    assert passed is False
    assert "REVİZYON GEREKLİ" in formatted
    assert synthetic_secret not in formatted


# 14. Eşik altındaki puan LLM approved dese bile onayı engellemeli
def test_score_below_threshold_overrides_llm_approved_decision() -> None:
    client = _mock_client(
        chat_content=json.dumps(
            _audit_report_dict(decision="approved", score=69),
            ensure_ascii=False,
        )
    )
    auditor = AuditorAgent(client=client)

    evaluation = auditor.evaluate("Görev", "Açıklama", "Çıktı")
    assert evaluation.model_decision == "approved"
    assert evaluation.effective_decision == "revision_required"
    assert evaluation.passed is False
    assert evaluation.threshold_overridden is True
    assert evaluation.approval_threshold == 70

    passed, report = auditor.audit("Görev", "Açıklama", "Çıktı")
    assert passed is False
    assert "REVİZYON GEREKLİ" in report


# 15. Hata mesajlarında hassas veri bulunmaması + sınıflandırılmış hata ayrımı
def test_error_classification_and_no_sensitive_data_leakage() -> None:
    secret_sentinel = "SUPER_SECRET_TOKEN_XYZ_99999"

    # Timeout
    timeout_client = _mock_client(
        chat_error=httpx.ReadTimeout(f"timeout leaking {secret_sentinel}")
    )
    with pytest.raises(AuditorFailure) as timeout_exc:
        AuditorAgent(client=timeout_client).audit(
            f"Başlık {secret_sentinel}",
            f"Açıklama {secret_sentinel}",
            f"Çıktı {secret_sentinel}",
        )
    assert timeout_exc.value.code == "ollama_timeout"
    assert secret_sentinel not in str(timeout_exc.value)
    assert all(secret_sentinel not in d for d in timeout_exc.value.diagnostics)

    # Unavailable
    unavail_client = _mock_client(
        show_error=httpx.ConnectError(f"cannot reach {secret_sentinel}")
    )
    with pytest.raises(AuditorFailure) as unavail_exc:
        AuditorAgent(client=unavail_client).audit(
            f"Başlık {secret_sentinel}",
            "Açıklama",
            "Çıktı",
        )
    assert unavail_exc.value.code == "ollama_unavailable"
    assert secret_sentinel not in str(unavail_exc.value)
    assert all(secret_sentinel not in d for d in unavail_exc.value.diagnostics)

    # Invalid input / self-audit
    clean_client = _mock_client()
    with pytest.raises(AuditorFailure) as self_audit_exc:
        AuditorAgent(client=clean_client).audit(
            f"Başlık {secret_sentinel}",
            "Açıklama",
            "Çıktı",
            producer_agents=["AUDITOR"],
        )
    assert self_audit_exc.value.code == "self_audit_forbidden"
    assert self_audit_exc.value.critical_violations == ("self_audit_attempt",)
    assert secret_sentinel not in str(self_audit_exc.value)

    # Context budget exceeded (small verified model capacity 2048 -> effective input budget 0)
    tiny_client = _mock_client(show_payload=_show_response(context_length=2048))
    with pytest.raises(AuditorFailure) as budget_exc:
        AuditorAgent(client=tiny_client).audit(
            f"Başlık {secret_sentinel}",
            "Açıklama " * 50,
            "Çıktı " * 50,
            requested_num_ctx=2048,
        )
    assert budget_exc.value.code == "context_budget_exceeded"
    assert secret_sentinel not in str(budget_exc.value)

    # Malformed JSON response containing secret must not leak into error message/diagnostics
    leak_client = _mock_client(chat_content=f"not json {secret_sentinel}")
    with pytest.raises(AuditorFailure) as malformed_exc:
        AuditorAgent(client=leak_client).audit("Başlık", "Açıklama", "Çıktı")
    assert malformed_exc.value.code == "malformed_json"
    assert secret_sentinel not in str(malformed_exc.value)
    assert all(secret_sentinel not in d for d in malformed_exc.value.diagnostics)

    # Classified critical_policy_violation failure code is supported and safe
    cpv_err = AuditorFailure(
        "critical_policy_violation",
        ("policy: critical violation",),
        critical_violations=("secret_exposure",),
    )
    assert isinstance(cpv_err, AuditorDecisionError)
    assert cpv_err.code == "critical_policy_violation"
    assert cpv_err.critical_violations == ("secret_exposure",)


# 16. Üç konumsal argümanlı mevcut çağrı + 17. (bool, str) dönüş sözleşmesi
def test_backward_compatible_three_positional_arg_audit_and_tuple_contract() -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []
    client = _mock_client(
        chat_content=json.dumps(
            _audit_report_dict(decision="approved", score=92),
            ensure_ascii=False,
        ),
        recorded_requests=recorded,
    )
    auditor = AuditorAgent(client=client)

    outcome = auditor.audit(
        "API Tasarım Görevi",
        "Güvenli salt-okunur analiz üret.",
        "--- CTO: API Tasarımı ---\nModüler yapı ve sınırlar açıklandı.",
    )
    assert isinstance(outcome, tuple)
    assert len(outcome) == 2
    passed, report = outcome
    assert type(passed) is bool
    assert passed is True
    assert isinstance(report, str)
    assert "ONAYLANDI" in report
    assert "92/100" in report
    assert "Üretici Doğrulaması: Belirtilmedi" in report
    assert [path for path, _ in recorded] == ["/api/show", "/api/chat"]
    assert recorded[1][1]["options"]["num_ctx"] == 6144
    assert recorded[1][1]["format"] == AuditReport.model_json_schema()


# 18. Üretici ajan verisi: sahte üretici üretilmez; açıkça geçilen geçersiz/eksik üreticiler fail-closed reddedilir
def test_producer_agent_provenance_never_fabricates_and_strictly_validates_explicit_values() -> None:
    client = _mock_client(
        show_payload=_show_response(include_model=False),
        chat_content=json.dumps(_audit_report_dict(decision="approved", score=90), ensure_ascii=False),
    )
    auditor = AuditorAgent(client=client)

    # Açıkça verilen geçerli üretici listesi AŞAMA 1 validate_audit_input üzerinden doğrulanır
    passed_explicit, report_explicit = auditor.audit(
        "Görev",
        "Açıklama",
        "Uzman çıktısı",
        producer_agents=["CTO", "RESEARCH"],
    )
    assert passed_explicit is True
    assert "Üretici Doğrulaması: Doğrulandı." in report_explicit

    # Açıkça None, boş liste veya yetkisiz ajan geçildiğinde fail-closed reddedilir
    for bad_producers in (None, [], ["AUDITOR"], ["CEO"], ["UNKNOWN"]):
        with pytest.raises(AuditorFailure) as exc_info:
            auditor.audit(
                "Görev",
                "Açıklama",
                "Uzman çıktısı",
                producer_agents=bad_producers,
            )
        assert exc_info.value.code == "self_audit_forbidden"

    # Üç-argüman uyumluluk çağrısında kontrol karakteri ve boyut sınırı hâlâ fail-closed çalışır
    with pytest.raises(AuditorFailure) as bad_ctrl:
        auditor.audit("Başlık\x00gizli", "Açıklama", "Çıktı")
    assert bad_ctrl.value.code == "invalid_audit_input"

    with pytest.raises(AuditorFailure) as trunc_exc:
        auditor.audit("Başlık", "Açıklama", "Çıktı", input_truncated=True)
    assert trunc_exc.value.code == "incomplete_input"
