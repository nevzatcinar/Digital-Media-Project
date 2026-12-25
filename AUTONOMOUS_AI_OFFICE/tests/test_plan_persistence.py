from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3

import pytest

from app import database
from app.config import settings
import app.orchestrator as orchestrator_module
from app.models import TaskPlan
from app.orchestrator import Orchestrator


def _plan() -> TaskPlan:
    return TaskPlan.model_validate(
        {
            "subtasks": [
                {
                    "key": "research",
                    "title": "Research topic",
                    "description": "Collect background information.",
                    "agent": "RESEARCH",
                    "priority": 80,
                    "depends_on": [],
                },
                {
                    "key": "draft",
                    "title": "Draft summary",
                    "description": "Write a concise summary.",
                    "agent": "CREATIVE",
                    "priority": 40,
                    "depends_on": ["research"],
                },
                {
                    "key": "technical_check",
                    "title": "Technical check",
                    "description": "Check technical details.",
                    "agent": "CTO",
                    "priority": 60,
                    "depends_on": [],
                },
            ]
        }
    )


def _office(tmp_path, monkeypatch) -> tuple[Orchestrator, str]:
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "office-test.sqlite3"))
    database.init_db()
    office = Orchestrator()
    root_task_id = office.create_task("Root task", "Plan the requested work.")
    with database.connect() as conn:
        conn.execute(
            "UPDATE tasks SET status = 'in_progress' WHERE id = ?",
            (root_task_id,),
        )
    return office, root_task_id


def test_persists_plan_children_ordinals_priorities_and_dependency_ids(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan()

    task_ids = office.persist_plan(root_task_id, plan)

    assert set(task_ids) == {"research", "draft", "technical_check"}
    with database.connect() as conn:
        saved_plan = conn.execute(
            "SELECT plan_version, plan_json FROM task_plans WHERE task_id = ?",
            (root_task_id,),
        ).fetchone()
        children = conn.execute(
            "SELECT id, parent_task_id, ordinal, priority, assigned_agent "
            "FROM tasks WHERE parent_task_id = ? ORDER BY ordinal",
            (root_task_id,),
        ).fetchall()
        dependencies = conn.execute(
            "SELECT task_id, depends_on_task_id FROM task_dependencies"
        ).fetchall()
        root_events = conn.execute(
            "SELECT event_type, agent FROM events WHERE task_id = ? ORDER BY id",
            (root_task_id,),
        ).fetchall()

    assert saved_plan["plan_version"] == 1
    assert json.loads(saved_plan["plan_json"]) == plan.model_dump(mode="json")
    assert [child["id"] for child in children] == [
        task_ids["research"],
        task_ids["draft"],
        task_ids["technical_check"],
    ]
    assert [child["parent_task_id"] for child in children] == [root_task_id] * 3
    assert [child["ordinal"] for child in children] == [0, 1, 2]
    assert [child["priority"] for child in children] == [80, 40, 60]
    assert [child["assigned_agent"] for child in children] == [
        "RESEARCH",
        "CREATIVE",
        "CTO",
    ]
    assert [tuple(row) for row in dependencies] == [
        (task_ids["draft"], task_ids["research"])
    ]
    assert ("TASK_PLAN_PERSISTED", "CEO") in [tuple(row) for row in root_events]


def test_invalid_mutated_plan_creates_no_children_or_plan(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    invalid_plan = _plan()
    invalid_plan.subtasks[0].agent = "CEO"

    with pytest.raises(ValueError, match="failed validation"):
        office.persist_plan(root_task_id, invalid_plan)

    with database.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_task_id = ?", (root_task_id,)
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM task_plans WHERE task_id = ?", (root_task_id,)
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM task_dependencies"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE task_id = ? "
            "AND event_type = 'TASK_PLAN_PERSISTED'",
            (root_task_id,),
        ).fetchone()[0] == 0


@pytest.mark.parametrize("root_state", ["missing", "queued", "failed", "child"])
def test_plan_persistence_requires_existing_in_progress_root(
    tmp_path, monkeypatch, root_state: str
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    target_id = root_task_id
    if root_state == "missing":
        target_id = "missing-root"
    elif root_state == "queued":
        with database.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status = 'queued' WHERE id = ?", (root_task_id,)
            )
    elif root_state == "failed":
        with database.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status = 'failed' WHERE id = ?", (root_task_id,)
            )
    elif root_state == "child":
        target_id = "child-root-check"
        with database.connect() as conn:
            conn.execute(
                "INSERT INTO tasks "
                "(id, title, description, status, created_at, updated_at, parent_task_id) "
                "VALUES (?, ?, ?, 'in_progress', ?, ?, ?)",
                (target_id, "Child", "Child record", "now", "now", root_task_id),
            )

    with pytest.raises(ValueError):
        office.persist_plan(target_id, _plan())


def test_duplicate_persistence_returns_original_mapping_and_preserves_completed_child(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan()
    first_mapping = office.persist_plan(root_task_id, plan)
    completed_id = first_mapping["research"]
    with database.connect() as conn:
        conn.execute(
            "UPDATE tasks SET status = 'completed', result = ? WHERE id = ?",
            ("Saved completed result", completed_id),
        )

    second_mapping = office.persist_plan(root_task_id, plan)

    assert second_mapping == first_mapping
    with database.connect() as conn:
        assert conn.execute(
            "SELECT status, result FROM tasks WHERE id = ?", (completed_id,)
        ).fetchone()[:] == ("completed", "Saved completed result")
        assert conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_task_id = ?", (root_task_id,)
        ).fetchone()[0] == 3
        assert conn.execute(
            "SELECT COUNT(*) FROM task_plans WHERE task_id = ?", (root_task_id,)
        ).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM task_dependencies").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE task_id = ? "
            "AND event_type = 'TASK_PLAN_PERSISTED'",
            (root_task_id,),
        ).fetchone()[0] == 1


def test_duplicate_persistence_preserves_existing_plan_versions(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan()
    original_mapping = office.persist_plan(root_task_id, plan)
    with database.connect() as conn:
        conn.execute(
            "INSERT INTO task_plans "
            "(task_id, plan_version, plan_json, created_at) VALUES (?, ?, ?, ?)",
            (root_task_id, 2, json.dumps(plan.model_dump(mode="json")), "later"),
        )

    mapping = office.persist_plan(root_task_id, plan)

    assert mapping == original_mapping
    with database.connect() as conn:
        versions = conn.execute(
            "SELECT plan_version FROM task_plans WHERE task_id = ? "
            "ORDER BY plan_version",
            (root_task_id,),
        ).fetchall()
    assert [row[0] for row in versions] == [1, 2]


def test_different_plan_does_not_replace_immutable_snapshot(tmp_path, monkeypatch):
    office, root_task_id = _office(tmp_path, monkeypatch)
    original_plan = _plan()
    office.persist_plan(root_task_id, original_plan)
    changed_plan = _plan()
    changed_plan.subtasks[0].title = "A changed title"

    with pytest.raises(ValueError, match="different plan"):
        office.persist_plan(root_task_id, changed_plan)

    with database.connect() as conn:
        row = conn.execute(
            "SELECT plan_version, plan_json FROM task_plans WHERE task_id = ?",
            (root_task_id,),
        ).fetchone()
    assert row["plan_version"] == 1
    assert json.loads(row["plan_json"]) == original_plan.model_dump(mode="json")


def test_injected_sql_failure_rolls_back_snapshot_children_dependencies_and_event(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    with database.connect() as conn:
        conn.execute(
            "CREATE TRIGGER reject_plan_dependency "
            "BEFORE INSERT ON task_dependencies BEGIN "
            "SELECT RAISE(ABORT, 'injected dependency write failure'); END"
        )

    statements: list[str] = []
    real_connect = database.connect

    @contextmanager
    def traced_connect():
        with real_connect() as conn:
            conn.set_trace_callback(statements.append)
            yield conn

    monkeypatch.setattr(orchestrator_module, "connect", traced_connect)
    with pytest.raises(sqlite3.IntegrityError, match="injected dependency"):
        office.persist_plan(root_task_id, _plan())

    normalized = [statement.strip().upper() for statement in statements]
    assert normalized.count("BEGIN IMMEDIATE") == 1
    assert any(statement.startswith("ROLLBACK") for statement in normalized)
    with database.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM task_plans WHERE task_id = ?", (root_task_id,)
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_task_id = ?", (root_task_id,)
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM task_dependencies").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE task_id = ? "
            "AND event_type = 'TASK_PLAN_PERSISTED'",
            (root_task_id,),
        ).fetchone()[0] == 0


def test_existing_cross_root_dependency_is_rejected_without_mutating_plan(
    tmp_path, monkeypatch
):
    office, root_task_id = _office(tmp_path, monkeypatch)
    plan = _plan()
    task_ids = office.persist_plan(root_task_id, plan)
    other_root_id = office.create_task("Other root", "Separate root record.")

    with database.connect() as conn:
        conn.execute(
            "INSERT INTO task_dependencies "
            "(task_id, depends_on_task_id, created_at) VALUES (?, ?, ?)",
            (task_ids["draft"], other_root_id, "now"),
        )

    with pytest.raises(RuntimeError, match="crosses task roots"):
        office.persist_plan(root_task_id, plan)

    with database.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM task_plans WHERE task_id = ?", (root_task_id,)
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_task_id = ?", (root_task_id,)
        ).fetchone()[0] == 3
