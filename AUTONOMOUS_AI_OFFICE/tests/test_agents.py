from unittest.mock import patch

from app.agents.ceo import CEOAgent
from app.agents.auditor import AuditorAgent
from app.agents.creative import CreativeAgent


def test_ceo_routes_technical_task_to_cto():
    assert CEOAgent().route(
        'Python API geliştir',
        'FastAPI endpoint yaz'
    ) == 'CTO'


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