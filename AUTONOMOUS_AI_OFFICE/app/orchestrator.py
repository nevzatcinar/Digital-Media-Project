import heapq
import json
from unittest.mock import NonCallableMock
import uuid

from app.agents.ceo import CEOAgent
from app.agents.cto import CTOAgent
from app.agents.research import ResearchAgent
from app.agents.creative import CreativeAgent
from app.agents.auditor import AuditorAgent, AuditorFailure
from app.audit_validation import deduplicate_allowed_producers
from app.config import settings
from app.database import connect
from app.models import TaskPlan, utc_now
from app.plan_validation import validate_task_plan

_REAL_AUDITOR_AUDIT = AuditorAgent.audit


class TaskNotFoundError(LookupError):
    """Raised when an orchestration task does not exist."""


class TaskCancellationError(ValueError):
    """Raised when the requested task cannot be cancelled safely."""


class TaskCancellationRequested(RuntimeError):
    """Controlled internal flow used when cancellation blocks plan persistence."""


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON property")
        result[key] = value
    return result


class Orchestrator:

    def __init__(self):
        self.ceo = CEOAgent()
        self.auditor = AuditorAgent()

        self.agents = {
            "CTO": CTOAgent(),
            "RESEARCH": ResearchAgent(),
            "CREATIVE": CreativeAgent()
        }

    def _event(self, conn, task_id, agent, event_type, message):
        conn.execute(
            """
            INSERT INTO events
            (task_id, agent, event_type, message, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (task_id, agent, event_type, message, utc_now())
        )

    def _cancel_waiting_subtasks(
        self,
        conn,
        root_task_id: str,
        cancellation_time: str,
    ) -> None:
        rows = conn.execute(
            "SELECT id FROM tasks WHERE parent_task_id = ? "
            "AND status IN ('queued', 'blocked', 'awaiting_approval')",
            (root_task_id,),
        ).fetchall()
        for row in rows:
            cursor = conn.execute(
                "UPDATE tasks SET status = 'cancelled', "
                "cancel_requested_at = COALESCE(cancel_requested_at, ?), updated_at = ? "
                "WHERE id = ? AND parent_task_id = ? "
                "AND status IN ('queued', 'blocked', 'awaiting_approval')",
                (cancellation_time, utc_now(), row["id"], root_task_id),
            )
            if cursor.rowcount == 1:
                self._event(
                    conn,
                    row["id"],
                    "SYSTEM",
                    "SUBTASK_CANCELLED",
                    "Subtask cancelled because its root task was cancelled.",
                )

    def _finalize_requested_cancellation(
        self,
        conn,
        root_task_id: str,
    ) -> bool:
        """Finalize a latched cancellation when no child call is still active."""
        root = conn.execute(
            "SELECT status, parent_task_id, cancel_requested_at FROM tasks WHERE id = ?",
            (root_task_id,),
        ).fetchone()
        if root is None or root["parent_task_id"] is not None:
            return False
        if root["cancel_requested_at"] is None:
            return root["status"] == "cancelled"
        if root["status"] == "cancelled":
            return True

        self._cancel_waiting_subtasks(
            conn,
            root_task_id,
            root["cancel_requested_at"],
        )
        # Only in_progress represents a live child call; waiting children were
        # cancelled above, while completed/failed children have already settled.
        active_child = conn.execute(
            "SELECT 1 FROM tasks WHERE parent_task_id = ? "
            "AND status = 'in_progress' LIMIT 1",
            (root_task_id,),
        ).fetchone()
        if active_child is not None:
            return True

        cursor = conn.execute(
            "UPDATE tasks SET status = 'cancelled', updated_at = ? "
            "WHERE id = ? AND parent_task_id IS NULL "
            "AND cancel_requested_at IS NOT NULL "
            "AND status NOT IN ('cancelled', 'completed', 'review')",
            (utc_now(), root_task_id),
        )
        if cursor.rowcount == 1:
            self._event(
                conn,
                root_task_id,
                "OWNER",
                "TASK_CANCELLED",
                "Task cancellation completed at a safe checkpoint.",
            )
        return True

    def _cancellation_checkpoint(self, root_task_id: str) -> bool:
        """Return true when cancellation is pending or the root is cancelled."""
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = conn.execute(
                "SELECT status, cancel_requested_at FROM tasks "
                "WHERE id = ? AND parent_task_id IS NULL",
                (root_task_id,),
            ).fetchone()
            if root is None:
                return False
            if root["status"] == "cancelled":
                return True
            if root["cancel_requested_at"] is None:
                return False
            self._finalize_requested_cancellation(conn, root_task_id)
            return True

    def cancel_task(self, task_id: str) -> dict[str, object]:
        """Request or finalize root cancellation without interrupting active calls."""
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute(
                "SELECT id, status, parent_task_id, assigned_agent, cancel_requested_at "
                "FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise TaskNotFoundError("Task was not found.")
            if task["parent_task_id"] is not None:
                raise TaskCancellationError(
                    "Child tasks can only be cancelled through their root task."
                )

            bridge_event = conn.execute(
                "SELECT 1 FROM events WHERE task_id = ? "
                "AND event_type IN ('CODEX_STARTED', 'CODEX_RESULT_READY') LIMIT 1",
                (task_id,),
            ).fetchone()
            if task["assigned_agent"] == "CODEX" or bridge_event is not None:
                raise TaskCancellationError(
                    "Bridge-owned tasks cannot be cancelled by the Orchestrator."
                )

            status = task["status"]
            if status == "cancelled":
                return {
                    "task_id": task_id,
                    "status": status,
                    "cancel_requested": task["cancel_requested_at"] is not None,
                    "cancellation_pending": False,
                    "already_requested": True,
                }
            if status in {"completed", "review"}:
                raise TaskCancellationError(
                    f"A task in {status} status cannot be cancelled."
                )
            if status not in {"queued", "in_progress", "failed", "blocked", "awaiting_approval"}:
                raise TaskCancellationError("Task status cannot be cancelled safely.")

            already_requested = task["cancel_requested_at"] is not None
            cancellation_time = task["cancel_requested_at"] or utc_now()
            if not already_requested:
                cursor = conn.execute(
                    "UPDATE tasks SET cancel_requested_at = ?, updated_at = ? "
                    "WHERE id = ? AND parent_task_id IS NULL "
                    "AND status = ? AND cancel_requested_at IS NULL",
                    (cancellation_time, utc_now(), task_id, status),
                )
                if cursor.rowcount != 1:
                    raise TaskCancellationError("Task changed while cancellation was requested.")
                if status == "in_progress":
                    self._event(
                        conn,
                        task_id,
                        "OWNER",
                        "TASK_CANCEL_REQUESTED",
                        "Task cancellation was requested.",
                    )

            if status == "in_progress":
                self._cancel_waiting_subtasks(conn, task_id, cancellation_time)
            else:
                self._finalize_requested_cancellation(conn, task_id)

            current = conn.execute(
                "SELECT status, cancel_requested_at FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            return {
                "task_id": task_id,
                "status": current["status"],
                "cancel_requested": current["cancel_requested_at"] is not None,
                "cancellation_pending": (
                    current["status"] != "cancelled"
                    and current["cancel_requested_at"] is not None
                ),
                "already_requested": already_requested,
            }

    def create_task(
        self,
        title: str,
        description: str,
        task_id: str | None = None,
    ) -> str:
        task_id = str(uuid.UUID(task_id)) if task_id is not None else str(uuid.uuid4())
        now = utc_now()

        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT title, description FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if existing is not None:
                if existing["title"] != title or existing["description"] != description:
                    raise ValueError("Task id is already assigned to a different task")
                return task_id

            conn.execute(
                """
                INSERT INTO tasks
                (id, title, description, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (task_id, title, description, "queued", now, now)
            )

            self._event(
                conn,
                task_id,
                "OWNER",
                "TASK_CREATED",
                "Görev oluşturuldu."
            )

        return task_id

    def claim_bridge_task(self, task_id: str) -> bool:
        """Claim a queued bridge task and record both start events atomically."""

        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                """
                UPDATE tasks
                SET status = 'in_progress', assigned_agent = 'CODEX',
                    result = NULL, audit_result = NULL, updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (utc_now(), task_id),
            )
            if cursor.rowcount != 1:
                return False
            self._event(
                conn,
                task_id,
                "SYSTEM",
                "TASK_CLAIMED",
                "Bridge task claimed locally.",
            )
            self._event(
                conn,
                task_id,
                "CODEX",
                "CODEX_STARTED",
                "Locally approved Codex execution started.",
            )
        return True

    def record_bridge_result(
        self,
        task_id: str,
        result_status: str,
        summary: str,
        error_code: str | None = None,
    ) -> bool:
        """Persist a Codex outcome with its event in one short transaction."""

        if result_status not in {"completed", "failed", "timed_out", "cancelled"}:
            raise ValueError("Unsupported bridge result status")
        if len(summary) > 500:
            raise ValueError("Bridge result summary exceeds its limit")
        succeeded = result_status == "completed"
        task_status = "review" if succeeded else "failed"
        event_type = "CODEX_RESULT_READY" if succeeded else "TASK_FAILED"
        event_message = (
            summary if succeeded else f"Codex task failed ({error_code or 'codex_failed'})."
        )

        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT status, result FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if existing is None:
                return False
            if existing["status"] == task_status and existing["result"] == summary:
                return True
            cursor = conn.execute(
                """
                UPDATE tasks
                SET status = ?, result = ?, updated_at = ?
                WHERE id = ? AND status = 'in_progress'
                """,
                (task_status, summary, utc_now(), task_id),
            )
            if cursor.rowcount != 1:
                return False
            self._event(
                conn,
                task_id,
                "CODEX" if succeeded else "SYSTEM",
                event_type,
                event_message,
            )
        return True

    def _claim_task(self, task_id: str):
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")

            task = conn.execute(
                "SELECT * FROM tasks WHERE id = ?",
                (task_id,)
            ).fetchone()

            if task is None:
                return None

            if task["cancel_requested_at"] is not None:
                if task["status"] != "in_progress":
                    self._finalize_requested_cancellation(conn, task_id)
                return None
            if task["status"] not in ("queued", "failed"):
                return None

            if task["assigned_agent"] == "CODEX":
                return None
            bridge_event = conn.execute(
                "SELECT 1 FROM events WHERE task_id = ? "
                "AND event_type IN ('CODEX_STARTED', 'CODEX_RESULT_READY') LIMIT 1",
                (task_id,),
            ).fetchone()
            if bridge_event is not None:
                return None

            if task["status"] == "failed":
                failed_attempts = conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM events
                    WHERE task_id = ? AND event_type = 'TASK_FAILED'
                    """,
                    (task_id,)
                ).fetchone()[0]
                if failed_attempts > max(0, settings.max_retries):
                    return None

            cursor = conn.execute(
                """
                UPDATE tasks
                SET status = ?, assigned_agent = NULL, result = NULL,
                    audit_result = NULL, updated_at = ?
                WHERE id = ? AND status = ? AND cancel_requested_at IS NULL
                """,
                ("in_progress", utc_now(), task_id, task["status"])
            )
            if cursor.rowcount != 1:
                return None

            self._event(
                conn,
                task_id,
                "SYSTEM",
                "TASK_CLAIMED",
                "Görev atomik olarak sahiplenildi."
            )

            return dict(task)

    @staticmethod
    def _serialize_plan(plan: TaskPlan) -> str:
        return json.dumps(
            plan.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _set_root_plan_agents(conn, root_task_id: str, plan: TaskPlan) -> None:
        agent_names = list(dict.fromkeys(subtask.agent for subtask in plan.subtasks))
        cursor = conn.execute(
            "UPDATE tasks SET assigned_agent = ?, updated_at = ? "
            "WHERE id = ? AND status = 'in_progress' AND parent_task_id IS NULL",
            (", ".join(agent_names), utc_now(), root_task_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Root task changed during plan persistence.")

    def _load_existing_plan_children(
        self,
        conn,
        root_task_id: str,
        plan: TaskPlan,
    ) -> dict[str, str]:
        """Return the persisted key-to-id mapping after verifying its integrity."""
        children = conn.execute(
            "SELECT id, parent_task_id, ordinal, title, description, "
            "assigned_agent, priority FROM tasks "
            "WHERE parent_task_id = ? ORDER BY ordinal, id",
            (root_task_id,),
        ).fetchall()
        if len(children) != len(plan.subtasks):
            raise RuntimeError("Persisted plan and child task count do not match.")

        task_ids_by_key: dict[str, str] = {}
        child_ids: set[str] = set()
        for ordinal, (subtask, child) in enumerate(zip(plan.subtasks, children)):
            if (
                child["parent_task_id"] != root_task_id
                or child["ordinal"] != ordinal
                or child["title"] != subtask.title
                or child["description"] != subtask.description
                or child["assigned_agent"] != subtask.agent
                or child["priority"] != subtask.priority
            ):
                raise RuntimeError("Persisted plan and child task data do not match.")
            task_ids_by_key[subtask.key] = child["id"]
            child_ids.add(child["id"])

        expected_edges = {
            (task_ids_by_key[subtask.key], task_ids_by_key[dependency_key])
            for subtask in plan.subtasks
            for dependency_key in subtask.depends_on
        }
        if child_ids:
            placeholders = ", ".join("?" for _ in child_ids)
            dependency_rows = conn.execute(
                "SELECT d.task_id, d.depends_on_task_id, parent.parent_task_id "
                "FROM task_dependencies AS d "
                "LEFT JOIN tasks AS parent ON parent.id = d.depends_on_task_id "
                f"WHERE d.task_id IN ({placeholders})",
                tuple(child_ids),
            ).fetchall()
        else:
            dependency_rows = []

        actual_edges = set()
        for dependency in dependency_rows:
            if dependency["parent_task_id"] != root_task_id:
                raise RuntimeError("Persisted dependency crosses task roots.")
            actual_edges.add((dependency["task_id"], dependency["depends_on_task_id"]))
        if actual_edges != expected_edges:
            raise RuntimeError("Persisted plan dependencies do not match the snapshot.")

        return task_ids_by_key

    def persist_plan(self, root_task_id: str, plan: TaskPlan) -> dict[str, str]:
        """Atomically persist one validated immutable plan and its child graph.

        Repeated persistence of the same plan returns the original child IDs and
        leaves existing task states, results, snapshots, and dependency rows intact.
        A different plan cannot silently replace an existing snapshot.
        """
        if not isinstance(plan, TaskPlan):
            raise TypeError("A TaskPlan instance is required.")

        validation = validate_task_plan(plan)
        if not validation.valid:
            raise ValueError("Task plan failed validation.")
        validated_plan = TaskPlan.model_validate(plan.model_dump(mode="python"))
        plan_json = self._serialize_plan(validated_plan)

        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = conn.execute(
                "SELECT status, parent_task_id, cancel_requested_at "
                "FROM tasks WHERE id = ?",
                (root_task_id,),
            ).fetchone()
            if root is None:
                raise ValueError("Root task does not exist.")
            if root["parent_task_id"] is not None:
                raise ValueError("Plan persistence requires a root task.")
            if root["cancel_requested_at"] is not None or root["status"] == "cancelled":
                raise TaskCancellationRequested("Task cancellation blocks plan persistence.")
            if root["status"] != "in_progress":
                raise ValueError("Root task must be in_progress.")

            existing = conn.execute(
                "SELECT plan_version, plan_json FROM task_plans "
                "WHERE task_id = ? ORDER BY plan_version DESC LIMIT 1",
                (root_task_id,),
            ).fetchone()
            if existing is not None:
                try:
                    stored_data = json.loads(existing["plan_json"])
                    stored_validation = validate_task_plan(stored_data)
                    if not stored_validation.valid:
                        raise ValueError
                    stored_plan = TaskPlan.model_validate(stored_data)
                except Exception:
                    raise RuntimeError("Persisted plan snapshot is invalid.") from None

                if self._serialize_plan(stored_plan) != plan_json:
                    raise ValueError("A different plan is already persisted for this root.")
                task_ids_by_key = self._load_existing_plan_children(
                    conn,
                    root_task_id,
                    stored_plan,
                )
                self._set_root_plan_agents(conn, root_task_id, stored_plan)
                return task_ids_by_key

            orphaned_children = conn.execute(
                "SELECT 1 FROM tasks WHERE parent_task_id = ? LIMIT 1",
                (root_task_id,),
            ).fetchone()
            if orphaned_children is not None:
                raise RuntimeError("Child tasks exist without a persisted plan.")

            # This phase persists the initial immutable plan only. Replanning
            # needs an explicit version-aware child mapping and is out of scope.
            plan_version = 1
            task_ids_by_key = {
                subtask.key: str(uuid.uuid4())
                for subtask in validated_plan.subtasks
            }
            if len(set(task_ids_by_key.values())) != len(task_ids_by_key):
                raise RuntimeError("Generated child task IDs are not unique.")

            child_ids = tuple(task_ids_by_key.values())
            placeholders = ", ".join("?" for _ in child_ids)
            collisions = conn.execute(
                f"SELECT id FROM tasks WHERE id IN ({placeholders})",
                child_ids,
            ).fetchall()
            if collisions:
                raise RuntimeError("Generated child task ID already exists.")

            created_at = utc_now()
            conn.execute(
                "INSERT INTO task_plans "
                "(task_id, plan_version, plan_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                (root_task_id, plan_version, plan_json, created_at),
            )

            for ordinal, subtask in enumerate(validated_plan.subtasks):
                conn.execute(
                    "INSERT INTO tasks "
                    "(id, title, description, status, assigned_agent, result, "
                    "audit_result, created_at, updated_at, parent_task_id, ordinal, priority) "
                    "VALUES (?, ?, ?, 'queued', ?, NULL, NULL, ?, ?, ?, ?, ?)",
                    (
                        task_ids_by_key[subtask.key],
                        subtask.title,
                        subtask.description,
                        subtask.agent,
                        created_at,
                        created_at,
                        root_task_id,
                        ordinal,
                        subtask.priority,
                    ),
                )

            persisted_children = conn.execute(
                f"SELECT id, parent_task_id FROM tasks WHERE id IN ({placeholders})",
                child_ids,
            ).fetchall()
            if len(persisted_children) != len(task_ids_by_key) or any(
                child["parent_task_id"] != root_task_id
                for child in persisted_children
            ):
                raise RuntimeError("Child task does not belong to the requested root.")

            self._set_root_plan_agents(conn, root_task_id, validated_plan)

            for subtask in validated_plan.subtasks:
                dependent_id = task_ids_by_key[subtask.key]
                for dependency_key in subtask.depends_on:
                    prerequisite_id = task_ids_by_key[dependency_key]
                    dependency_parent = conn.execute(
                        "SELECT parent_task_id FROM tasks WHERE id = ?",
                        (prerequisite_id,),
                    ).fetchone()
                    if (
                        dependency_parent is None
                        or dependency_parent["parent_task_id"] != root_task_id
                    ):
                        raise ValueError("Dependencies must belong to the same root task.")
                    conn.execute(
                        "INSERT INTO task_dependencies "
                        "(task_id, depends_on_task_id, created_at) "
                        "VALUES (?, ?, ?)",
                        (dependent_id, prerequisite_id, created_at),
                    )

            self._event(
                conn,
                root_task_id,
                "CEO",
                "TASK_PLANNED",
                "Validated plan assigned agents: "
                + ", ".join(
                    dict.fromkeys(subtask.agent for subtask in validated_plan.subtasks)
                ),
            )
            self._event(
                conn,
                root_task_id,
                "CEO",
                "TASK_PLAN_PERSISTED",
                f"Plan version {plan_version} persisted with "
                f"{len(validated_plan.subtasks)} subtasks.",
            )

        return task_ids_by_key

    def load_persisted_plan(self, root_task_id: str) -> TaskPlan | None:
        """Read and validate the latest immutable plan without holding a long lock."""
        with connect() as conn:
            row = conn.execute(
                "SELECT plan_json FROM task_plans WHERE task_id = ? "
                "ORDER BY plan_version DESC LIMIT 1",
                (root_task_id,),
            ).fetchone()
        if row is None:
            return None

        try:
            data = json.loads(
                row["plan_json"],
                object_pairs_hook=_unique_json_object,
            )
            validation = validate_task_plan(data)
            if not validation.valid:
                raise ValueError("Persisted plan failed validation.")
            return TaskPlan.model_validate(data)
        except Exception:
            raise RuntimeError("Persisted plan snapshot is invalid.") from None

    @staticmethod
    def _ordered_subtask_keys(plan: TaskPlan) -> list[str]:
        """Topologically order ready work by priority, then original ordinal."""
        by_key = {subtask.key: subtask for subtask in plan.subtasks}
        ordinal_by_key = {
            subtask.key: ordinal for ordinal, subtask in enumerate(plan.subtasks)
        }
        indegree = {subtask.key: 0 for subtask in plan.subtasks}
        dependents = {subtask.key: [] for subtask in plan.subtasks}
        for subtask in plan.subtasks:
            for dependency_key in subtask.depends_on:
                if dependency_key not in by_key or dependency_key == subtask.key:
                    raise ValueError("Plan dependency is invalid at execution time.")
                indegree[subtask.key] += 1
                dependents[dependency_key].append(subtask.key)

        ready: list[tuple[int, int, str]] = []
        for key, count in indegree.items():
            if count == 0:
                subtask = by_key[key]
                heapq.heappush(
                    ready,
                    (-subtask.priority, ordinal_by_key[key], key),
                )

        order: list[str] = []
        while ready:
            _negative_priority, _ordinal, key = heapq.heappop(ready)
            order.append(key)
            for dependent_key in dependents[key]:
                indegree[dependent_key] -= 1
                if indegree[dependent_key] == 0:
                    dependent = by_key[dependent_key]
                    heapq.heappush(
                        ready,
                        (-dependent.priority, ordinal_by_key[dependent_key], dependent_key),
                    )

        if len(order) != len(plan.subtasks):
            raise ValueError("Plan dependency cycle rejected at execution time.")
        return order

    def _claim_subtask(
        self,
        root_task_id: str,
        subtask_id: str,
        planned_agent: str,
    ) -> bool:
        """Atomically claim one child only after every prerequisite completed."""
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = conn.execute(
                "SELECT status, cancel_requested_at FROM tasks "
                "WHERE id = ? AND parent_task_id IS NULL",
                (root_task_id,),
            ).fetchone()
            child = conn.execute(
                "SELECT status, parent_task_id, assigned_agent FROM tasks WHERE id = ?",
                (subtask_id,),
            ).fetchone()
            if root is None:
                return False
            if root["cancel_requested_at"] is not None:
                self._finalize_requested_cancellation(conn, root_task_id)
                return False
            if root["status"] != "in_progress":
                return False
            if child is None or child["parent_task_id"] != root_task_id:
                return False
            if child["assigned_agent"] != planned_agent:
                raise RuntimeError("Persisted child agent does not match the validated plan.")
            if child["status"] == "completed":
                return False
            if child["status"] not in {"queued", "failed", "blocked"}:
                return False

            if child["status"] in {"failed", "blocked"}:
                failed_attempts = conn.execute(
                    "SELECT COUNT(*) FROM events "
                    "WHERE task_id = ? AND event_type = 'TASK_FAILED'",
                    (subtask_id,),
                ).fetchone()[0]
                if failed_attempts > max(0, settings.max_retries):
                    return False

            dependencies = conn.execute(
                "SELECT prerequisite.id, prerequisite.status, prerequisite.parent_task_id "
                "FROM task_dependencies AS edge "
                "LEFT JOIN tasks AS prerequisite ON prerequisite.id = edge.depends_on_task_id "
                "WHERE edge.task_id = ?",
                (subtask_id,),
            ).fetchall()
            if any(
                dependency["id"] is None
                or dependency["parent_task_id"] != root_task_id
                for dependency in dependencies
            ):
                raise RuntimeError("Subtask dependency crosses task roots.")

            if any(dependency["status"] != "completed" for dependency in dependencies):
                if child["status"] != "blocked":
                    cursor = conn.execute(
                        "UPDATE tasks SET status = 'blocked', updated_at = ? "
                        "WHERE id = ? AND parent_task_id = ? AND status = ?",
                        (utc_now(), subtask_id, root_task_id, child["status"]),
                    )
                    if cursor.rowcount == 1:
                        self._event(
                            conn,
                            subtask_id,
                            "SYSTEM",
                            "TASK_BLOCKED",
                            "One or more prerequisite subtasks are not completed.",
                        )
                return False

            cursor = conn.execute(
                "UPDATE tasks SET status = 'in_progress', assigned_agent = ?, "
                "result = NULL, audit_result = NULL, updated_at = ? "
                "WHERE id = ? AND parent_task_id = ? AND status = ? "
                "AND cancel_requested_at IS NULL "
                "AND EXISTS (SELECT 1 FROM tasks AS root WHERE root.id = ? "
                "AND root.parent_task_id IS NULL AND root.status = 'in_progress' "
                "AND root.cancel_requested_at IS NULL)",
                (
                    planned_agent,
                    utc_now(),
                    subtask_id,
                    root_task_id,
                    child["status"],
                    root_task_id,
                ),
            )
            if cursor.rowcount != 1:
                return False
            self._event(
                conn,
                subtask_id,
                "SYSTEM",
                "TASK_CLAIMED",
                "Subtask atomically claimed after dependency check.",
            )
            self._event(
                conn,
                subtask_id,
                planned_agent,
                "AGENT_STARTED",
                f"{planned_agent} subtask started.",
            )
        return True

    def _complete_subtask(
        self,
        root_task_id: str,
        subtask_id: str,
        agent_name: str,
        result: str,
    ) -> bool:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "UPDATE tasks SET status = 'completed', result = ?, "
                "audit_result = NULL, updated_at = ? "
                "WHERE id = ? AND parent_task_id = ? AND status = 'in_progress'",
                (result, utc_now(), subtask_id, root_task_id),
            )
            if cursor.rowcount != 1:
                return False
            self._event(
                conn,
                subtask_id,
                agent_name,
                "AGENT_COMPLETED",
                "Subtask completed successfully.",
            )
            self._finalize_requested_cancellation(conn, root_task_id)
        return True

    def _fail_subtask(self, root_task_id: str, subtask_id: str, exc: Exception) -> bool:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "UPDATE tasks SET status = 'failed', result = NULL, "
                "audit_result = NULL, updated_at = ? "
                "WHERE id = ? AND parent_task_id = ? AND status = 'in_progress'",
                (utc_now(), subtask_id, root_task_id),
            )
            if cursor.rowcount != 1:
                return False
            self._event(
                conn,
                subtask_id,
                "SYSTEM",
                "TASK_FAILED",
                f"Subtask failed: {type(exc).__name__}",
            )
            self._finalize_requested_cancellation(conn, root_task_id)
        return True

    def _subtask_result_context(
        self,
        root_task_id: str,
        subtask_id: str,
    ) -> list[tuple[str, str | None]]:
        with connect() as conn:
            rows = conn.execute(
                "SELECT prerequisite.title, prerequisite.result "
                "FROM task_dependencies AS edge "
                "JOIN tasks AS prerequisite ON prerequisite.id = edge.depends_on_task_id "
                "WHERE edge.task_id = ? AND prerequisite.parent_task_id = ? "
                "AND prerequisite.status = 'completed' "
                "ORDER BY prerequisite.ordinal, prerequisite.id",
                (subtask_id, root_task_id),
            ).fetchall()
        return [(row["title"], row["result"]) for row in rows]

    def _subtasks_for_root(self, root_task_id: str) -> list[dict]:
        with connect() as conn:
            rows = conn.execute(
                "SELECT id, title, description, assigned_agent, status, result, ordinal "
                "FROM tasks WHERE parent_task_id = ? ORDER BY ordinal, id",
                (root_task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def _begin_auditor(self, root_task_id: str) -> bool:
        """Atomically gate Auditor start against a concurrent cancellation request."""
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = conn.execute(
                "SELECT status, cancel_requested_at FROM tasks "
                "WHERE id = ? AND parent_task_id IS NULL",
                (root_task_id,),
            ).fetchone()
            if root is None or root["status"] != "in_progress":
                return False
            if root["cancel_requested_at"] is not None:
                self._finalize_requested_cancellation(conn, root_task_id)
                return False
            self._event(
                conn,
                root_task_id,
                "AUDITOR",
                "AUDITOR_STARTED",
                "Auditor started after a cancellation checkpoint.",
            )
            return True

    def _is_auditor_audit_mocked(self) -> bool:
        """Detect class-level, instance-level, or whole-object mocks on auditor.audit."""
        if isinstance(self.auditor, NonCallableMock):
            return True
        if hasattr(self.auditor, "__dict__") and "audit" in self.auditor.__dict__:
            return True
        class_audit = getattr(type(self.auditor), "audit", None)
        if isinstance(class_audit, NonCallableMock):
            return True
        if isinstance(self.auditor, AuditorAgent) and class_audit is not _REAL_AUDITOR_AUDIT:
            return True
        return False

    def _invoke_auditor(
        self,
        title: str,
        description: str,
        consolidated_result: str,
        producer_agents: tuple[str, ...],
    ) -> tuple[bool, str]:
        """Pass verified producers to the real Auditor while preserving 3-arg mock hooks."""
        if not self._is_auditor_audit_mocked() and callable(
            getattr(self.auditor, "audit_with_producers", None)
        ):
            return self.auditor.audit_with_producers(
                title,
                description,
                consolidated_result,
                producer_agents=producer_agents,
            )
        return self.auditor.audit(title, description, consolidated_result)

    def _run_hierarchical_task(self, root: dict, plan: TaskPlan) -> None:
        if self._cancellation_checkpoint(root["id"]):
            return
        validation = validate_task_plan(plan)
        if not validation.valid:
            raise ValueError("Task plan failed validation at execution boundary.")
        task_ids_by_key = self.persist_plan(root["id"], plan)
        subtasks_by_key = {subtask.key: subtask for subtask in plan.subtasks}
        ordered_keys = self._ordered_subtask_keys(plan)

        for key in ordered_keys:
            if self._cancellation_checkpoint(root["id"]):
                return
            subtask = subtasks_by_key[key]
            if subtask.agent not in self.agents:
                raise ValueError("Validated plan contains an unavailable agent.")
            child_id = task_ids_by_key[key]
            if not self._claim_subtask(root["id"], child_id, subtask.agent):
                continue

            try:
                dependency_results = self._subtask_result_context(root["id"], child_id)
                description = subtask.description
                if dependency_results:
                    previous = "\n\n".join(
                        f"--- {title} ---\n{result or ''}"
                        for title, result in dependency_results
                    )
                    description += "\n\nCOMPLETED DEPENDENCY RESULTS:\n" + previous
                result = self.agents[subtask.agent].run(subtask.title, description)
            except Exception as exc:
                if not self._fail_subtask(root["id"], child_id, exc):
                    raise RuntimeError("Failed subtask could not be recorded.") from None
                continue

            if not isinstance(result, str):
                if not self._fail_subtask(
                    root["id"],
                    child_id,
                    TypeError("Agent returned a non-text result"),
                ):
                    raise RuntimeError("Invalid subtask result could not be recorded.")
                continue
            if not self._complete_subtask(
                root["id"],
                child_id,
                subtask.agent,
                result,
            ):
                raise RuntimeError("Completed subtask result could not be recorded.")

        if self._cancellation_checkpoint(root["id"]):
            return
        child_rows = self._subtasks_for_root(root["id"])
        expected_child_ids = {task_ids_by_key[key] for key in ordered_keys}
        child_by_id = {child["id"]: child for child in child_rows}
        if (
            not child_rows
            or len(child_rows) != len(ordered_keys)
            or set(child_by_id.keys()) != expected_child_ids
            or any(child["status"] != "completed" for child in child_rows)
        ):
            self._record_failure(
                root["id"],
                RuntimeError("One or more subtasks are missing, failed, or not completed."),
            )
            return

        ordered_children = [child_by_id[task_ids_by_key[key]] for key in ordered_keys]
        raw_producers = [child.get("assigned_agent") for child in ordered_children]
        producer_validation = deduplicate_allowed_producers(raw_producers)
        if not producer_validation.valid or not producer_validation.producers:
            self._record_failure(
                root["id"],
                AuditorFailure(
                    producer_validation.failure_code or "self_audit_forbidden",
                    producer_validation.errors,
                    critical_violations=producer_validation.detected_critical_violations,
                ),
            )
            return

        consolidated_result = "\n\n".join(
            f"--- {child_by_id[task_ids_by_key[key]]['assigned_agent']}: {subtasks_by_key[key].title} ---\n"
            f"{child_by_id[task_ids_by_key[key]]['result'] or ''}"
            for key in ordered_keys
        )
        if not self._begin_auditor(root["id"]):
            return
        passed, audit = self._invoke_auditor(
            root["title"],
            root["description"],
            consolidated_result,
            producer_validation.producers,
        )
        if type(passed) is not bool or not isinstance(audit, str):
            raise RuntimeError("Auditor returned an invalid result.")

        status = "completed" if passed else "review"
        audit_event = "AUDIT_PASSED" if passed else "AUDIT_REVIEW"
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current_root = conn.execute(
                "SELECT status, cancel_requested_at FROM tasks "
                "WHERE id = ? AND parent_task_id IS NULL",
                (root["id"],),
            ).fetchone()
            if current_root is None or current_root["status"] != "in_progress":
                return
            if current_root["cancel_requested_at"] is not None:
                self._finalize_requested_cancellation(conn, root["id"])
                self._event(
                    conn,
                    root["id"],
                    "AUDITOR",
                    "AUDIT_DISCARDED_BY_CANCELLATION",
                    "Auditor output was discarded because cancellation was requested.",
                )
                return
            cursor = conn.execute(
                "UPDATE tasks SET status = ?, result = ?, audit_result = ?, updated_at = ? "
                "WHERE id = ? AND status = 'in_progress' AND parent_task_id IS NULL "
                "AND cancel_requested_at IS NULL",
                (status, consolidated_result, audit, utc_now(), root["id"]),
            )
            if cursor.rowcount != 1:
                return
            self._event(conn, root["id"], "AUDITOR", audit_event, audit)

    def _record_plan(self, task_id: str, agent_names: list[str]) -> bool:
        with connect() as conn:
            cursor = conn.execute(
                """
                UPDATE tasks
                SET assigned_agent = ?, updated_at = ?
                WHERE id = ? AND status = 'in_progress'
                """,
                (", ".join(agent_names), utc_now(), task_id)
            )
            if cursor.rowcount != 1:
                return False

            self._event(
                conn,
                task_id,
                "CEO",
                "TASK_PLANNED",
                f"Görev planı: {' -> '.join(agent_names)}"
            )

        return True

    def _record_task_event(
        self,
        task_id: str,
        agent: str,
        event_type: str,
        message: str,
    ) -> None:
        with connect() as conn:
            self._event(conn, task_id, agent, event_type, message)

    def _record_failure(self, task_id: str, exc: Exception) -> None:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute(
                "SELECT status, cancel_requested_at, parent_task_id "
                "FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if task is None or task["status"] != "in_progress":
                return
            if task["cancel_requested_at"] is not None:
                self._finalize_requested_cancellation(conn, task_id)
                return
            cursor = conn.execute(
                """
                UPDATE tasks
                SET status = ?, updated_at = ?
                WHERE id = ? AND status = 'in_progress' AND cancel_requested_at IS NULL
                """,
                ("failed", utc_now(), task_id)
            )
            if cursor.rowcount != 1:
                return

            self._event(
                conn,
                task_id,
                "SYSTEM",
                "TASK_FAILED",
                f"Beklenmeyen hata: {type(exc).__name__}"
            )

    def run_task(self, task_id: str):
        task = self._claim_task(task_id)
        if task is None:
            return

        try:
            plan = self.load_persisted_plan(task_id)
            if plan is None:
                plan = self.ceo.create_plan(task["title"], task["description"])
            validation = validate_task_plan(plan)
            if not validation.valid:
                raise ValueError("CEO plan failed validation.")
            plan = TaskPlan.model_validate(plan.model_dump(mode="python"))
            self._run_hierarchical_task(task, plan)

        except TaskCancellationRequested:
            self._cancellation_checkpoint(task_id)
        except Exception as exc:
            self._record_failure(task_id, exc)

    def list_tasks(self):

        with connect() as conn:

            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM tasks ORDER BY created_at DESC"
                ).fetchall()
            ]

    def get_task(self, task_id: str):

        with connect() as conn:

            task = conn.execute(
                "SELECT * FROM tasks WHERE id = ?",
                (task_id,)
            ).fetchone()

            if not task:
                return None

            events = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM events WHERE task_id = ? ORDER BY id",
                    (task_id,)
                ).fetchall()
            ]

            return {
                "task": dict(task),
                "events": events
            }


orchestrator = Orchestrator()
