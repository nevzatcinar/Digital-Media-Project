from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models import SubTaskPlan, TaskPlan
from app.plan_validation import validate_task_plan


def _subtask(
    key: str,
    *,
    agent: str = "CTO",
    priority: int = 50,
    depends_on: list[str] | None = None,
) -> dict:
    return {
        "key": key,
        "title": f"Task {key}",
        "description": f"Description for {key}",
        "agent": agent,
        "priority": priority,
        "depends_on": depends_on or [],
    }


def _plan(*subtasks: dict) -> dict:
    return {"subtasks": list(subtasks)}


def test_valid_plan_returns_stable_topological_order():
    result = validate_task_plan(
        _plan(
            _subtask("publish", depends_on=["verify"]),
            _subtask("verify", depends_on=["research"], agent="RESEARCH"),
            _subtask("research", agent="RESEARCH"),
        )
    )

    assert result.valid
    assert result.errors == []
    assert result.topological_order == ["research", "verify", "publish"]


def test_single_subtask_plan_is_valid():
    plan = TaskPlan.model_validate(_plan(_subtask("only")))

    result = validate_task_plan(plan)

    assert result.valid
    assert result.topological_order == ["only"]


def test_eight_subtasks_are_accepted():
    result = validate_task_plan(_plan(*(_subtask(f"task-{i}") for i in range(8))))

    assert result.valid
    assert len(result.topological_order) == 8


def test_nine_subtasks_are_rejected():
    result = validate_task_plan(_plan(*(_subtask(f"task-{i}") for i in range(9))))

    assert not result.valid
    assert any("at most 8" in error for error in result.errors)


@pytest.mark.parametrize(
    "subtasks",
    [[], [_subtask("   ")], [{**_subtask("valid"), "title": " "}],
     [{**_subtask("valid"), "description": "\t"}]],
    ids=["empty-plan", "blank-key", "blank-title", "blank-description"],
)
def test_empty_plan_or_blank_required_text_is_rejected(subtasks):
    result = validate_task_plan(_plan(*subtasks))

    assert not result.valid
    assert result.errors


def test_duplicate_task_keys_are_rejected():
    result = validate_task_plan(_plan(_subtask("same"), _subtask("same")))

    assert not result.valid
    assert any("duplicate task key" in error for error in result.errors)


def test_unknown_agent_is_rejected():
    result = validate_task_plan(_plan(_subtask("work", agent="INTERN")))

    assert not result.valid
    assert any("executor is not allowed" in error for error in result.errors)


@pytest.mark.parametrize("agent", ["CEO", "AUDITOR"])
def test_ceo_and_auditor_cannot_execute_subtasks(agent):
    result = validate_task_plan(_plan(_subtask("work", agent=agent)))

    assert not result.valid
    assert any("executor is not allowed" in error for error in result.errors)


def test_missing_dependency_is_rejected():
    result = validate_task_plan(
        _plan(_subtask("work", depends_on=["not-in-plan"]))
    )

    assert not result.valid
    assert any("dependency does not exist" in error for error in result.errors)


def test_self_dependency_is_rejected():
    result = validate_task_plan(_plan(_subtask("work", depends_on=["work"])))

    assert not result.valid
    assert any("self-dependency" in error for error in result.errors)


def test_indirect_dependency_cycle_is_rejected():
    result = validate_task_plan(
        _plan(
            _subtask("A", depends_on=["B"]),
            _subtask("B", depends_on=["C"]),
            _subtask("C", depends_on=["A"]),
        )
    )

    assert not result.valid
    assert any("contains a cycle" in error for error in result.errors)


def test_invalid_priority_is_rejected_by_model_and_validator():
    with pytest.raises(ValidationError):
        SubTaskPlan.model_validate(_subtask("work", priority=101))

    result = validate_task_plan(_plan(_subtask("work", priority=-1)))

    assert not result.valid
    assert any("priority" in error for error in result.errors)


def test_independent_subtasks_are_accepted_in_input_order():
    result = validate_task_plan(
        _plan(
            _subtask("first", priority=100),
            _subtask("second", agent="CREATIVE", priority=0),
        )
    )

    assert result.valid
    assert result.topological_order == ["first", "second"]


def test_repeated_dependency_reference_is_rejected():
    result = validate_task_plan(
        _plan(_subtask("base"), _subtask("work", depends_on=["base", "base"]))
    )

    assert not result.valid
    assert any("duplicate dependency" in error for error in result.errors)


def test_whitespace_in_task_key_is_normalized():
    result = validate_task_plan(_plan(_subtask("  research  ")))

    assert result.valid
    assert result.topological_order == ["research"]


def test_keys_that_collide_after_normalization_are_rejected():
    result = validate_task_plan(
        _plan(_subtask("research"), _subtask("  research  "))
    )

    assert not result.valid
    assert any("duplicate task key" in error for error in result.errors)


def test_whitespace_in_dependency_key_is_normalized():
    result = validate_task_plan(
        _plan(
            _subtask("research"),
            _subtask("write", depends_on=["  research  "]),
        )
    )

    assert result.valid
    assert result.topological_order == ["research", "write"]


def test_modified_task_plan_instance_is_revalidated():
    plan = TaskPlan.model_validate(_plan(_subtask("work")))
    plan.subtasks[0].priority = 101

    result = validate_task_plan(plan)

    assert not result.valid
    assert any("priority" in error for error in result.errors)


def test_validation_errors_are_bounded_and_do_not_echo_plan_values():
    secret_field = "PRIVATE_PLAN_FIELD_VALUE"
    secret_value = "PRIVATE_PLAN_CONTENT_VALUE"
    malformed_subtasks = []
    for index in range(8):
        item = _subtask(f"task-{index}", priority=50)
        item.update(
            {
                "title": "",
                "description": "",
                "agent": "",
                "priority": secret_value,
                f"{secret_field}-{index}": "untrusted-extra-value",
            }
        )
        malformed_subtasks.append(item)

    result = validate_task_plan(_plan(*malformed_subtasks))

    assert not result.valid
    assert len(result.errors) == 20
    assert all(len(error) <= 200 for error in result.errors)
    combined_errors = " ".join(result.errors)
    assert secret_field not in combined_errors
    assert secret_value not in combined_errors


def test_unexpected_validator_failure_returns_generic_safe_error():
    class BrokenMapping(dict):
        def items(self):
            raise RuntimeError("PRIVATE_PLAN_CONTENT_VALUE")

    result = validate_task_plan(BrokenMapping())

    assert not result.valid
    assert result.errors == ["plan: validation failed"]
