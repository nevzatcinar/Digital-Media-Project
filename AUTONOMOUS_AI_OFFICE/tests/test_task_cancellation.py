from threading import Barrier, Event, Thread, current_thread
from unittest.mock import Mock

import pytest

from app import database
from app.config import settings
from app.models import TaskPlan, utc_now
from app.orchestrator import (
    Orchestrator,
    TaskCancellationError,
    TaskCancellationRequested,
    TaskNotFoundError,
)


def _office(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "cancel.sqlite3"))
    monkeypatch.setattr(settings, "max_retries", 1)
    database.init_db()
    office = Orchestrator()
    root_id = office.create_task("Root task", "Perform the requested work.")
    return office, root_id


def _plan(*items):
    return TaskPlan.model_validate({"subtasks": list(items)})


def _subtask(key, agent="CTO", priority=50):
    return {
        "key": key,
        "title": f"{key} title",
        "description": f"Complete {key} work.",
        "agent": agent,
        "priority": priority,
        "depends_on": [],
    }


def _set_status(task_id, status):
    with database.connect() as conn:
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))


def _task_events(office, task_id):
    return office.get_task(task_id)["events"]


def _child_rows(root_id):
    with database.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT id, title, status, result, cancel_requested_at "
                "FROM tasks WHERE parent_task_id = ? ORDER BY ordinal",
                (root_id,),
            ).fetchall()
        ]


def test_queued_root_is_cancelled_immediately_and_idempotently(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)

    first = office.cancel_task(root_id)
    second = office.cancel_task(root_id)

    task = office.get_task(root_id)["task"]
    events = _task_events(office, root_id)
    assert first["status"] == second["status"] == "cancelled"
    assert task["cancel_requested_at"] is not None
    assert sum(event["event_type"] == "TASK_CANCELLED" for event in events) == 1
    assert not any(event["event_type"] == "TASK_CANCEL_REQUESTED" for event in events)


def test_in_progress_root_keeps_pending_latch_until_safe_checkpoint(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")

    first = office.cancel_task(root_id)
    second = office.cancel_task(root_id)

    task = office.get_task(root_id)["task"]
    events = _task_events(office, root_id)
    assert first["status"] == second["status"] == "in_progress"
    assert first["cancellation_pending"] and second["already_requested"]
    assert task["cancel_requested_at"] is not None
    assert sum(event["event_type"] == "TASK_CANCEL_REQUESTED" for event in events) == 1
    assert not any(event["event_type"] == "TASK_CANCELLED" for event in events)

    assert office._cancellation_checkpoint(root_id)
    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    assert sum(
        event["event_type"] == "TASK_CANCELLED"
        for event in _task_events(office, root_id)
    ) == 1


def test_missing_task_and_direct_child_cancellation_are_rejected(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    with pytest.raises(TaskNotFoundError):
        office.cancel_task("missing-task")

    _set_status(root_id, "in_progress")
    child_ids = office.persist_plan(root_id, _plan(_subtask("child")))
    with pytest.raises(TaskCancellationError, match="root task"):
        office.cancel_task(child_ids["child"])
    assert _child_rows(root_id)[0]["status"] == "queued"


@pytest.mark.parametrize("status", ["completed", "review"])
def test_completed_or_review_root_cannot_be_cancelled(tmp_path, monkeypatch, status):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, status)

    with pytest.raises(TaskCancellationError):
        office.cancel_task(root_id)

    assert office.get_task(root_id)["task"]["status"] == status


def test_root_completion_commit_before_cancel_wins_deterministically(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("complete")))
    office.agents["CTO"].run = Mock(return_value="child result")
    office.auditor.audit = Mock(return_value=(True, "approved"))
    completion_committed = Event()
    cancel_outcomes = []

    def complete_root():
        office.run_task(root_id)
        completion_committed.set()

    def cancel_after_completion_commit():
        assert completion_committed.wait(timeout=5)
        try:
            office.cancel_task(root_id)
        except TaskCancellationError as exc:
            cancel_outcomes.append(exc)
        else:
            cancel_outcomes.append(None)

    completion_worker = Thread(target=complete_root)
    cancellation_worker = Thread(target=cancel_after_completion_commit)
    completion_worker.start()
    cancellation_worker.start()
    completion_worker.join(timeout=5)
    cancellation_worker.join(timeout=5)

    assert not completion_worker.is_alive()
    assert not cancellation_worker.is_alive()
    assert len(cancel_outcomes) == 1
    assert isinstance(cancel_outcomes[0], TaskCancellationError)
    root = office.get_task(root_id)["task"]
    events = _task_events(office, root_id)
    assert root["status"] == "completed"
    assert root["cancel_requested_at"] is None
    assert not any(event["event_type"] == "TASK_CANCELLED" for event in events)


@pytest.mark.parametrize("status", ["blocked", "awaiting_approval"])
def test_waiting_root_statuses_cancel_immediately(tmp_path, monkeypatch, status):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, status)

    result = office.cancel_task(root_id)

    assert result["status"] == "cancelled"
    assert office.get_task(root_id)["task"]["cancel_requested_at"] is not None
    assert sum(
        event["event_type"] == "TASK_CANCELLED"
        for event in _task_events(office, root_id)
    ) == 1


def test_failed_root_cancellation_closes_retry_path(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "failed")
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("never-run")))

    result = office.cancel_task(root_id)
    office.run_task(root_id)

    events = _task_events(office, root_id)
    assert result["status"] == "cancelled"
    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    assert office.get_task(root_id)["task"]["cancel_requested_at"] is not None
    office.ceo.create_plan.assert_not_called()
    assert not any(event["event_type"] == "TASK_CANCEL_REQUESTED" for event in events)
    assert sum(event["event_type"] == "TASK_CANCELLED" for event in events) == 1


def test_failed_root_waits_for_any_active_child_before_terminal_cancel(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    child_id = office.persist_plan(root_id, _plan(_subtask("active")))["active"]
    assert office._claim_subtask(root_id, child_id, "CTO")
    # Simulate a persisted inconsistency: the root failed while a child call remained active.
    _set_status(root_id, "failed")

    cancellation = office.cancel_task(root_id)

    assert cancellation["status"] == "failed"
    assert cancellation["cancellation_pending"]
    assert _child_rows(root_id)[0]["status"] == "in_progress"
    assert not any(
        event["event_type"] == "TASK_CANCELLED"
        for event in _task_events(office, root_id)
    )

    assert office._complete_subtask(root_id, child_id, "CTO", "saved result")
    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    assert _child_rows(root_id)[0]["result"] == "saved result"


def test_restart_preserves_pending_cancel_latch_without_stale_recovery(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    office.cancel_task(root_id)
    before_restart = office.get_task(root_id)["task"]["cancel_requested_at"]

    restarted_office = Orchestrator()
    restarted_office.ceo.create_plan = Mock(
        return_value=_plan(_subtask("must-not-run"))
    )
    restarted_office.run_task(root_id)

    root = restarted_office.get_task(root_id)["task"]
    events = _task_events(restarted_office, root_id)
    assert root["status"] == "in_progress"
    assert root["cancel_requested_at"] == before_restart
    restarted_office.ceo.create_plan.assert_not_called()
    assert sum(event["event_type"] == "TASK_CANCEL_REQUESTED" for event in events) == 1
    assert not any(event["event_type"] == "TASK_CANCELLED" for event in events)


@pytest.mark.parametrize("status", ["queued", "failed"])
def test_root_with_existing_cancel_latch_is_not_claimed(tmp_path, monkeypatch, status):
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("never-run")))
    with database.connect() as conn:
        conn.execute(
            "UPDATE tasks SET status = ?, cancel_requested_at = ? WHERE id = ?",
            (status, utc_now(), root_id),
        )

    office.run_task(root_id)

    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    office.ceo.create_plan.assert_not_called()
    assert sum(
        event["event_type"] == "TASK_CANCELLED"
        for event in _task_events(office, root_id)
    ) == 1


def test_active_bridge_root_cannot_be_cancelled_through_orchestrator(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    with database.connect() as conn:
        conn.execute(
            "UPDATE tasks SET status = 'in_progress', assigned_agent = 'CODEX' "
            "WHERE id = ?",
            (root_id,),
        )

    with pytest.raises(TaskCancellationError, match="Bridge-owned"):
        office.cancel_task(root_id)

    task = office.get_task(root_id)["task"]
    assert task["status"] == "in_progress"
    assert task["cancel_requested_at"] is None


def test_cancellation_during_ceo_planning_prevents_plan_persistence(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    plan = _plan(_subtask("never-run"))

    def cancel_during_plan(*_args):
        assert office.cancel_task(root_id)["cancellation_pending"]
        return plan

    office.ceo.create_plan = Mock(side_effect=cancel_during_plan)
    office.agents["CTO"].run = Mock(return_value="must not run")

    office.run_task(root_id)

    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    assert _child_rows(root_id) == []
    with database.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM task_plans WHERE task_id = ?", (root_id,)
        ).fetchone()[0] == 0
    office.agents["CTO"].run.assert_not_called()


def test_persist_plan_rejects_pending_cancellation_without_creating_children(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    office.cancel_task(root_id)

    with pytest.raises(TaskCancellationRequested):
        office.persist_plan(root_id, _plan(_subtask("never-persisted")))

    assert _child_rows(root_id) == []
    with database.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM task_plans WHERE task_id = ?", (root_id,)
        ).fetchone()[0] == 0
    assert office.get_task(root_id)["task"]["status"] == "in_progress"


def test_root_cancellation_cancels_waiting_children_and_preserves_completed_result(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    child_ids = office.persist_plan(
        root_id,
        _plan(_subtask("complete", priority=90), _subtask("queued"), _subtask("blocked")),
    )
    with database.connect() as conn:
        conn.execute(
            "UPDATE tasks SET status = 'completed', result = ? WHERE id = ?",
            ("preserve this result", child_ids["complete"]),
        )
        conn.execute(
            "UPDATE tasks SET status = 'blocked' WHERE id = ?",
            (child_ids["blocked"],),
        )

    office.cancel_task(root_id)

    rows = {row["title"]: row for row in _child_rows(root_id)}
    assert office.get_task(root_id)["task"]["status"] == "in_progress"
    assert rows["complete title"]["status"] == "completed"
    assert rows["complete title"]["result"] == "preserve this result"
    assert rows["queued title"]["status"] == "cancelled"
    assert rows["blocked title"]["status"] == "cancelled"
    assert sum(
        event["event_type"] == "SUBTASK_CANCELLED"
        for row in rows.values()
        for event in _task_events(office, row["id"])
    ) == 2
    assert office._cancellation_checkpoint(root_id)
    assert office.get_task(root_id)["task"]["status"] == "cancelled"


def test_child_claim_after_cancellation_is_denied(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    child_ids = office.persist_plan(root_id, _plan(_subtask("child")))
    office.cancel_task(root_id)

    claimed = office._claim_subtask(root_id, child_ids["child"], "CTO")

    assert not claimed
    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    assert _child_rows(root_id)[0]["status"] == "cancelled"
    assert not any(
        event["event_type"] == "AGENT_STARTED"
        for event in _task_events(office, child_ids["child"])
    )


def test_active_child_completion_cancels_root_and_skips_auditor_and_next_child(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    plan = _plan(_subtask("active", "CTO", 100), _subtask("waiting", "CREATIVE", 50))
    office.ceo.create_plan = Mock(return_value=plan)
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    def cancel_and_complete(_title, _description):
        request = office.cancel_task(root_id)
        assert request["cancellation_pending"]
        assert request["status"] == "in_progress"
        rows = {row["title"]: row for row in _child_rows(root_id)}
        assert rows["active title"]["status"] == "in_progress"
        assert rows["waiting title"]["status"] == "cancelled"
        return "active child result"

    office.agents["CTO"].run = Mock(side_effect=cancel_and_complete)
    office.agents["CREATIVE"].run = Mock(return_value="must not run")

    office.run_task(root_id)

    rows = {row["title"]: row for row in _child_rows(root_id)}
    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    assert rows["active title"]["status"] == "completed"
    assert rows["active title"]["result"] == "active child result"
    assert rows["waiting title"]["status"] == "cancelled"
    office.agents["CREATIVE"].run.assert_not_called()
    office.auditor.audit.assert_not_called()


def test_finalizer_waits_only_for_in_progress_child(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    child_ids = office.persist_plan(
        root_id,
        _plan(_subtask("active", priority=100), _subtask("waiting", priority=50)),
    )
    assert office._claim_subtask(root_id, child_ids["active"], "CTO")
    _set_status(child_ids["waiting"], "blocked")

    request = office.cancel_task(root_id)
    assert request["status"] == "in_progress"
    assert _child_rows(root_id)[1]["status"] == "cancelled"
    assert office._cancellation_checkpoint(root_id)
    assert office.get_task(root_id)["task"]["status"] == "in_progress"
    assert _child_rows(root_id)[0]["status"] == "in_progress"

    assert office._complete_subtask(
        root_id, child_ids["active"], "CTO", "active child result"
    )
    assert office.get_task(root_id)["task"]["status"] == "cancelled"


def test_active_child_failure_does_not_fail_root_after_cancellation(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("active")))

    def cancel_then_fail(_title, _description):
        assert office.cancel_task(root_id)["cancellation_pending"]
        raise RuntimeError("agent failure")

    office.agents["CTO"].run = Mock(side_effect=cancel_then_fail)
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    office.run_task(root_id)

    root = office.get_task(root_id)["task"]
    events = _task_events(office, root_id)
    assert root["status"] == "cancelled"
    assert _child_rows(root_id)[0]["status"] == "failed"
    assert sum(event["event_type"] == "TASK_FAILED" for event in events) == 0
    assert sum(event["event_type"] == "TASK_CANCEL_REQUESTED" for event in events) == 1
    assert sum(event["event_type"] == "TASK_CANCELLED" for event in events) == 1
    office.auditor.audit.assert_not_called()


def test_auditor_running_when_cancel_requested_cannot_finalize_root_success(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("complete")))
    office.agents["CTO"].run = Mock(return_value="complete result")

    def cancel_during_audit(*_args):
        assert office.cancel_task(root_id)["cancellation_pending"]
        return True, "KARAR: ONAYLANDI"

    office.auditor.audit = Mock(side_effect=cancel_during_audit)

    office.run_task(root_id)

    root = office.get_task(root_id)["task"]
    events = _task_events(office, root_id)
    assert root["status"] == "cancelled"
    assert _child_rows(root_id)[0]["status"] == "completed"
    assert any(event["event_type"] == "AUDITOR_STARTED" for event in events)
    assert any(event["event_type"] == "AUDIT_DISCARDED_BY_CANCELLATION" for event in events)
    assert not any(event["event_type"] == "AUDIT_PASSED" for event in events)


def test_cancellation_commit_before_auditor_finalization_wins_race(
    tmp_path, monkeypatch
):
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("complete")))
    office.agents["CTO"].run = Mock(return_value="child result")
    auditor_entered = Event()
    allow_auditor_to_return = Event()

    def blocked_audit(*_args):
        auditor_entered.set()
        assert allow_auditor_to_return.wait(timeout=5)
        return False, "review required"

    office.auditor.audit = Mock(side_effect=blocked_audit)
    worker = Thread(target=office.run_task, args=(root_id,))
    worker.start()
    try:
        assert auditor_entered.wait(timeout=5)
        request = office.cancel_task(root_id)
        assert request["status"] == "in_progress"
        assert request["cancellation_pending"]
    finally:
        allow_auditor_to_return.set()
    worker.join(timeout=5)

    assert not worker.is_alive()
    root = office.get_task(root_id)["task"]
    events = _task_events(office, root_id)
    assert root["status"] == "cancelled"
    assert root["cancel_requested_at"] is not None
    assert not any(event["event_type"] in {"AUDIT_REVIEW", "AUDIT_PASSED"} for event in events)
    assert not any(event["event_type"] == "TASK_FAILED" for event in events)
    assert sum(event["event_type"] == "TASK_CANCELLED" for event in events) == 1


def test_failure_finalization_obeys_pending_cancellation(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    office.cancel_task(root_id)

    office._record_failure(root_id, RuntimeError("late failure"))

    root = office.get_task(root_id)["task"]
    events = _task_events(office, root_id)
    assert root["status"] == "cancelled"
    assert sum(event["event_type"] == "TASK_FAILED" for event in events) == 0
    assert sum(event["event_type"] == "TASK_CANCELLED" for event in events) == 1


def test_concurrent_cancel_requests_write_one_request_event(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    barrier = Barrier(3)
    results = []
    errors = []

    def request_cancel():
        barrier.wait()
        try:
            results.append(office.cancel_task(root_id))
        except Exception as exc:
            errors.append(exc)

    workers = [Thread(target=request_cancel) for _ in range(2)]
    for worker in workers:
        worker.start()
    barrier.wait()
    for worker in workers:
        worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert errors == []
    assert len(results) == 2
    assert all(result["cancellation_pending"] for result in results)
    events = _task_events(office, root_id)
    assert sum(event["event_type"] == "TASK_CANCEL_REQUESTED" for event in events) == 1


def test_concurrent_root_claim_still_runs_one_worker(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    plan = _plan(_subtask("only"))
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
    office.agents["CTO"].run = Mock(return_value="done")
    office.auditor.audit = Mock(return_value=(True, "KARAR: ONAYLANDI"))

    def run_worker():
        barrier.wait()
        try:
            office.run_task(root_id)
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
    office.agents["CTO"].run.assert_called_once()
    office.auditor.audit.assert_called_once()
    assert sum(
        event["event_type"] == "TASK_CLAIMED"
        for event in _task_events(office, root_id)
    ) == 1


def test_cancel_and_child_claim_race_has_one_safe_outcome(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    child_id = office.persist_plan(root_id, _plan(_subtask("only")))["only"]
    barrier = Barrier(3)
    claim_results = []
    cancel_results = []

    def claim():
        barrier.wait()
        claim_results.append(office._claim_subtask(root_id, child_id, "CTO"))

    def cancel():
        barrier.wait()
        cancel_results.append(office.cancel_task(root_id))

    workers = [Thread(target=claim), Thread(target=cancel)]
    for worker in workers:
        worker.start()
    barrier.wait()
    for worker in workers:
        worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert len(claim_results) == len(cancel_results) == 1
    if claim_results[0]:
        assert office._complete_subtask(root_id, child_id, "CTO", "finished")
        assert _child_rows(root_id)[0]["status"] == "completed"
    else:
        assert _child_rows(root_id)[0]["status"] == "cancelled"
    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    assert sum(
        event["event_type"] == "TASK_CANCELLED"
        for event in _task_events(office, root_id)
    ) == 1


def test_cancel_and_child_completion_race_preserves_child_result(tmp_path, monkeypatch):
    office, root_id = _office(tmp_path, monkeypatch)
    _set_status(root_id, "in_progress")
    child_id = office.persist_plan(root_id, _plan(_subtask("only")))["only"]
    assert office._claim_subtask(root_id, child_id, "CTO")
    barrier = Barrier(3)
    completed = []
    cancelled = []

    def complete():
        barrier.wait()
        completed.append(office._complete_subtask(root_id, child_id, "CTO", "saved"))

    def cancel():
        barrier.wait()
        cancelled.append(office.cancel_task(root_id))

    workers = [Thread(target=complete), Thread(target=cancel)]
    for worker in workers:
        worker.start()
    barrier.wait()
    for worker in workers:
        worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert completed == [True]
    assert cancelled[0]["cancel_requested"]
    assert office._cancellation_checkpoint(root_id)
    assert office.get_task(root_id)["task"]["status"] == "cancelled"
    assert _child_rows(root_id)[0]["status"] == "completed"
    assert _child_rows(root_id)[0]["result"] == "saved"
    assert sum(
        event["event_type"] == "TASK_CANCELLED"
        for event in _task_events(office, root_id)
    ) == 1
