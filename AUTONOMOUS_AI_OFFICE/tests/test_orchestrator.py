from unittest.mock import patch

from app import database
from app.config import settings
from app.orchestrator import Orchestrator


def test_task_lifecycle_persists(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings,
        'database_path',
        str(tmp_path / 'test.db')
    )

    database.init_db()

    with patch(
        'app.orchestrator.CreativeAgent.run',
        return_value='YouTube için örnek video fikri.'
    ), patch(
        'app.orchestrator.AuditorAgent.audit',
        return_value=(True, 'Test denetimi: BAŞARILI')
    ):

        office = Orchestrator()

        task_id = office.create_task(
            'YouTube içerik fikri',
            'Bir video fikri taslağı oluştur'
        )

        office.run_task(task_id)

    item = office.get_task(task_id)

    assert item is not None
    assert item['task']['status'] == 'completed'
    assert item['task']['assigned_agent'] == 'CREATIVE'
    assert len(item['events']) >= 4