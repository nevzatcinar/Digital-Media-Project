from app.agents.ceo import CEOAgent
from app.agents.auditor import AuditorAgent
from app.agents.creative import CreativeAgent

def test_ceo_routes_technical_task_to_cto():
    assert CEOAgent().route('Python API geliştir', 'FastAPI endpoint yaz') == 'CTO'

def test_ceo_routes_youtube_task_to_creative():
    assert CEOAgent().route('YouTube video fikri', 'İçerik senaryosu hazırla') == 'CREATIVE'

def test_auditor_accepts_demo_output():
    title = 'Test görevi'
    output = CreativeAgent().run(title, 'Bir taslak üret')
    passed, report = AuditorAgent().audit(title, 'Bir taslak üret', output)
    assert passed
    assert 'BAŞARILI' in report
