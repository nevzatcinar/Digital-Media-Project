"""Stage 3 tests for Orchestrator producer collection, deduplication, and Auditor handoff."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import httpx
import pytest

from app import database
from app.agents.auditor import AuditorAgent
from app.config import settings
from app.llm.ollama_client import OllamaClient
from app.models import TaskPlan
from app.orchestrator import Orchestrator


def _subtask(
    key: str,
    agent: str = "CTO",
    priority: int = 50,
    depends_on: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "title": f"{key} subtask",
        "description": f"Execute {key} work item safely.",
        "agent": agent,
        "priority": priority,
        "depends_on": depends_on or [],
    }


def _plan(*subtasks: dict[str, Any]) -> TaskPlan:
    return TaskPlan.model_validate({"subtasks": list(subtasks)})


def _office(tmp_path, monkeypatch) -> tuple[Orchestrator, str]:
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "stage3.db"))
    database.init_db()
    office = Orchestrator()
    root_id = office.create_task("Stage 3 Root Task", "Verify producer provenance end-to-end.")
    return office, root_id


def _offline_ollama_client(chat_responses: list[str]) -> tuple[OllamaClient, list[str]]:
    show_bytes = json.dumps(
        {
            "details": {"family": "qwen2", "format": "gguf"},
            "model_info": {
                "general.architecture": "qwen2",
                "qwen2.context_length": 32768,
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")
    pending = iter(chat_responses)
    endpoints: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        endpoints.append(request.url.path)
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(len(show_bytes)),
                },
                stream=httpx.ByteStream(show_bytes),
            )
        chat_bytes = json.dumps(
            {"message": {"role": "assistant", "content": next(pending)}},
            ensure_ascii=False,
        ).encode("utf-8")
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(chat_bytes)),
            },
            stream=httpx.ByteStream(chat_bytes),
        )

    client = OllamaClient(transport_factory=lambda: httpx.MockTransport(handler))
    client.model = "qwen2.5:3b"
    return client, endpoints


def _approved_audit_json(score: int = 92) -> str:
    return json.dumps(
        {
            "decision": "approved",
            "score": score,
            "summary": "Üretici doğrulaması ve kalite denetimi geçti.",
            "issues": [],
            "security_and_feasibility_notes": ["Tüm kontroller doğrulandı."],
            "recommended_actions": [],
            "critical_violations": [],
        },
        ensure_ascii=False,
    )


# 1. CTO üreticisinin doğru aktarılması + 12. Gerçek Auditor'a üretici listesinin ulaşması
def test_single_cto_producer_forwarded_and_verified_by_real_auditor(tmp_path, monkeypatch) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("build", "CTO", 80)))
    office.agents["CTO"].run = Mock(return_value="CTO teknik çıktısı")

    client, endpoints = _offline_ollama_client([_approved_audit_json()])
    real_auditor = AuditorAgent(client=client)
    captured_producers: list[tuple[str, ...]] = []
    original_audit_with_producers = real_auditor.audit_with_producers

    def spy_audit_with_producers(title, description, result, *, producer_agents, **kwargs):
        captured_producers.append(tuple(producer_agents))
        return original_audit_with_producers(
            title, description, result, producer_agents=producer_agents, **kwargs
        )

    real_auditor.audit_with_producers = spy_audit_with_producers  # type: ignore[method-assign]
    office.auditor = real_auditor

    office.run_task(root_id)

    item = office.get_task(root_id)
    assert item is not None
    assert item["task"]["status"] == "completed"
    assert captured_producers == [("CTO",)]
    assert "Üretici Doğrulaması: Doğrulandı." in (item["task"]["audit_result"] or "")
    assert "Üretici Doğrulaması: Belirtilmedi" not in (item["task"]["audit_result"] or "")
    assert endpoints == ["/api/show", "/api/chat"]


# 2. Birden fazla farklı üreticinin yürütme sırasıyla doğru aktarılması
def test_multiple_distinct_producers_forwarded_in_execution_order(tmp_path, monkeypatch) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(
        return_value=_plan(
            _subtask("step1", "RESEARCH", 90),
            _subtask("step2", "CTO", 80, depends_on=["step1"]),
            _subtask("step3", "CREATIVE", 70, depends_on=["step2"]),
        )
    )
    office.agents["RESEARCH"].run = Mock(return_value="Araştırma bulguları")
    office.agents["CTO"].run = Mock(return_value="Mimari tasarım")
    office.agents["CREATIVE"].run = Mock(return_value="Sunum metni")

    client, _endpoints = _offline_ollama_client([_approved_audit_json()])
    real_auditor = AuditorAgent(client=client)
    captured: list[tuple[str, ...]] = []
    orig = real_auditor.audit_with_producers

    def spy(title, description, result, *, producer_agents, **kwargs):
        captured.append(tuple(producer_agents))
        return orig(title, description, result, producer_agents=producer_agents, **kwargs)

    real_auditor.audit_with_producers = spy  # type: ignore[method-assign]
    office.auditor = real_auditor

    office.run_task(root_id)

    item = office.get_task(root_id)
    assert item["task"]["status"] == "completed"
    assert captured == [("RESEARCH", "CTO", "CREATIVE")]
    assert "Üretici Doğrulaması: Doğrulandı." in item["task"]["audit_result"]


# 3. Tekrarlanan üreticilerin AŞAMA 1 kuralına göre tekilleştirilmesi
def test_duplicate_subtask_producers_are_deduplicated_preserving_first_order(
    tmp_path, monkeypatch
) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(
        return_value=_plan(
            _subtask("cto_first", "CTO", 90),
            _subtask("res_mid", "RESEARCH", 80, depends_on=["cto_first"]),
            _subtask("cto_second", "CTO", 70, depends_on=["res_mid"]),
        )
    )
    office.agents["CTO"].run = Mock(side_effect=["İlk CTO çıktısı", "İkinci CTO çıktısı"])
    office.agents["RESEARCH"].run = Mock(return_value="Araştırma çıktısı")

    client, _endpoints = _offline_ollama_client([_approved_audit_json()])
    real_auditor = AuditorAgent(client=client)
    captured: list[tuple[str, ...]] = []
    orig = real_auditor.audit_with_producers

    def spy(title, description, result, *, producer_agents, **kwargs):
        captured.append(tuple(producer_agents))
        return orig(title, description, result, producer_agents=producer_agents, **kwargs)

    real_auditor.audit_with_producers = spy  # type: ignore[method-assign]
    office.auditor = real_auditor

    office.run_task(root_id)

    item = office.get_task(root_id)
    assert item["task"]["status"] == "completed"
    assert captured == [("CTO", "RESEARCH")]
    assert "Üretici Doğrulaması: Doğrulandı." in item["task"]["audit_result"]


# 4-7 & 9. CEO, AUDITOR, bilinmeyen, boş/None assigned_agent reddi ve Auditor çağrılmaması
@pytest.mark.parametrize(
    "tampered_agent",
    ["CEO", "AUDITOR", "UNKNOWN", "", None],
)
def test_disallowed_or_missing_db_assigned_agent_fails_before_auditor(
    tmp_path, monkeypatch, tampered_agent: str | None
) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("only", "CTO", 50)))

    def run_and_corrupt_db(*_args):
        return "CTO çıktısı"

    office.agents["CTO"].run = Mock(side_effect=run_and_corrupt_db)
    original_complete = office._complete_subtask

    def complete_then_tamper(root_task_id, subtask_id, agent_name, result):
        ok = original_complete(root_task_id, subtask_id, agent_name, result)
        with database.connect() as conn:
            conn.execute(
                "UPDATE tasks SET assigned_agent = ? WHERE id = ?",
                (tampered_agent, subtask_id),
            )
        return ok

    office._complete_subtask = complete_then_tamper  # type: ignore[method-assign]
    client, endpoints = _offline_ollama_client([_approved_audit_json()])
    office.auditor = AuditorAgent(client=client)

    office.run_task(root_id)

    item = office.get_task(root_id)
    event_types = [event["event_type"] for event in item["events"]]
    assert item["task"]["status"] == "failed"
    assert "TASK_FAILED" in event_types
    assert "AUDITOR_STARTED" not in event_types
    assert endpoints == []  # Auditor LLM /api/show veya /api/chat hiç çağrılmadı


# 8 & 9. Eksik veya tamamlanmamış alt görev kaydının reddedilmesi ve Auditor çağrılmaması
@pytest.mark.parametrize("corruption_mode", ["missing_row", "incomplete_status"])
def test_missing_or_incomplete_subtask_record_blocks_auditor(
    tmp_path, monkeypatch, corruption_mode: str
) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(
        return_value=_plan(
            _subtask("first", "CTO", 80),
            _subtask("second", "RESEARCH", 70, depends_on=["first"]),
        )
    )
    office.agents["CTO"].run = Mock(return_value="CTO çıktısı")
    office.agents["RESEARCH"].run = Mock(return_value="Research çıktısı")

    original_subtasks_for_root = office._subtasks_for_root

    def tampered_subtasks_for_root(task_id: str) -> list[dict]:
        rows = original_subtasks_for_root(task_id)
        if corruption_mode == "missing_row":
            return rows[:1]
        rows[-1]["status"] = "in_progress"
        return rows

    office._subtasks_for_root = tampered_subtasks_for_root  # type: ignore[method-assign]
    client, endpoints = _offline_ollama_client([_approved_audit_json()])
    office.auditor = AuditorAgent(client=client)

    office.run_task(root_id)

    item = office.get_task(root_id)
    event_types = [event["event_type"] for event in item["events"]]
    assert item["task"]["status"] == "failed"
    assert "TASK_FAILED" in event_types
    assert "AUDITOR_STARTED" not in event_types
    assert endpoints == []


# 10. İptal kontrolünün doğru sırada çalışması (üretici doğrulama sonrası _begin_auditor kapısı)
def test_cancellation_before_begin_auditor_prevents_auditor_execution(
    tmp_path, monkeypatch
) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("only", "CTO", 50)))

    def run_and_cancel(*_args):
        assert office.cancel_task(root_id)["cancellation_pending"] is True
        return "CTO çıktısı"

    office.agents["CTO"].run = Mock(side_effect=run_and_cancel)
    client, endpoints = _offline_ollama_client([_approved_audit_json()])
    office.auditor = AuditorAgent(client=client)

    office.run_task(root_id)

    item = office.get_task(root_id)
    event_types = [event["event_type"] for event in item["events"]]
    assert item["task"]["status"] == "cancelled"
    assert "AUDITOR_STARTED" not in event_types
    assert "AUDIT_PASSED" not in event_types
    assert endpoints == []


# 11. Retry sırasında tamamlanmış alt görevlerin yeniden çalıştırılmaması + üreticilerin yeniden doğrulanması
def test_retry_after_auditor_failure_reuses_completed_subtasks_and_forwards_real_producers(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "max_retries", 1)
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(
        return_value=_plan(
            _subtask("a", "CTO", 90),
            _subtask("b", "RESEARCH", 80, depends_on=["a"]),
        )
    )
    office.agents["CTO"].run = Mock(return_value="Kalıcı CTO çıktısı")
    office.agents["RESEARCH"].run = Mock(return_value="Kalıcı Research çıktısı")

    client, _endpoints = _offline_ollama_client(["{bozuk json", _approved_audit_json()])
    real_auditor = AuditorAgent(client=client)
    captured: list[tuple[str, ...]] = []
    orig = real_auditor.audit_with_producers

    def spy(title, description, result, *, producer_agents, **kwargs):
        captured.append(tuple(producer_agents))
        return orig(title, description, result, producer_agents=producer_agents, **kwargs)

    real_auditor.audit_with_producers = spy  # type: ignore[method-assign]
    office.auditor = real_auditor

    office.run_task(root_id)
    assert office.get_task(root_id)["task"]["status"] == "failed"

    office.run_task(root_id)
    item = office.get_task(root_id)
    assert item["task"]["status"] == "completed"
    assert office.agents["CTO"].run.call_count == 1
    assert office.agents["RESEARCH"].run.call_count == 1
    office.ceo.create_plan.assert_called_once()
    assert captured == [("CTO", "RESEARCH"), ("CTO", "RESEARCH")]
    assert "Üretici Doğrulaması: Doğrulandı." in item["task"]["audit_result"]


# 13. Üç argümanlı eski doğrudan audit çağrısı çalışmaya devam etmeli (sahte üretici üretmeden)
def test_direct_three_arg_auditor_call_remains_compatible() -> None:
    client, endpoints = _offline_ollama_client([_approved_audit_json()])
    auditor = AuditorAgent(client=client)

    passed, report = auditor.audit("Başlık", "Açıklama", "Çıktı")
    assert passed is True
    assert "KARAR: ONAYLANDI" in report
    assert "Üretici Doğrulaması: Belirtilmedi" in report
    assert endpoints == ["/api/show", "/api/chat"]


# 14. Sınıf seviyesinde patch("app.orchestrator.AuditorAgent.audit", ...) algılaması
def test_class_level_patch_uses_three_positional_args_and_still_validates_producers(
    tmp_path, monkeypatch
) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("build", "CTO", 80)))
    office.agents["CTO"].run = Mock(return_value="CTO çıktısı")

    # Yalnızca 3 konumsal argüman kabul eden callback (keyword argüman gelirse TypeError verir)
    def strict_three_positional(title: str, description: str, result: str) -> tuple[bool, str]:
        assert isinstance(title, str) and isinstance(description, str) and isinstance(result, str)
        return True, "KARAR: ONAYLANDI"

    assert office._is_auditor_audit_mocked() is False
    with patch(
        "app.orchestrator.AuditorAgent.audit",
        side_effect=strict_three_positional,
    ) as mocked_audit:
        assert office._is_auditor_audit_mocked() is True
        office.run_task(root_id)

    assert office._is_auditor_audit_mocked() is False
    assert office.get_task(root_id)["task"]["status"] == "completed"
    mocked_audit.assert_called_once()
    assert len(mocked_audit.call_args.args) == 3
    assert mocked_audit.call_args.kwargs == {}

    # Mock aktifken bile geçersiz DB üreticisi Auditor çağrılmadan önce reddedilmeli
    bad_root_id = office.create_task("Tampered Root", "Verify producer gate under class patch.")
    orig_complete = office._complete_subtask

    def complete_and_tamper(rt_id, sub_id, agent_name, res):
        ok = orig_complete(rt_id, sub_id, agent_name, res)
        with database.connect() as conn:
            conn.execute("UPDATE tasks SET assigned_agent = 'AUDITOR' WHERE id = ?", (sub_id,))
        return ok

    office._complete_subtask = complete_and_tamper  # type: ignore[method-assign]
    with patch(
        "app.orchestrator.AuditorAgent.audit",
        side_effect=strict_three_positional,
    ) as blocked_mock:
        office.run_task(bad_root_id)

    assert office.get_task(bad_root_id)["task"]["status"] == "failed"
    blocked_mock.assert_not_called()


# 15. Sınıf seviyesinde patch.object(AuditorAgent, "audit", ...) (Mock ve düz fonksiyon)
def test_class_level_patch_object_detects_mock_and_plain_function_replacement(
    tmp_path, monkeypatch
) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("res", "RESEARCH", 80)))
    office.agents["RESEARCH"].run = Mock(return_value="Araştırma çıktısı")

    def strict_three_positional(*args: str) -> tuple[bool, str]:
        assert len(args) == 3
        return True, "KARAR: ONAYLANDI"

    with patch.object(
        AuditorAgent,
        "audit",
        side_effect=strict_three_positional,
    ) as patched_obj:
        assert office._is_auditor_audit_mocked() is True
        office.run_task(root_id)

    assert office.get_task(root_id)["task"]["status"] == "completed"
    patched_obj.assert_called_once()
    assert patched_obj.call_args.kwargs == {}

    # Mock olmayan düz bir metotla sınıf seviyesinde değiştirme de algılanmalı
    second_root_id = office.create_task("Plain Fn Root", "Verify plain function class patch.")
    plain_calls: list[tuple[str, str, str]] = []

    def plain_three_arg_audit(_self, title: str, description: str, result: str) -> tuple[bool, str]:
        plain_calls.append((title, description, result))
        return True, "KARAR: ONAYLANDI"

    with patch.object(AuditorAgent, "audit", new=plain_three_arg_audit):
        assert office._is_auditor_audit_mocked() is True
        office.run_task(second_root_id)

    assert office.get_task(second_root_id)["task"]["status"] == "completed"
    assert len(plain_calls) == 1


# 16. Nesne seviyesinde mock (instance attribute, patch.object ve tam Mock nesnesi)
def test_instance_level_and_whole_object_auditor_mocks_use_three_positional_args(
    tmp_path, monkeypatch
) -> None:
    office, root_id = _office(tmp_path, monkeypatch)
    office.ceo.create_plan = Mock(return_value=_plan(_subtask("create", "CREATIVE", 70)))
    office.agents["CREATIVE"].run = Mock(return_value="Yaratıcı çıktı")

    def strict_three_args(*args: str) -> tuple[bool, str]:
        assert len(args) == 3
        return True, "KARAR: ONAYLANDI"

    # 1) Nesne özniteliği olarak Mock atama
    office.auditor.audit = Mock(side_effect=strict_three_args)
    assert office._is_auditor_audit_mocked() is True
    office.run_task(root_id)
    assert office.get_task(root_id)["task"]["status"] == "completed"
    office.auditor.audit.assert_called_once()
    assert office.auditor.audit.call_args.kwargs == {}

    # 2) Nesne üzerinde patch.object
    office2 = Orchestrator()
    root_id2 = office2.create_task("Instance Patch Root", "Instance patch.object test.")
    office2.ceo.create_plan = Mock(return_value=_plan(_subtask("cto", "CTO", 70)))
    office2.agents["CTO"].run = Mock(return_value="CTO çıktısı")
    with patch.object(office2.auditor, "audit", side_effect=strict_three_args) as inst_mock:
        assert office2._is_auditor_audit_mocked() is True
        office2.run_task(root_id2)
    assert office2.get_task(root_id2)["task"]["status"] == "completed"
    inst_mock.assert_called_once()
    assert inst_mock.call_args.kwargs == {}

    # 3) Tam MagicMock nesnesi olarak auditor değişimi
    office3 = Orchestrator()
    root_id3 = office3.create_task("Whole Mock Root", "Whole MagicMock auditor test.")
    office3.ceo.create_plan = Mock(return_value=_plan(_subtask("cto", "CTO", 70)))
    office3.agents["CTO"].run = Mock(return_value="CTO çıktısı")
    whole_mock = MagicMock()
    whole_mock.audit.side_effect = strict_three_args
    office3.auditor = whole_mock
    assert office3._is_auditor_audit_mocked() is True
    office3.run_task(root_id3)
    assert office3.get_task(root_id3)["task"]["status"] == "completed"
    whole_mock.audit.assert_called_once()
    whole_mock.audit_with_producers.assert_not_called()
