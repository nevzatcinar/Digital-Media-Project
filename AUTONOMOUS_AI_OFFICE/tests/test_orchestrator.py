from contextlib import contextmanager
from threading import Event, Lock, Thread
from unittest.mock import patch
import pytest

from app import database
from app.config import settings
from app.models import TaskPlan
import app.orchestrator as orchestrator_module
from app.orchestrator import Orchestrator


def _creative_plan():
    return TaskPlan.model_validate(
        {
            'subtasks': [
                {
                    'key': 'creative',
                    'title': 'Creative subtask',
                    'description': 'Prepare the requested creative output.',
                    'agent': 'CREATIVE',
                    'priority': 50,
                    'depends_on': [],
                }
            ]
        }
    )


@pytest.fixture(autouse=True)
def _mock_ceo_planning_for_orchestrator_tests():
    """Keep orchestrator unit tests independent of a live Ollama process."""
    with patch('app.orchestrator.CEOAgent.create_plan', return_value=_creative_plan()):
        yield


def _new_office(monkeypatch, tmp_path):
    monkeypatch.setattr(
        settings,
        'database_path',
        str(tmp_path / 'test.db')
    )
    database.init_db()
    return Orchestrator()


def test_task_lifecycle_persists(tmp_path, monkeypatch):
    office = _new_office(monkeypatch, tmp_path)

    with patch(
        'app.orchestrator.CreativeAgent.run',
        return_value='YouTube için örnek video fikri.'
    ), patch(
        'app.orchestrator.AuditorAgent.audit',
        return_value=(True, 'Test denetimi: BAŞARILI')
    ):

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
    event_types = [event['event_type'] for event in item['events']]
    assert 'AUDIT_PASSED' in event_types


def test_claimed_task_status_is_visible_while_agent_runs(tmp_path, monkeypatch):
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )
    agent_started = Event()
    release_agent = Event()

    def blocked_agent(*_args, **_kwargs):
        agent_started.set()
        release_agent.wait(timeout=5)
        return 'Test çıktısı'

    with patch('app.orchestrator.CreativeAgent.run', side_effect=blocked_agent), patch(
        'app.orchestrator.AuditorAgent.audit',
        return_value=(True, 'Test denetimi: BAŞARILI')
    ):
        worker = Thread(target=office.run_task, args=(task_id,))
        worker.start()
        try:
            assert agent_started.wait(timeout=2), 'Agent did not start in time.'
            with database.connect() as conn:
                row = conn.execute(
                    'SELECT status FROM tasks WHERE id = ?',
                    (task_id,)
                ).fetchone()
            observed_status = row['status'] if row else None
        finally:
            release_agent.set()
            worker.join(timeout=5)

    assert not worker.is_alive(), 'Task worker did not finish after release.'
    assert observed_status == 'in_progress'


def test_other_task_writes_are_not_blocked_by_agent_execution(tmp_path, monkeypatch):
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )
    agent_started = Event()
    release_agent = Event()
    second_task_created = Event()
    writer_errors = []

    def blocked_agent(*_args, **_kwargs):
        agent_started.set()
        release_agent.wait(timeout=5)
        return 'Test çıktısı'

    def create_second_task():
        try:
            office.create_task('İkinci görev', 'Bağımsız bir görev oluştur')
        except Exception as exc:
            writer_errors.append(exc)
        finally:
            second_task_created.set()

    with patch('app.orchestrator.CreativeAgent.run', side_effect=blocked_agent), patch(
        'app.orchestrator.AuditorAgent.audit',
        return_value=(True, 'Test denetimi: BAŞARILI')
    ):
        worker = Thread(target=office.run_task, args=(task_id,))
        worker.start()
        writer = None
        try:
            assert agent_started.wait(timeout=2), 'Agent did not start in time.'
            writer = Thread(target=create_second_task)
            writer.start()
            write_completed_during_agent_run = second_task_created.wait(timeout=1)
        finally:
            release_agent.set()
            worker.join(timeout=5)
            if writer is not None:
                writer.join(timeout=5)

    assert not worker.is_alive(), 'Task worker did not finish after release.'
    assert writer is not None and not writer.is_alive(), 'Second task writer did not finish.'
    assert write_completed_during_agent_run
    assert not writer_errors


def test_same_task_cannot_be_run_twice_concurrently(tmp_path, monkeypatch):
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )
    first_agent_started = Event()
    release_first_agent = Event()
    second_run_finished = Event()
    invocation_count = 0

    def controlled_agent(*_args, **_kwargs):
        nonlocal invocation_count
        invocation_count += 1
        if invocation_count == 1:
            first_agent_started.set()
            release_first_agent.wait(timeout=5)
        return 'Test çıktısı'

    def second_run():
        try:
            office.run_task(task_id)
        finally:
            second_run_finished.set()

    with patch('app.orchestrator.CreativeAgent.run', side_effect=controlled_agent), patch(
        'app.orchestrator.AuditorAgent.audit',
        return_value=(True, 'Test denetimi: BAŞARILI')
    ) as auditor:
        first_worker = Thread(target=office.run_task, args=(task_id,))
        first_worker.start()
        second_worker = None
        try:
            assert first_agent_started.wait(timeout=2), 'First agent did not start in time.'
            second_worker = Thread(target=second_run)
            second_worker.start()
            second_run_finished_while_first_blocked = second_run_finished.wait(timeout=1)
        finally:
            release_first_agent.set()
            first_worker.join(timeout=5)
            if second_worker is not None:
                second_worker.join(timeout=5)

    assert not first_worker.is_alive(), 'First task worker did not finish after release.'
    assert second_worker is not None and not second_worker.is_alive(), (
        'Second task worker did not finish after release.'
    )
    assert second_run_finished_while_first_blocked
    assert invocation_count == 1
    assert auditor.call_count == 1
    office.ceo.create_plan.assert_called_once()


def test_no_sqlite_connection_is_open_during_agent_or_auditor_calls(tmp_path, monkeypatch):
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )
    open_connections = 0
    ceo_connection_counts = []
    agent_connection_counts = []
    auditor_connection_counts = []

    @contextmanager
    def tracked_connect():
        nonlocal open_connections
        with database.connect() as conn:
            open_connections += 1
            try:
                yield conn
            finally:
                open_connections -= 1

    def mock_ceo(*_args, **_kwargs):
        ceo_connection_counts.append(open_connections)
        return _creative_plan()

    def mock_agent(*_args, **_kwargs):
        agent_connection_counts.append(open_connections)
        return 'Test çıktısı'

    def mock_auditor(*_args, **_kwargs):
        auditor_connection_counts.append(open_connections)
        return True, 'Test denetimi: BAŞARILI'

    monkeypatch.setattr(orchestrator_module, 'connect', tracked_connect)
    with patch(
        'app.orchestrator.CEOAgent.create_plan',
        side_effect=mock_ceo,
    ), patch('app.orchestrator.CreativeAgent.run', side_effect=mock_agent), patch(
        'app.orchestrator.AuditorAgent.audit',
        side_effect=mock_auditor
    ):
        office.run_task(task_id)

    assert ceo_connection_counts == [0]
    assert agent_connection_counts == [0]
    assert auditor_connection_counts == [0]
    assert open_connections == 0


def test_failed_attempts_are_counted_once_and_respect_max_retries(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'max_retries', 1)
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )
    agent_calls = 0

    def fail_agent(*_args, **_kwargs):
        nonlocal agent_calls
        agent_calls += 1
        raise RuntimeError('Test failure')

    with patch('app.orchestrator.CreativeAgent.run', side_effect=fail_agent), patch(
        'app.orchestrator.AuditorAgent.audit'
    ) as auditor:
        office.run_task(task_id)
        office.run_task(task_id)
        office.run_task(task_id)

    item = office.get_task(task_id)
    failed_events = [
        event
        for event in item['events']
        if event['event_type'] == 'TASK_FAILED'
    ]

    assert agent_calls == 2
    assert len(failed_events) == 2
    assert item['task']['status'] == 'failed'
    assert auditor.call_count == 0


def test_concurrent_failed_retries_cannot_share_the_same_retry_right(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'max_retries', 1)
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )
    retry_agent_started = Event()
    release_retry_agent = Event()
    second_retry_finished = Event()
    agent_calls = 0
    agent_calls_lock = Lock()

    def controlled_agent(*_args, **_kwargs):
        nonlocal agent_calls
        with agent_calls_lock:
            agent_calls += 1
            this_call = agent_calls
        if this_call == 1:
            raise RuntimeError('Initial attempt failed')
        if this_call == 2:
            retry_agent_started.set()
            release_retry_agent.wait(timeout=5)
        return 'Retry output'

    def second_retry():
        try:
            office.run_task(task_id)
        finally:
            second_retry_finished.set()

    with patch('app.orchestrator.CreativeAgent.run', side_effect=controlled_agent), patch(
        'app.orchestrator.AuditorAgent.audit',
        return_value=(True, 'Test denetimi: BAŞARILI')
    ) as auditor:
        office.run_task(task_id)

        first_retry_worker = Thread(target=office.run_task, args=(task_id,))
        first_retry_worker.start()
        second_retry_worker = None
        try:
            assert retry_agent_started.wait(timeout=2), 'First retry agent did not start.'
            second_retry_worker = Thread(target=second_retry)
            second_retry_worker.start()
            second_retry_finished_while_first_blocked = second_retry_finished.wait(timeout=1)
        finally:
            release_retry_agent.set()
            first_retry_worker.join(timeout=5)
            if second_retry_worker is not None:
                second_retry_worker.join(timeout=5)

    item = office.get_task(task_id)
    failed_events = [
        event
        for event in item['events']
        if event['event_type'] == 'TASK_FAILED'
    ]

    assert not first_retry_worker.is_alive()
    assert second_retry_worker is not None and not second_retry_worker.is_alive()
    assert second_retry_finished_while_first_blocked
    assert agent_calls == 2
    assert auditor.call_count == 1
    assert len(failed_events) == 1
    assert item['task']['status'] == 'completed'


def test_failed_status_and_task_failed_event_commit_as_a_pair(tmp_path, monkeypatch):
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )

    with patch(
        'app.orchestrator.CreativeAgent.run',
        side_effect=RuntimeError('Test failure')
    ), patch('app.orchestrator.AuditorAgent.audit') as auditor:
        office.run_task(task_id)

    item = office.get_task(task_id)
    failed_events = [
        event
        for event in item['events']
        if event['event_type'] == 'TASK_FAILED'
    ]

    assert item['task']['status'] == 'failed'
    assert len(failed_events) == 1
    auditor.assert_not_called()


def test_failed_status_is_not_committed_without_its_failure_event(tmp_path, monkeypatch):
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )

    with database.connect() as conn:
        conn.execute(
            """
            CREATE TRIGGER reject_task_failed_event
            BEFORE INSERT ON events
            WHEN NEW.event_type = 'TASK_FAILED'
            BEGIN
                SELECT RAISE(ABORT, 'simulated failure event write error');
            END;
            """
        )

    with patch(
        'app.orchestrator.CreativeAgent.run',
        side_effect=RuntimeError('Test failure')
    ):
        try:
            office.run_task(task_id)
        except Exception:
            pass

    item = office.get_task(task_id)
    failed_events = [
        event
        for event in item['events']
        if event['event_type'] == 'TASK_FAILED'
    ]

    assert (item['task']['status'] == 'failed') == bool(failed_events)


def test_completed_status_is_not_committed_without_its_audit_event(tmp_path, monkeypatch):
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )

    with database.connect() as conn:
        conn.execute(
            """
            CREATE TRIGGER reject_audit_passed_event
            BEFORE INSERT ON events
            WHEN NEW.event_type = 'AUDIT_PASSED'
            BEGIN
                SELECT RAISE(ABORT, 'simulated audit event write error');
            END;
            """
        )

    with patch(
        'app.orchestrator.CreativeAgent.run',
        return_value='Test output'
    ), patch(
        'app.orchestrator.AuditorAgent.audit',
        return_value=(True, 'Test audit passed')
    ) as auditor:
        try:
            office.run_task(task_id)
        except Exception:
            # A database error while persisting the audit event may propagate.
            pass

    item = office.get_task(task_id)
    audit_events = [
        event
        for event in item['events']
        if event['event_type'] == 'AUDIT_PASSED'
    ]

    assert (item['task']['status'] == 'completed') == bool(audit_events)
    auditor.assert_called_once()


def test_retry_claim_clears_previous_attempt_outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'max_retries', 1)
    office = _new_office(monkeypatch, tmp_path)
    task_id = office.create_task(
        'YouTube içerik fikri',
        'Bir video fikri taslağı oluştur'
    )

    with database.connect() as conn:
        conn.execute(
            """
            UPDATE tasks
            SET status = 'failed', assigned_agent = ?, result = ?, audit_result = ?
            WHERE id = ?
            """,
            ('OLD_AGENT', 'Old result', 'Old audit result', task_id)
        )
        conn.execute(
            """
            INSERT INTO events
            (task_id, agent, event_type, message, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                task_id,
                'SYSTEM',
                'TASK_FAILED',
                'Previous attempt failed',
                '2026-01-01T00:00:00+00:00'
            )
        )

    ceo_started = Event()
    release_ceo = Event()

    def blocked_ceo(*_args, **_kwargs):
        ceo_started.set()
        release_ceo.wait(timeout=5)
        return _creative_plan()

    with patch('app.orchestrator.CEOAgent.create_plan', side_effect=blocked_ceo), patch(
        'app.orchestrator.CreativeAgent.run',
        return_value='Retry output'
    ), patch(
        'app.orchestrator.AuditorAgent.audit',
        return_value=(True, 'Test audit passed')
    ):
        worker = Thread(target=office.run_task, args=(task_id,))
        worker.start()
        try:
            assert ceo_started.wait(timeout=2), 'CEO planning did not start.'
            with database.connect() as conn:
                row = conn.execute(
                    """
                    SELECT status, assigned_agent, result, audit_result
                    FROM tasks
                    WHERE id = ?
                    """,
                    (task_id,)
                ).fetchone()
            claimed_state = dict(row) if row else None
        finally:
            release_ceo.set()
            worker.join(timeout=5)

    assert not worker.is_alive(), 'Retry worker did not finish after release.'
    assert claimed_state == {
        'status': 'in_progress',
        'assigned_agent': None,
        'result': None,
        'audit_result': None,
    }
