import sqlite3
from contextlib import contextmanager
from pathlib import Path
from app.config import settings

CURRENT_SCHEMA_VERSION = 3

_MIGRATIONS = (
    (
        1,
        (
            """CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
                status TEXT NOT NULL, assigned_agent TEXT, result TEXT, audit_result TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                agent TEXT NOT NULL, event_type TEXT NOT NULL, message TEXT NOT NULL,
                created_at TEXT NOT NULL, FOREIGN KEY(task_id) REFERENCES tasks(id)
            )""",
            """CREATE TABLE IF NOT EXISTS usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, agent TEXT NOT NULL,
                model TEXT NOT NULL, input_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0, estimated_cost_usd REAL DEFAULT 0,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                action TEXT NOT NULL, payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
                resolved_at TEXT
            )""",
        ),
    ),
    (
        2,
        (
            """ALTER TABLE tasks ADD COLUMN parent_task_id TEXT
                REFERENCES tasks(id) ON DELETE RESTRICT
                CHECK (parent_task_id IS NULL OR parent_task_id <> id)""",
            """ALTER TABLE tasks ADD COLUMN ordinal INTEGER NOT NULL DEFAULT 0
                CHECK (ordinal >= 0)""",
            """ALTER TABLE tasks ADD COLUMN priority INTEGER NOT NULL DEFAULT 0
                CHECK (priority BETWEEN 0 AND 100)""",
            """CREATE INDEX idx_tasks_parent_order_priority
                ON tasks(parent_task_id, ordinal, priority DESC, created_at ASC)""",
            """CREATE TABLE task_plans (
                task_id TEXT NOT NULL,
                plan_version INTEGER NOT NULL CHECK (plan_version > 0),
                plan_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (task_id, plan_version),
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE RESTRICT
            )""",
            """CREATE TABLE task_dependencies (
                task_id TEXT NOT NULL,
                depends_on_task_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (task_id, depends_on_task_id),
                CHECK (task_id <> depends_on_task_id),
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE RESTRICT,
                FOREIGN KEY (depends_on_task_id) REFERENCES tasks(id)
                    ON DELETE RESTRICT
            )""",
            """CREATE INDEX idx_task_dependencies_reverse
                ON task_dependencies(depends_on_task_id, task_id)""",
        ),
    ),
    (
        3,
        (
            "ALTER TABLE tasks ADD COLUMN cancel_requested_at TEXT NULL",
        ),
    ),
)

# Retain the previous schema string for callers that import it, while migrations
# execute each statement separately inside an explicit transaction.
SCHEMA = ";\n".join(statement for statement in _MIGRATIONS[0][1]) + ";"

@contextmanager
def connect():
    path = Path(settings.database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """Apply pending schema versions atomically on this connection."""
    current_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current_version > CURRENT_SCHEMA_VERSION:
        raise RuntimeError(
            "Database schema version is newer than this application supports."
        )
    if current_version == CURRENT_SCHEMA_VERSION:
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        current_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current_version > CURRENT_SCHEMA_VERSION:
            raise RuntimeError(
                "Database schema version is newer than this application supports."
            )
        if current_version == CURRENT_SCHEMA_VERSION:
            conn.commit()
            return

        migrations = dict(_MIGRATIONS)
        for version in range(current_version + 1, CURRENT_SCHEMA_VERSION + 1):
            statements = migrations.get(version)
            if statements is None:
                raise RuntimeError(f"Missing database migration for version {version}.")
            for statement in statements:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {version}")

        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def init_db():
    with connect() as conn:
        _apply_migrations(conn)

def row_dict(row):
    return dict(row) if row else None
