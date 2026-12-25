from __future__ import annotations

import asyncio
import sqlite3
from importlib import import_module

import pytest
from mcp.server.mcpserver import MCPServer

from app import database
from app.config import settings


EXPECTED_TABLES = {"tasks", "events", "usage", "approvals"}


def _use_temp_database(monkeypatch: pytest.MonkeyPatch, tmp_path):
    database_path = tmp_path / "isolated-office.sqlite3"
    monkeypatch.setattr(settings, "database_path", str(database_path))
    return database_path


def _user_version() -> int:
    with database.connect() as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def _table_names() -> set[str]:
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    return {row[0] for row in rows}


def test_first_install_creates_current_schema_and_sets_version(
    tmp_path, monkeypatch
):
    _use_temp_database(monkeypatch, tmp_path)

    database.init_db()

    assert EXPECTED_TABLES <= _table_names()
    assert _user_version() == database.CURRENT_SCHEMA_VERSION


def test_legacy_schema_upgrade_preserves_all_existing_records(
    tmp_path, monkeypatch
):
    path = _use_temp_database(monkeypatch, tmp_path)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """CREATE TABLE tasks (
                id TEXT PRIMARY KEY, title TEXT NOT NULL,
                description TEXT NOT NULL, status TEXT NOT NULL,
                assigned_agent TEXT, result TEXT, audit_result TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                agent TEXT NOT NULL, event_type TEXT NOT NULL,
                message TEXT NOT NULL, created_at TEXT NOT NULL,
                FOREIGN KEY(task_id) REFERENCES tasks(id)
            )"""
        )
        conn.execute(
            """CREATE TABLE usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT,
                agent TEXT NOT NULL, model TEXT NOT NULL,
                input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0, created_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                action TEXT NOT NULL, payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL, resolved_at TEXT
            )"""
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("legacy-task", "title", "description", "queued", None, None,
             None, "created", "updated"),
        )
        conn.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
            (7, "legacy-task", "CEO", "CREATED", "legacy event", "created"),
        )
        conn.execute(
            "INSERT INTO usage VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (9, "legacy-task", "CEO", "test-model", 2, 3, 0.01, "created"),
        )
        conn.execute(
            "INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, ?)",
            (11, "legacy-task", "review", "{}", "pending", "created", None),
        )
        conn.commit()
    finally:
        conn.close()

    database.init_db()

    with database.connect() as migrated:
        assert migrated.execute(
            "SELECT title, status FROM tasks WHERE id = ?", ("legacy-task",)
        ).fetchone()[:] == ("title", "queued")
        assert migrated.execute(
            "SELECT id, message FROM events WHERE task_id = ?", ("legacy-task",)
        ).fetchone()[:] == (7, "legacy event")
        assert migrated.execute(
            "SELECT id, model FROM usage WHERE task_id = ?", ("legacy-task",)
        ).fetchone()[:] == (9, "test-model")
        assert migrated.execute(
            "SELECT id, action FROM approvals WHERE task_id = ?", ("legacy-task",)
        ).fetchone()[:] == (11, "review")
    assert _user_version() == database.CURRENT_SCHEMA_VERSION


def test_migration_rollback_leaves_no_partial_schema_or_version(
    tmp_path, monkeypatch
):
    _use_temp_database(monkeypatch, tmp_path)
    monkeypatch.setattr(
        database,
        "_MIGRATIONS",
        ((1, ("CREATE TABLE partial_migration (id INTEGER)", "INVALID SQL")),),
    )

    with pytest.raises(sqlite3.OperationalError):
        database.init_db()

    assert _user_version() == 0
    assert "partial_migration" not in _table_names()


def test_repeated_init_db_does_not_reapply_current_migration(
    tmp_path, monkeypatch
):
    _use_temp_database(monkeypatch, tmp_path)
    database.init_db()
    with database.connect() as conn:
        conn.execute(
            "INSERT INTO tasks "
            "(id, title, description, status, assigned_agent, result, audit_result, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("once", "title", "description", "queued", None, None, None,
             "created", "updated"),
        )

    monkeypatch.setattr(database, "_MIGRATIONS", ((1, ("INVALID SQL",)),))
    database.init_db()
    database.init_db()

    with database.connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE id = ?", ("once",)
        ).fetchone()[0]
    assert count == 1
    assert _user_version() == database.CURRENT_SCHEMA_VERSION


def test_current_schema_version_does_not_start_a_write_transaction(
    tmp_path, monkeypatch
):
    _use_temp_database(monkeypatch, tmp_path)
    database.init_db()

    statements: list[str] = []
    with database.connect() as conn:
        conn.set_trace_callback(statements.append)
        database._apply_migrations(conn)

    normalized = [statement.strip().upper() for statement in statements]
    assert normalized[0] == "PRAGMA USER_VERSION"
    assert not any(statement.startswith("BEGIN") for statement in normalized)


def test_connect_keeps_foreign_key_enforcement_enabled(tmp_path, monkeypatch):
    _use_temp_database(monkeypatch, tmp_path)
    database.init_db()

    with database.connect() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO events (task_id, agent, event_type, message, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                ("missing-task", "CEO", "TEST", "invalid FK", "now"),
            )


def test_fastapi_lifespan_runs_migrations_on_isolated_database(
    tmp_path, monkeypatch
):
    _use_temp_database(monkeypatch, tmp_path)
    fastapi_app = import_module("app.main").app

    async def start():
        async with fastapi_app.router.lifespan_context(fastapi_app):
            assert _user_version() == database.CURRENT_SCHEMA_VERSION

    asyncio.run(start())


def test_mcp_lifespan_runs_migrations_on_isolated_database(
    tmp_path, monkeypatch
):
    _use_temp_database(monkeypatch, tmp_path)
    mcp_module = import_module("app.mcp_server")
    server = MCPServer(name="migration-test", version="test")
    mcp_app = mcp_module._install_database_lifespan(
        server.streamable_http_app(host="127.0.0.1")
    )

    async def start():
        async with mcp_app.router.lifespan_context(mcp_app):
            assert _user_version() == database.CURRENT_SCHEMA_VERSION

    asyncio.run(start())


def _make_v1_database(path) -> None:
    conn = sqlite3.connect(path)
    try:
        version_one = dict(database._MIGRATIONS)[1]
        for statement in version_one:
            conn.execute(statement)
        conn.execute("PRAGMA user_version = 1")
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("legacy-v1", "Legacy title", "Legacy description", "queued",
             "RESEARCH", "old result", "old audit", "created", "updated"),
        )
        conn.execute(
            "INSERT INTO events (task_id, agent, event_type, message, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("legacy-v1", "OWNER", "TASK_CREATED", "preserve me", "created"),
        )
        conn.execute(
            "INSERT INTO usage (task_id, agent, model, input_tokens, output_tokens, "
            "estimated_cost_usd, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("legacy-v1", "RESEARCH", "local", 5, 8, 0.0, "created"),
        )
        conn.execute(
            "INSERT INTO approvals (task_id, action, payload, status, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("legacy-v1", "review", "{}", "pending", "created"),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_task(conn, task_id: str, *, parent_task_id: str | None = None) -> None:
    conn.execute(
        "INSERT INTO tasks "
        "(id, title, description, status, created_at, updated_at, parent_task_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (task_id, task_id, "description", "queued", "created", "updated",
         parent_task_id),
    )


def test_v1_upgrade_preserves_existing_rows_and_sets_root_defaults(
    tmp_path, monkeypatch
):
    path = _use_temp_database(monkeypatch, tmp_path)
    _make_v1_database(path)

    database.init_db()

    with database.connect() as conn:
        task = conn.execute(
            "SELECT title, status, assigned_agent, result, audit_result, "
            "parent_task_id, ordinal, priority FROM tasks WHERE id = ?",
            ("legacy-v1",),
        ).fetchone()
        assert tuple(task) == (
            "Legacy title", "queued", "RESEARCH", "old result", "old audit",
            None, 0, 0,
        )
        assert conn.execute(
            "SELECT message FROM events WHERE task_id = ?", ("legacy-v1",)
        ).fetchone()[0] == "preserve me"
        assert conn.execute(
            "SELECT input_tokens, output_tokens FROM usage WHERE task_id = ?",
            ("legacy-v1",),
        ).fetchone()[:] == (5, 8)
        assert conn.execute(
            "SELECT action, status FROM approvals WHERE task_id = ?",
            ("legacy-v1",),
        ).fetchone()[:] == ("review", "pending")
    assert _user_version() == database.CURRENT_SCHEMA_VERSION


def test_v2_first_install_creates_hierarchy_tables_and_constraints(
    tmp_path, monkeypatch
):
    _use_temp_database(monkeypatch, tmp_path)

    database.init_db()

    with database.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert {"task_plans", "task_dependencies"} <= tables
        assert {
            "parent_task_id",
            "ordinal",
            "priority",
            "cancel_requested_at",
        } <= columns
        assert {
            "idx_tasks_parent_order_priority",
            "idx_task_dependencies_reverse",
        } <= indexes
    assert _user_version() == database.CURRENT_SCHEMA_VERSION


def _make_v2_database(path) -> None:
    _make_v1_database(path)
    conn = sqlite3.connect(path)
    try:
        for statement in dict(database._MIGRATIONS)[2]:
            conn.execute(statement)
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()


def test_v2_to_v3_upgrade_preserves_existing_task_data_and_nulls_cancel_request(
    tmp_path, monkeypatch
):
    path = _use_temp_database(monkeypatch, tmp_path)
    _make_v2_database(path)

    database.init_db()

    with database.connect() as conn:
        task = conn.execute(
            "SELECT id, title, description, status, assigned_agent, result, "
            "audit_result, created_at, updated_at, parent_task_id, ordinal, "
            "priority, cancel_requested_at FROM tasks WHERE id = ?",
            ("legacy-v1",),
        ).fetchone()
        assert tuple(task) == (
            "legacy-v1",
            "Legacy title",
            "Legacy description",
            "queued",
            "RESEARCH",
            "old result",
            "old audit",
            "created",
            "updated",
            None,
            0,
            0,
            None,
        )
    assert _user_version() == 3


def test_v2_to_v3_migration_is_idempotent(tmp_path, monkeypatch):
    path = _use_temp_database(monkeypatch, tmp_path)
    _make_v2_database(path)

    database.init_db()
    database.init_db()

    with database.connect() as conn:
        columns = [
            row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
        ]
        assert columns.count("cancel_requested_at") == 1
        assert conn.execute(
            "SELECT cancel_requested_at FROM tasks WHERE id = ?", ("legacy-v1",)
        ).fetchone()[0] is None
    assert _user_version() == 3


def test_v2_to_v3_rollback_preserves_v2_schema_and_task_data(
    tmp_path, monkeypatch
):
    path = _use_temp_database(monkeypatch, tmp_path)
    _make_v2_database(path)
    migrations = dict(database._MIGRATIONS)
    monkeypatch.setattr(
        database,
        "_MIGRATIONS",
        tuple(
            sorted(
                [
                    (version, statements)
                    for version, statements in migrations.items()
                    if version <= 2
                ]
                + [
                    (
                        3,
                        (
                            "ALTER TABLE tasks ADD COLUMN cancel_requested_at TEXT NULL",
                            "INVALID SQL",
                        ),
                    )
                ]
            )
        ),
    )

    with pytest.raises(sqlite3.OperationalError):
        database.init_db()

    with database.connect() as conn:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
        task = conn.execute(
            "SELECT title, result, audit_result FROM tasks WHERE id = ?",
            ("legacy-v1",),
        ).fetchone()
    assert _user_version() == 2
    assert "cancel_requested_at" not in columns
    assert tuple(task) == ("Legacy title", "old result", "old audit")


def test_v2_rollback_restores_v1_schema_and_version(tmp_path, monkeypatch):
    path = _use_temp_database(monkeypatch, tmp_path)
    _make_v1_database(path)
    v1_migration = dict(database._MIGRATIONS)[1]
    monkeypatch.setattr(
        database,
        "_MIGRATIONS",
        (
            (1, v1_migration),
            (
                2,
                (
                    "ALTER TABLE tasks ADD COLUMN parent_task_id TEXT",
                    "CREATE TABLE partial_v2 (id INTEGER PRIMARY KEY)",
                    "INVALID SQL",
                ),
            ),
        ),
    )

    with pytest.raises(sqlite3.OperationalError):
        database.init_db()

    with database.connect() as conn:
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert _user_version() == 1
    assert "parent_task_id" not in columns
    assert "partial_v2" not in tables


def test_parent_child_and_task_reference_integrity(tmp_path, monkeypatch):
    _use_temp_database(monkeypatch, tmp_path)
    database.init_db()

    with database.connect() as conn:
        _insert_task(conn, "root")
        _insert_task(conn, "child", parent_task_id="root")
        child = conn.execute(
            "SELECT parent_task_id FROM tasks WHERE id = ?", ("child",)
        ).fetchone()
        assert child[0] == "root"

        with pytest.raises(sqlite3.IntegrityError):
            _insert_task(conn, "missing-parent-child", parent_task_id="missing")
        with pytest.raises(sqlite3.IntegrityError):
            _insert_task(conn, "self-parent", parent_task_id="self-parent")


def test_duplicate_and_self_dependencies_are_rejected(tmp_path, monkeypatch):
    _use_temp_database(monkeypatch, tmp_path)
    database.init_db()

    with database.connect() as conn:
        for task_id in ("task-a", "task-b"):
            _insert_task(conn, task_id)
        edge = ("task-a", "task-b", "created")
        conn.execute(
            "INSERT INTO task_dependencies (task_id, depends_on_task_id, created_at) "
            "VALUES (?, ?, ?)", edge,
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_dependencies "
                "(task_id, depends_on_task_id, created_at) VALUES (?, ?, ?)", edge,
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_dependencies "
                "(task_id, depends_on_task_id, created_at) VALUES (?, ?, ?)",
                ("task-a", "task-a", "created"),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_dependencies "
                "(task_id, depends_on_task_id, created_at) VALUES (?, ?, ?)",
                ("task-a", "missing-task", "created"),
            )


def test_ordinal_and_priority_ranges_are_enforced(tmp_path, monkeypatch):
    _use_temp_database(monkeypatch, tmp_path)
    database.init_db()

    with database.connect() as conn:
        _insert_task(conn, "bounded-task")
        conn.execute(
            "UPDATE tasks SET ordinal = ?, priority = ? WHERE id = ?",
            (0, 100, "bounded-task"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE tasks SET ordinal = -1 WHERE id = ?", ("bounded-task",)
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE tasks SET priority = 101 WHERE id = ?", ("bounded-task",)
            )


def test_delete_is_restricted_while_hierarchy_or_plan_references_exist(
    tmp_path, monkeypatch
):
    _use_temp_database(monkeypatch, tmp_path)
    database.init_db()

    with database.connect() as conn:
        _insert_task(conn, "root")
        _insert_task(conn, "child", parent_task_id="root")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM tasks WHERE id = ?", ("root",))

        conn.execute(
            "INSERT INTO task_plans (task_id, plan_version, plan_json, created_at) "
            "VALUES (?, ?, ?, ?)",
            ("root", 1, "{}", "created"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM tasks WHERE id = ?", ("root",))

        _insert_task(conn, "dependency-target")
        conn.execute(
            "INSERT INTO task_dependencies "
            "(task_id, depends_on_task_id, created_at) VALUES (?, ?, ?)",
            ("child", "dependency-target", "created"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "DELETE FROM tasks WHERE id = ?", ("dependency-target",)
            )


def test_task_plan_version_is_unique_per_main_task(tmp_path, monkeypatch):
    _use_temp_database(monkeypatch, tmp_path)
    database.init_db()

    with database.connect() as conn:
        _insert_task(conn, "planned-root")
        record = ("planned-root", 1, '{"items": []}', "created")
        conn.execute(
            "INSERT INTO task_plans (task_id, plan_version, plan_json, created_at) "
            "VALUES (?, ?, ?, ?)", record,
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_plans "
                "(task_id, plan_version, plan_json, created_at) "
                "VALUES (?, ?, ?, ?)", record,
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_plans "
                "(task_id, plan_version, plan_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                ("missing-task", 1, "{}", "created"),
            )
