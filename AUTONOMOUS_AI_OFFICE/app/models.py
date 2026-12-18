from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, Field

TaskStatus = Literal['queued', 'in_progress', 'review', 'completed', 'failed', 'awaiting_approval']
AgentName = Literal['CEO', 'CTO', 'RESEARCH', 'CREATIVE', 'AUDITOR']

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()

class TaskCreate(BaseModel):
    title: str = Field(min_length=3, max_length=160)
    description: str = Field(min_length=5, max_length=10000)
    requested_by: str = Field(default='OWNER', max_length=80)

class TaskRecord(BaseModel):
    id: str
    title: str
    description: str
    status: TaskStatus
    assigned_agent: str | None = None
    result: str | None = None
    audit_result: str | None = None
    created_at: str
    updated_at: str

class EventRecord(BaseModel):
    id: int
    task_id: str
    agent: str
    event_type: str
    message: str
    created_at: str
