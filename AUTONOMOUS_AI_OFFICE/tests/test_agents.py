import json
from unittest.mock import Mock, patch

import httpx
import pytest

from app.agents.ceo import CEOAgent
from app.agents.auditor import AuditorAgent, AuditorDecisionError
from app.agents.creative import CreativeAgent
from app.llm.ollama_client import OllamaClient


def _mock_auditor_client(chat_content: object) -> OllamaClient:
    """Offline OllamaClient mock returning standard /api/show metadata and controlled /api/chat content."""
    show_bytes = json.dumps(
        {
            "details": {"family": "qwen2", "format": "gguf"},
            "model_info": {
                "general.architecture": "qwen2",
                "qwen2.context_length": 32768,
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(len(show_bytes)),
                },
                stream=httpx.ByteStream(show_bytes),
            )
        chat_bytes = json.dumps(
            {"message": {"role": "assistant", "content": chat_content}},
            ensure_ascii=False,
        ).encode("utf-8")
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(chat_bytes)),
            },
            stream=httpx.ByteStream(chat_bytes),
        )

    client = OllamaClient(transport_factory=lambda: httpx.MockTransport(handler))
    client.model = "qwen2.5:3b"
    return client


def _structured_audit_json(
    *,
    decision: str = "approved",
    score: int = 90,
    summary: str = "Görev gereksinimleri karşılandı.",
    issues: list[str] | None = None,
    recommended_actions: list[str] | None = None,
) -> str:
    return json.dumps(
        {
            "decision": decision,
            "score": score,
            "summary": summary,
            "issues": [] if issues is None else issues,
            "security_and_feasibility_notes": ["Temel kontroller tamamlandı."],
            "recommended_actions": [] if recommended_actions is None else recommended_actions,
            "critical_violations": [],
        },
        ensure_ascii=False,
    )


@patch(
    'app.agents.ceo.ollama_client.generate',
    new=Mock(return_value='{"subtasks":[{"key":"technical","title":"Implement API","description":"Prepare a FastAPI endpoint.","agent":"CTO","priority":50,"depends_on":[]}]}'),
)
def test_ceo_routes_technical_task_to_cto():
    assert CEOAgent().route(
        'Python API geliştir',
        'FastAPI endpoint yaz'
    ) == 'CTO'


@patch(
    'app.agents.ceo.ollama_client.generate',
    new=Mock(return_value='{"subtasks":[{"key":"creative","title":"Prepare video concept","description":"Draft a scenario.","agent":"CREATIVE","priority":50,"depends_on":[]}]}'),
)
def test_ceo_routes_youtube_task_to_creative():
    assert CEOAgent().route(
        'YouTube video fikri',
        'İçerik senaryosu hazırla'
    ) == 'CREATIVE'


def test_creative_agent_uses_mocked_llm():
    expected_output = 'Test görevi için örnek yaratıcı çıktı.'

    with patch(
        'app.agents.creative.ollama_client.generate',
        return_value=expected_output
    ) as mocked_generate:

        output = CreativeAgent().run(
            'Test görevi',
            'Bir taslak üret'
        )

    assert output == expected_output
    mocked_generate.assert_called_once()


def test_auditor_accepts_approved_output():
    approved_json = _structured_audit_json(
        decision="approved",
        score=90,
        summary="Görev gereksinimleri karşılandı.",
    )

    with patch(
        'app.agents.auditor.ollama_client',
        _mock_auditor_client(approved_json),
    ):
        passed, report = AuditorAgent().audit(
            'Test görevi',
            'Bir taslak üret',
            'Test görevi için örnek yaratıcı çıktı.'
        )

    assert passed is True
    assert 'KARAR: ONAYLANDI' in report
    assert 'Görev gereksinimleri karşılandı.' in report


def test_auditor_returns_review_for_exact_final_review_decision():
    revision_json = _structured_audit_json(
        decision="revision_required",
        score=65,
        summary="Kapsamda eksikler var.",
        issues=["Eksik bölümler tamamlanmalı."],
        recommended_actions=["İlgili gereksinimleri çıktıya ekle."],
    )
    with patch(
        'app.agents.auditor.ollama_client',
        _mock_auditor_client(revision_json),
    ):
        passed, saved_report = AuditorAgent().audit('Görev', 'Açıklama', 'Çıktı')

    assert passed is False
    assert 'KARAR: REVİZYON GEREKLİ' in saved_report
    assert 'Kapsamda eksikler var.' in saved_report


def test_auditor_rejects_approval_marker_that_is_not_the_final_line():
    with patch(
        'app.agents.auditor.ollama_client',
        _mock_auditor_client('KARAR: ONAYLANDI\nAncak doğrulama yapılamadı.'),
    ):
        with pytest.raises(AuditorDecisionError):
            AuditorAgent().audit('Görev', 'Açıklama', 'Çıktı')


def test_auditor_rejects_conflicting_decisions():
    with patch(
        'app.agents.auditor.ollama_client',
        _mock_auditor_client('KARAR: ONAYLANDI\nKARAR: REVİZYON GEREKLİ'),
    ):
        with pytest.raises(AuditorDecisionError):
            AuditorAgent().audit('Görev', 'Açıklama', 'Çıktı')


@pytest.mark.parametrize(
    'report',
    [
        '',
        'The report contains no decision.',
        'KARAR: ONAYLANDI\nKARAR: ONAYLANDI',
        'KARAR: NEEDS REVISION',
        'KARAR: REJECTED',
        None,
        {'decision': 'KARAR: ONAYLANDI'},
        'KARAR: ONAYLANDI\nAdditional text after the decision.',
    ],
)
def test_auditor_rejects_missing_ambiguous_or_malformed_decisions(report):
    with patch(
        'app.agents.auditor.ollama_client',
        _mock_auditor_client(report),
    ):
        with pytest.raises(AuditorDecisionError):
            AuditorAgent().audit('Task', 'Description', 'Result')


def test_auditor_accepts_lowercase_approval_with_whitespace():
    approved_json = '  ' + _structured_audit_json(
        decision="approved",
        score=85,
        summary="çıktı onaylandı.",
    ) + '  '
    with patch(
        'app.agents.auditor.ollama_client',
        _mock_auditor_client(approved_json),
    ):
        passed, saved_report = AuditorAgent().audit('Task', 'Description', 'Result')

    assert passed is True
    assert 'KARAR: ONAYLANDI' in saved_report
    assert 'çıktı onaylandı.' in saved_report


def test_auditor_accepts_mixed_case_revision_with_whitespace():
    revision_json = '  ' + _structured_audit_json(
        decision="revision_required",
        score=60,
        summary="REV\u0130ZYON GEREKL\u0130: kapsam eksik.",
        issues=["İçerik eksikleri giderilmeli."],
        recommended_actions=["Bölümleri genişlet."],
    ) + '  '
    with patch(
        'app.agents.auditor.ollama_client',
        _mock_auditor_client(revision_json),
    ):
        passed, saved_report = AuditorAgent().audit('Task', 'Description', 'Result')

    assert passed is False
    assert 'KARAR: REV\u0130ZYON GEREKL\u0130' in saved_report
    assert 'REV\u0130ZYON GEREKL\u0130: kapsam eksik.' in saved_report


def test_auditor_accepts_lowercase_turkish_revision_with_whitespace():
    revision_json = '  ' + _structured_audit_json(
        decision="revision_required",
        score=55,
        summary="revizyon gerekli: ayrıntılar yetersiz.",
        issues=["Türkçe teknik doğrulama eksik."],
        recommended_actions=["Teknik detayları ekle."],
    ) + '  '
    with patch(
        'app.agents.auditor.ollama_client',
        _mock_auditor_client(revision_json),
    ):
        passed, saved_report = AuditorAgent().audit('Task', 'Description', 'Result')

    assert passed is False
    assert 'KARAR: REV\u0130ZYON GEREKL\u0130' in saved_report
    assert 'revizyon gerekli: ayrıntılar yetersiz.' in saved_report
