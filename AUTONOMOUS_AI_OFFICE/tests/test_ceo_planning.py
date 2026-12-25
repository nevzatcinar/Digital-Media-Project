from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import patch

import pytest

from app import database
from app.agents.ceo import CEOAgent, CEOPlanningFailure
from app.config import settings
from app.llm.ollama_client import OllamaClientError
from app.models import TaskPlan
from app.orchestrator import Orchestrator


def _plan_json(*subtasks: dict[str, object]) -> str:
    import json

    return json.dumps({"subtasks": list(subtasks)})


def _subtask(
    key: str = "research",
    *,
    agent: str = "RESEARCH",
    depends_on: list[str] | None = None,
) -> dict[str, object]:
    return {
        "key": key,
        "title": f"{key.title()} work",
        "description": f"Complete the {key} work item.",
        "agent": agent,
        "priority": 50,
        "depends_on": depends_on or [],
    }


def test_create_plan_returns_validated_structured_plan_and_requests_schema() -> None:
    response = _plan_json(
        _subtask("research", depends_on=[]),
        _subtask("creative", agent="CREATIVE", depends_on=["research"]),
    )

    with patch("app.agents.ceo.ollama_client.generate", return_value=response) as generate:
        plan = CEOAgent().create_plan("Prepare a brief", "Research then draft a brief")

    assert isinstance(plan, TaskPlan)
    assert [item.key for item in plan.subtasks] == ["research", "creative"]
    assert [item.agent for item in plan.subtasks] == ["RESEARCH", "CREATIVE"]
    assert generate.call_args.kwargs["response_format"] == TaskPlan.model_json_schema()


@pytest.mark.parametrize(
    ("response", "expected_code"),
    [
        ("not-json", "malformed_json"),
        ('{"subtasks":[{"key":"x"}]}', "invalid_plan"),
        (_plan_json(_subtask(agent="CEO")), "invalid_plan"),
        (
            _plan_json(
                _subtask("a", depends_on=["c"]),
                _subtask("b", depends_on=["a"]),
                _subtask("c", depends_on=["b"]),
            ),
            "invalid_plan",
        ),
    ],
)
def test_create_plan_rejects_malformed_or_invalid_plans(
    response: str, expected_code: str
) -> None:
    with patch("app.agents.ceo.ollama_client.generate", return_value=response):
        with pytest.raises(CEOPlanningFailure) as raised:
            CEOAgent().create_plan("Task", "Description")

    assert raised.value.code == expected_code
    assert "Task" not in str(raised.value)
    assert "Description" not in str(raised.value)


@pytest.mark.parametrize(
    ("error_code", "expected_code"),
    [("unavailable", "ollama_unavailable"), ("timeout", "ollama_timeout")],
)
def test_create_plan_converts_ollama_failures_to_controlled_errors(
    error_code: str, expected_code: str
) -> None:
    with patch(
        "app.agents.ceo.ollama_client.generate",
        side_effect=OllamaClientError(error_code, "sensitive transport detail"),
    ):
        with pytest.raises(CEOPlanningFailure) as raised:
            CEOAgent().create_plan("Task", "Description")

    assert raised.value.code == expected_code
    assert "sensitive transport detail" not in str(raised.value)
    assert all(len(item) <= 200 for item in raised.value.diagnostics)


@pytest.mark.parametrize("response", ["", "  \n"])
def test_create_plan_rejects_empty_response(response: str) -> None:
    with patch("app.agents.ceo.ollama_client.generate", return_value=response):
        with pytest.raises(CEOPlanningFailure) as raised:
            CEOAgent().create_plan("Task", "Description")

    assert raised.value.code == "empty_response"


def test_plan_compatibility_adapter_uses_structured_plan_without_keyword_fallback() -> None:
    response = _plan_json(_subtask("first"), _subtask("second", agent="CTO"))
    with patch("app.agents.ceo.ollama_client.generate", return_value=response):
        assert CEOAgent().plan("Python API", "Build an API") == ["RESEARCH", "CTO"]

    with patch(
        "app.agents.ceo.ollama_client.generate",
        side_effect=OllamaClientError("unavailable", "hidden detail"),
    ):
        with pytest.raises(CEOPlanningFailure):
            CEOAgent().route("Python API", "Build an API")


def test_planning_failure_does_not_execute_subtasks(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "office-test.sqlite3"))
    database.init_db()
    office = Orchestrator()
    task_id = office.create_task("Task title", "Task description")

    with patch(
        "app.agents.ceo.ollama_client.generate",
        side_effect=OllamaClientError("unavailable", "hidden detail"),
    ), patch("app.orchestrator.CTOAgent.run") as cto, patch(
        "app.orchestrator.ResearchAgent.run"
    ) as research, patch("app.orchestrator.CreativeAgent.run") as creative, patch(
        "app.orchestrator.AuditorAgent.audit"
    ) as auditor:
        office.run_task(task_id)

    cto.assert_not_called()
    research.assert_not_called()
    creative.assert_not_called()
    auditor.assert_not_called()
    assert office.get_task(task_id)["task"]["status"] == "failed"


def test_ceo_module_has_no_shell_or_codex_execution_capability() -> None:
    source_path = Path(__file__).parents[1] / "app" / "agents" / "ceo.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported_names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            imported_names.add(module)
            imported_names.update(f"{module}.{alias.name}" for alias in node.names)
    called_attributes = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }

    assert not any(
        "subprocess" in name or "codex_bridge" in name
        for name in imported_names
    )
    assert not {
        "system",
        "popen",
        "run",
        "call",
        "Popen",
        "exec",
        "create_subprocess_shell",
        "create_subprocess_exec",
    } & called_attributes
    assert not {
        "app.security.permissions",
        "app.database",
        "sqlite3",
    } & imported_names
