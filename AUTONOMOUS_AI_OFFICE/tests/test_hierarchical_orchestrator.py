from __future__ import annotations

from threading import Barrier, Event, Thread, current_thread
from unittest.mock import Mock, patch

import pytest

from app import database
from app.config import settings
from app.models import TaskPlan
from app.orchestrator import Orchestrator


def _plan(*items: dict) -> TaskPlan:
    return TaskPlan.model_validate({"subtasks": list(items)})


def _subtask(
    key: str,
    agent: str,
    priority: int,
    depends_on: list[str] | None = None,
) -> dict:
    return {
        "key": key,
        "title": f"{key} title",
        "description": f"Complete {key} work.",
        "agent": agent,
        "priority": priority,
        "depends_on": depends_on or [],
    }


def _office(tmp_path, monkeypatch) -> tuple[Orchestrator, str]:
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "hierarchy.sqlite3"))
    monkeypatch.setattr(settings, "max_retries", 1)
    database.init_db()
    office = Orchestrator()
    root_task_id = office.create_task("Root work", "Execute the validated plan.")
    return office, root_task_id


def _rows(office: Orchestrator, root_task_id: str) -> list[dict]:
    with database.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT id, title, assigned_agent, status, result, ordinal, priority "
                "FROM tasks WHERE parent_task_id = ? ORDER BY ordinal",
                (root_task_id,),
            ).fetchall()
        ]


def test_run_task_executes_plan_then_audits_and_does_not_repeat_completed_root(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(
        _subtask("research", "RESEARCH", 50),
        _subtask("draft", "CREATIVE", 50, ["research"]),
    )
    office.ceo.create_plan = Mock(return_value=plan)
    calls: list[str] = []
    office.agents["RESEARCH"].run = Mock(
        side_effect=lambda title, _description: calls.append(title) or "Research result"
    )
    office.agents["CREATIVE"].run = Mock(
        side_effect=lambda title, _description: calls.append(title) or "Draft result"
    )
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    office.run_task(root_task_id)
    office.run_task(root_task_id)

    assert calls == ["research title", "draft title"]
    office.ceo.create_plan.assert_called_once()
    office.auditor.audit.assert_called_once()
    root = office.get_task(root_task_id)["task"]
    assert root["status"] == "completed"
    assert root["assigned_agent"] == "RESEARCH, CREATIVE"
    assert "Research result" in root["result"]
    assert "Draft result" in root["result"]
    assert [row["status"] for row in _rows(office, root_task_id)] == [
        "completed",
        "completed",
    ]
    with database.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM task_plans WHERE task_id = ?", (root_task_id,)
        ).fetchone()[0] == 1


def test_execution_obeys_dependencies_then_priority_and_ordinal(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(
        _subtask("base", "RESEARCH", 40),
        _subtask("dependent", "CTO", 100, ["base"]),
        _subtask("first_ready", "CREATIVE", 75),
        _subtask("second_ready", "CREATIVE", 75),
    )
    office.ceo.create_plan = Mock(return_value=plan)
    calls: list[str] = []
    office.agents["RESEARCH"].run = Mock(
        side_effect=lambda title, _description: calls.append(title) or "Base output"
    )
    office.agents["CTO"].run = Mock(
        side_effect=lambda title, description: calls.append(title) or description
    )
    office.agents["CREATIVE"].run = Mock(
        side_effect=lambda title, _description: calls.append(title) or title
    )
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    office.run_task(root_task_id)

    assert calls == [
        "first_ready title",
        "second_ready title",
        "base title",
        "dependent title",
    ]
    dependent_description = office.agents["CTO"].run.call_args.args[1]
    assert "Base output" in dependent_description


def test_failed_dependency_blocks_downstream_but_independent_branch_runs(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(
        _subtask("failed", "CTO", 90),
        _subtask("downstream", "RESEARCH", 100, ["failed"]),
        _subtask("independent", "CREATIVE", 80),
    )
    office.ceo.create_plan = Mock(return_value=plan)
    office.agents["CTO"].run = Mock(side_effect=RuntimeError("model failure"))
    office.agents["RESEARCH"].run = Mock(return_value="should not run")
    office.agents["CREATIVE"].run = Mock(return_value="independent result")
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    office.run_task(root_task_id)

    states = {row["title"]: row["status"] for row in _rows(office, root_task_id)}
    assert states == {
        "failed title": "failed",
        "downstream title": "blocked",
        "independent title": "completed",
    }
    downstream_id = next(
        row["id"]
        for row in _rows_with_ids(root_task_id)
        if row["title"] == "downstream title"
    )
    assert any(
        event["event_type"] == "TASK_BLOCKED"
        for event in office.get_task(downstream_id)["events"]
    )
    office.agents["RESEARCH"].run.assert_not_called()
    office.agents["CREATIVE"].run.assert_called_once()
    office.auditor.audit.assert_not_called()
    assert office.get_task(root_task_id)["task"]["status"] == "failed"


def test_retry_reuses_plan_ids_skips_completed_and_unblocks_after_dependency_success(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(
        _subtask("prerequisite", "CTO", 90),
        _subtask("dependent", "RESEARCH", 100, ["prerequisite"]),
        _subtask("independent", "CREATIVE", 80),
    )
    office.ceo.create_plan = Mock(return_value=plan)
    prerequisite_calls = 0

    def run_prerequisite(_title, _description):
        nonlocal prerequisite_calls
        prerequisite_calls += 1
        if prerequisite_calls == 1:
            raise RuntimeError("first attempt failed")
        return "Prerequisite result"

    office.agents["CTO"].run = Mock(side_effect=run_prerequisite)
    office.agents["RESEARCH"].run = Mock(return_value="Dependent result")
    office.agents["CREATIVE"].run = Mock(return_value="Independent result")
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    office.run_task(root_task_id)
    first_mapping = {
        row["title"].split()[0]: row["id"] for row in _rows_with_ids(root_task_id)
    }

    office.run_task(root_task_id)

    second_mapping = {
        row["title"].split()[0]: row["id"] for row in _rows_with_ids(root_task_id)
    }
    assert first_mapping == second_mapping
    assert prerequisite_calls == 2
    office.agents["CREATIVE"].run.assert_called_once()
    office.agents["RESEARCH"].run.assert_called_once()
    office.ceo.create_plan.assert_called_once()
    office.auditor.audit.assert_called_once()
    assert office.get_task(root_task_id)["task"]["status"] == "completed"
    assert {row["status"] for row in _rows(office, root_task_id)} == {"completed"}


def _rows_with_ids(root_task_id: str) -> list[dict]:
    with database.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT id, title FROM tasks WHERE parent_task_id = ? ORDER BY ordinal",
                (root_task_id,),
            ).fetchall()
        ]


def test_invalid_plan_fails_root_without_creating_or_running_children(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    invalid_plan = _plan(_subtask("bad", "RESEARCH", 50))
    invalid_plan.subtasks[0].agent = "CEO"
    office.ceo.create_plan = Mock(return_value=invalid_plan)
    for agent in office.agents.values():
        agent.run = Mock(return_value="must not run")
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    office.run_task(root_task_id)

    assert _rows(office, root_task_id) == []
    assert office.get_task(root_task_id)["task"]["status"] == "failed"
    for agent in office.agents.values():
        agent.run.assert_not_called()
    office.auditor.audit.assert_not_called()


def test_saved_plan_is_reused_and_completed_subtasks_are_never_reexecuted(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(
        _subtask("one", "RESEARCH", 60),
        _subtask("two", "CREATIVE", 50),
    )
    office.ceo.create_plan = Mock(return_value=plan)
    office.agents["RESEARCH"].run = Mock(return_value="one result")
    office.agents["CREATIVE"].run = Mock(return_value="two result")
    office.auditor.audit = Mock(side_effect=RuntimeError("temporary audit failure"))

    office.run_task(root_task_id)
    assert office.get_task(root_task_id)["task"]["status"] == "failed"
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    office.run_task(root_task_id)

    office.ceo.create_plan.assert_called_once()
    office.agents["RESEARCH"].run.assert_called_once()
    office.agents["CREATIVE"].run.assert_called_once()
    office.auditor.audit.assert_called_once()
    assert office.get_task(root_task_id)["task"]["status"] == "completed"


def test_auditor_review_keeps_root_in_review_after_all_children_complete(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("one", "CTO", 1)))
    office.agents["CTO"].run = Mock(return_value="child output")
    office.auditor.audit = Mock(return_value=(False, "KARAR: REVİZYON GEREKLİ"))

    office.run_task(root_task_id)

    assert office.get_task(root_task_id)["task"]["status"] == "review"
    assert _rows(office, root_task_id)[0]["status"] == "completed"
    office.auditor.audit.assert_called_once()


def test_child_claim_is_atomic_under_concurrent_calls(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(_subtask("one", "CTO", 1))
    with database.connect() as conn:
        conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = ?", (root_task_id,))
    child_ids = office.persist_plan(root_task_id, plan)
    barrier = Barrier(3)
    outcomes: list[bool] = []

    def claim() -> None:
        barrier.wait()
        outcomes.append(office._claim_subtask(root_task_id, child_ids["one"], "CTO"))

    workers = [Thread(target=claim) for _ in range(2)]
    for worker in workers:
        worker.start()
    barrier.wait()
    for worker in workers:
        worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert sorted(outcomes) == [False, True]
    child = _rows(office, root_task_id)[0]
    assert child["status"] == "in_progress"
    events = office.get_task(child_ids["one"])["events"]
    assert sum(event["event_type"] == "AGENT_STARTED" for event in events) == 1


def test_bridge_failed_root_is_not_replanned_by_normal_orchestrator(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    assert office.claim_bridge_task(root_task_id)
    assert office.record_bridge_result(root_task_id, "failed", "safe failure", "codex_failed")
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("one", "CTO", 1)))
    office.agents["CTO"].run = Mock(return_value="must not run")

    office.run_task(root_task_id)

    office.ceo.create_plan.assert_not_called()
    office.agents["CTO"].run.assert_not_called()
    assert office.get_task(root_task_id)["task"]["status"] == "failed"


def test_concurrent_root_runs_claim_once_and_create_one_plan(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(_subtask('only', 'CTO', 50))
    barrier = Barrier(3)
    plan_started = Event()
    release_plan = Event()
    non_owner_finished = Event()
    plan_owner = []

    def blocked_plan(*_args):
        plan_owner.append(current_thread())
        plan_started.set()
        assert release_plan.wait(timeout=5)
        return plan

    office.ceo.create_plan = Mock(side_effect=blocked_plan)
    office.agents['CTO'].run = Mock(return_value='child result')
    office.auditor.audit = Mock(return_value=(True, 'KARAR: ONAYLANDI'))

    def run_worker():
        barrier.wait()
        try:
            office.run_task(root_task_id)
        finally:
            if plan_owner and current_thread() is not plan_owner[0]:
                non_owner_finished.set()

    workers = [Thread(target=run_worker), Thread(target=run_worker)]
    for worker in workers:
        worker.start()
    barrier.wait()
    try:
        assert plan_started.wait(timeout=3)
        assert non_owner_finished.wait(timeout=3)
    finally:
        release_plan.set()
        for worker in workers:
            worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    office.ceo.create_plan.assert_called_once()
    office.agents['CTO'].run.assert_called_once()
    office.auditor.audit.assert_called_once()
    assert office.get_task(root_task_id)['task']['status'] == 'completed'
    root_events = office.get_task(root_task_id)['events']
    assert sum(event['event_type'] == 'TASK_CLAIMED' for event in root_events) == 1
    with database.connect() as conn:
        assert conn.execute(
            'SELECT COUNT(*) FROM task_plans WHERE task_id = ?', (root_task_id,)
        ).fetchone()[0] == 1
        assert conn.execute(
            'SELECT COUNT(*) FROM tasks WHERE parent_task_id = ?', (root_task_id,)
        ).fetchone()[0] == 1


def test_root_retry_limit_one_allows_one_retry_then_blocks_ceo(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(side_effect=RuntimeError('planning unavailable'))

    office.run_task(root_task_id)
    office.run_task(root_task_id)
    office.run_task(root_task_id)

    item = office.get_task(root_task_id)
    assert item['task']['status'] == 'failed'
    assert office.ceo.create_plan.call_count == 2
    assert sum(event['event_type'] == 'TASK_CLAIMED' for event in item['events']) == 2
    assert sum(event['event_type'] == 'TASK_FAILED' for event in item['events']) == 2
    assert _rows(office, root_task_id) == []


def test_child_retry_limit_preserves_completed_results_plan_and_ids(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(
        _subtask('preserved', 'CREATIVE', 100),
        _subtask('retryable', 'CTO', 50),
    )
    office.ceo.create_plan = Mock(return_value=plan)
    office.agents['CREATIVE'].run = Mock(return_value='completed output survives')
    office.agents['CTO'].run = Mock(side_effect=RuntimeError('child failure'))
    office.auditor.audit = Mock(return_value=(True, 'KARAR: ONAYLANDI'))

    office.run_task(root_task_id)
    with database.connect() as conn:
        first_plan = conn.execute(
            'SELECT plan_json FROM task_plans WHERE task_id = ?', (root_task_id,)
        ).fetchone()['plan_json']
    first_children = {row['title']: row['id'] for row in _rows_with_ids(root_task_id)}

    office.run_task(root_task_id)
    office.run_task(root_task_id)

    with database.connect() as conn:
        saved_plan = conn.execute(
            'SELECT plan_json FROM task_plans WHERE task_id = ?', (root_task_id,)
        ).fetchone()['plan_json']
    final_children = {row['title']: row['id'] for row in _rows_with_ids(root_task_id)}
    child_rows = {row['title']: row for row in _rows(office, root_task_id)}
    item = office.get_task(root_task_id)

    assert office.ceo.create_plan.call_count == 1
    assert office.agents['CREATIVE'].run.call_count == 1
    assert office.agents['CTO'].run.call_count == 2
    office.auditor.audit.assert_not_called()
    assert first_plan == saved_plan
    assert first_children == final_children
    assert child_rows['preserved title']['status'] == 'completed'
    assert child_rows['preserved title']['result'] == 'completed output survives'
    assert child_rows['retryable title']['status'] == 'failed'
    assert item['task']['status'] == 'failed'
    assert sum(event['event_type'] == 'TASK_FAILED' for event in item['events']) == 2
    retryable_id = final_children['retryable title']
    retryable_events = office.get_task(retryable_id)['events']
    assert sum(event['event_type'] == 'TASK_FAILED' for event in retryable_events) == 2


def test_invalid_auditor_decision_fails_root_and_retry_only_reaudits(tmp_path, monkeypatch):
    import json
    import httpx
    from app.agents.auditor import AuditorAgent
    from app.llm.ollama_client import OllamaClient

    office, root_task_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask('only', 'CTO', 50)))
    office.agents['CTO'].run = Mock(return_value='stable child result')

    show_bytes = json.dumps(
        {
            'details': {'family': 'qwen2', 'format': 'gguf'},
            'model_info': {
                'general.architecture': 'qwen2',
                'qwen2.context_length': 32768,
            },
        },
        ensure_ascii=False,
    ).encode('utf-8')
    valid_audit_json = json.dumps(
        {
            'decision': 'approved',
            'score': 90,
            'summary': 'Denetim başarıyla tamamlandı.',
            'issues': [],
            'security_and_feasibility_notes': ['Kriterler sağlandı.'],
            'recommended_actions': [],
            'critical_violations': [],
        },
        ensure_ascii=False,
    )
    chat_responses = iter(['{"decision": "approved"} trailing text', valid_audit_json])
    chat_call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal chat_call_count
        if request.url.path == '/api/show':
            return httpx.Response(
                200,
                headers={
                    'Content-Type': 'application/json',
                    'Content-Length': str(len(show_bytes)),
                },
                stream=httpx.ByteStream(show_bytes),
            )
        chat_call_count += 1
        chat_bytes = json.dumps(
            {'message': {'role': 'assistant', 'content': next(chat_responses)}},
            ensure_ascii=False,
        ).encode('utf-8')
        return httpx.Response(
            200,
            headers={
                'Content-Type': 'application/json',
                'Content-Length': str(len(chat_bytes)),
            },
            stream=httpx.ByteStream(chat_bytes),
        )

    client = OllamaClient(transport_factory=lambda: httpx.MockTransport(handler))
    client.model = 'qwen2.5:3b'
    office.auditor = AuditorAgent(client=client)

    office.run_task(root_task_id)
    child_before_retry = _rows(office, root_task_id)[0]
    office.run_task(root_task_id)

    child_after_retry = _rows(office, root_task_id)[0]
    assert office.get_task(root_task_id)['task']['status'] == 'completed'
    assert office.agents['CTO'].run.call_count == 1
    office.ceo.create_plan.assert_called_once()
    assert chat_call_count == 2
    assert child_before_retry['id'] == child_after_retry['id']
    assert child_before_retry['status'] == child_after_retry['status'] == 'completed'
    assert child_before_retry['result'] == child_after_retry['result'] == 'stable child result'
    assert sum(
        event['event_type'] == 'TASK_FAILED'
        for event in office.get_task(root_task_id)['events']
    ) == 1


@pytest.mark.parametrize('tamper', ['missing', 'cross_root'])
def test_persisted_dependency_mismatch_stops_retry_and_preserves_completed_child(
    tmp_path, monkeypatch, tamper
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan(
        _subtask('completed', 'CREATIVE', 100),
        _subtask('prerequisite', 'CTO', 80),
        _subtask('downstream', 'RESEARCH', 70, ['prerequisite']),
    )
    office.ceo.create_plan = Mock(return_value=plan)
    office.agents['CREATIVE'].run = Mock(return_value='preserved result')
    office.agents['CTO'].run = Mock(side_effect=RuntimeError('prerequisite failure'))
    office.agents['RESEARCH'].run = Mock(return_value='must not run')
    office.auditor.audit = Mock(return_value=(True, 'KARAR: ONAYLANDI'))

    office.run_task(root_task_id)
    children = {row['title']: row['id'] for row in _rows_with_ids(root_task_id)}
    other_root_id = office.create_task('Other root', 'Separate root.')
    with database.connect() as conn:
        conn.execute(
            'DELETE FROM task_dependencies WHERE task_id = ? AND depends_on_task_id = ?',
            (children['downstream title'], children['prerequisite title']),
        )
        if tamper == 'cross_root':
            conn.execute(
                'INSERT INTO task_dependencies (task_id, depends_on_task_id, created_at) '
                'VALUES (?, ?, ?)',
                (children['downstream title'], other_root_id, 'test'),
            )

    office.run_task(root_task_id)

    saved = {row['title']: row for row in _rows(office, root_task_id)}
    assert office.ceo.create_plan.call_count == 1
    office.agents['CREATIVE'].run.assert_called_once()
    office.agents['CTO'].run.assert_called_once()
    office.agents['RESEARCH'].run.assert_not_called()
    office.auditor.audit.assert_not_called()
    assert saved['completed title']['status'] == 'completed'
    assert saved['completed title']['result'] == 'preserved result'
    assert saved['prerequisite title']['status'] == 'failed'
    assert saved['downstream title']['status'] == 'blocked'
    assert office.get_task(root_task_id)['task']['status'] == 'failed'
    assert sum(
        event['event_type'] == 'TASK_FAILED'
        for event in office.get_task(root_task_id)['events']
    ) == 2
