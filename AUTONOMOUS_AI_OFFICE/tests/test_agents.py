from unittest.mock import Mock, patch

import pytest

from app.agents.ceo import CEOAgent
from app.agents.auditor import AuditorAgent, AuditorDecisionError
from app.agents.creative import CreativeAgent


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
    approved_report = (
        'Görev gereksinimleri karşılandı.\n'
        'KARAR: ONAYLANDI'
    )

    with patch(
        'app.agents.auditor.ollama_client.generate',
        return_value=approved_report
    ):

        passed, report = AuditorAgent().audit(
            'Test görevi',
            'Bir taslak üret',
            'Test görevi için örnek yaratıcı çıktı.'
        )

    assert passed
    assert 'KARAR: ONAYLANDI' in report


def test_auditor_returns_review_for_exact_final_review_decision():
    report = 'Kapsamda eksikler var.\nKARAR: REVİZYON GEREKLİ'
    with patch('app.agents.auditor.ollama_client.generate', return_value=report):
        passed, saved_report = AuditorAgent().audit('Görev', 'Açıklama', 'Çıktı')

    assert not passed
    assert saved_report == report


@patch(
    'app.agents.auditor.ollama_client.generate',
    return_value='KARAR: ONAYLANDI\nAncak doğrulama yapılamadı.',
)
def test_auditor_rejects_approval_marker_that_is_not_the_final_line(_generate):
    with pytest.raises(AuditorDecisionError):
        AuditorAgent().audit('Görev', 'Açıklama', 'Çıktı')


@patch(
    'app.agents.auditor.ollama_client.generate',
    return_value='KARAR: ONAYLANDI\nKARAR: REVİZYON GEREKLİ',
)
def test_auditor_rejects_conflicting_decisions(_generate):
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
    with patch('app.agents.auditor.ollama_client.generate', return_value=report):
        with pytest.raises(AuditorDecisionError):
            AuditorAgent().audit('Task', 'Description', 'Result')


def test_auditor_accepts_lowercase_approval_with_whitespace():
    report = '  karar: onaylandi  '
    with patch('app.agents.auditor.ollama_client.generate', return_value=report):
        passed, saved_report = AuditorAgent().audit('Task', 'Description', 'Result')

    assert passed
    assert saved_report == report


def test_auditor_accepts_mixed_case_revision_with_whitespace():
    revision = 'KARAR: REV\u0130ZYON GEREKL\u0130'
    report = '  karar: ' + revision.split(': ', 1)[1] + '  '
    with patch('app.agents.auditor.ollama_client.generate', return_value=report):
        passed, saved_report = AuditorAgent().audit('Task', 'Description', 'Result')

    assert not passed
    assert saved_report == report


def test_auditor_accepts_lowercase_turkish_revision_with_whitespace():
    revision = 'KARAR: REV\u0130ZYON GEREKL\u0130'
    report = '  ' + revision.lower() + '  '
    with patch('app.agents.auditor.ollama_client.generate', return_value=report):
        passed, saved_report = AuditorAgent().audit('Task', 'Description', 'Result')

    assert not passed
    assert saved_report == report
