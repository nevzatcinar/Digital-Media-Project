"""Deterministic validation for untrusted, structured task plans."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from app.models import (
    SUBTASK_AGENT_ALLOWLIST,
    PlanValidationResult,
    TaskPlan,
)

MAX_VALIDATION_ERRORS = 20
MAX_VALIDATION_ERROR_LENGTH = 200
_SAFE_LOCATION_PARTS = frozenset(
    {"subtasks", "key", "title", "description", "agent", "priority", "depends_on"}
)


def _safe_location(location: tuple[object, ...]) -> str:
    parts = []
    for part in location:
        if isinstance(part, int):
            parts.append(str(part))
        elif isinstance(part, str) and part in _SAFE_LOCATION_PARTS:
            parts.append(part)
        else:
            parts.append("field")
    return ".".join(parts) or "plan"


def _safe_pydantic_message(error_type: str, location: str) -> str:
    if error_type in {"mapping_type", "model_type", "model_attributes_type"}:
        return "validation failed"
    if location == "subtasks":
        if error_type == "too_short":
            return "at least one subtask is required"
        if error_type == "too_long":
            return "at most 8 subtasks are allowed"
    if location.endswith(".priority"):
        if error_type == "greater_than_equal":
            return "priority must be at least 0"
        if error_type == "less_than_equal":
            return "priority must be at most 100"
        if error_type in {"int_type", "int_parsing"}:
            return "priority must be an integer"
    if error_type == "missing":
        return "required field is missing"
    if error_type in {"too_short", "string_too_short", "value_error"}:
        return "required text is empty or invalid"
    if error_type in {"too_long", "string_too_long"}:
        return "field exceeds the allowed length"
    if error_type == "extra_forbidden":
        return "unexpected field is not allowed"
    if error_type == "list_type":
        return "field must be a list"
    return "field validation failed"


def _bounded_errors(errors: list[str]) -> list[str]:
    return [error[:MAX_VALIDATION_ERROR_LENGTH] for error in errors[:MAX_VALIDATION_ERRORS]]


def _invalid_result(errors: list[str]) -> PlanValidationResult:
    return PlanValidationResult(valid=False, errors=_bounded_errors(errors))


def _model_validation_errors(exc: ValidationError) -> list[str]:
    safe_errors = []
    for error in exc.errors(include_input=False)[:MAX_VALIDATION_ERRORS]:
        location = _safe_location(error.get("loc", ()))
        message = _safe_pydantic_message(error.get("type", ""), location)
        safe_errors.append(f"{location}: {message}")
    return safe_errors or ["plan: validation failed"]


def validate_task_plan(plan: TaskPlan | Mapping[str, Any]) -> PlanValidationResult:
    """Validate the model shape, executor allowlist, and dependency DAG.

    Error messages intentionally contain locations and rule descriptions only;
    they do not echo untrusted plan values.
    """
    try:
        # Re-parse model instances as well: Pydantic models are mutable by default,
        # so their fields may have changed since initial construction.
        raw_plan = plan.model_dump(mode="python") if isinstance(plan, TaskPlan) else plan
        candidate = TaskPlan.model_validate(raw_plan)
    except ValidationError as exc:
        return _invalid_result(_model_validation_errors(exc))
    except Exception:
        return _invalid_result(["plan: validation failed"])

    try:
        subtasks = candidate.subtasks
        errors: list[str] = []
        first_index_by_key: dict[str, int] = {}
        duplicate_keys = False

        for index, subtask in enumerate(subtasks):
            if subtask.key in first_index_by_key:
                errors.append(f"subtasks.{index}.key: duplicate task key")
                duplicate_keys = True
            else:
                first_index_by_key[subtask.key] = index

            if subtask.agent not in SUBTASK_AGENT_ALLOWLIST:
                errors.append(f"subtasks.{index}.agent: executor is not allowed")

        if not duplicate_keys:
            keys = set(first_index_by_key)
            indegree = {key: 0 for key in first_index_by_key}
            dependents = {key: [] for key in first_index_by_key}

            for index, subtask in enumerate(subtasks):
                seen_dependencies: set[str] = set()
                for dependency in subtask.depends_on:
                    if dependency in seen_dependencies:
                        errors.append(
                            f"subtasks.{index}.depends_on: duplicate dependency"
                        )
                        continue
                    seen_dependencies.add(dependency)

                    if dependency == subtask.key:
                        errors.append(
                            f"subtasks.{index}.depends_on: self-dependency is not allowed"
                        )
                    elif dependency not in keys:
                        errors.append(
                            f"subtasks.{index}.depends_on: dependency does not exist"
                        )
                    else:
                        indegree[subtask.key] += 1
                        dependents[dependency].append(subtask.key)

            ready = deque(
                key for key in first_index_by_key if indegree[key] == 0
            )
            topological_order: list[str] = []
            while ready:
                key = ready.popleft()
                topological_order.append(key)
                for dependent in dependents[key]:
                    indegree[dependent] -= 1
                    if indegree[dependent] == 0:
                        ready.append(dependent)

            if len(topological_order) != len(first_index_by_key):
                errors.append("dependency graph contains a cycle")
        else:
            topological_order = []

        if errors:
            return _invalid_result(errors)
        return PlanValidationResult(
            valid=True,
            errors=[],
            topological_order=topological_order,
        )
    except Exception:
        return _invalid_result(["plan: validation failed"])
