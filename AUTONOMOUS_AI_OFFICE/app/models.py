from datetime import datetime, timezone
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

TaskStatus = Literal[
    'queued',
    'in_progress',
    'review',
    'completed',
    'failed',
    'awaiting_approval',
    'blocked',
    'cancelled',
]
AgentName = Literal['CEO', 'CTO', 'RESEARCH', 'CREATIVE', 'AUDITOR']
SUBTASK_AGENT_ALLOWLIST = frozenset({'CTO', 'RESEARCH', 'CREATIVE'})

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


class SubTaskPlan(BaseModel):
    """Untrusted CEO-proposed work item; execution permissions are validated separately."""

    model_config = ConfigDict(extra='forbid', strict=True)

    key: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=10000)
    agent: str = Field(min_length=1, max_length=32)
    priority: int = Field(ge=0, le=100)
    depends_on: list[str] = Field(max_length=8)

    @field_validator('key')
    @classmethod
    def normalize_key(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError('must not be empty or whitespace only')
        return normalized

    @field_validator('title', 'description', 'agent')
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('must not be empty or whitespace only')
        return value

    @field_validator('depends_on')
    @classmethod
    def normalize_dependencies(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value for value in normalized):
            raise ValueError('dependency keys must not be empty')
        return normalized


class TaskPlan(BaseModel):
    """Structured plan proposed for one parent task."""

    model_config = ConfigDict(extra='forbid', strict=True)

    subtasks: list[SubTaskPlan] = Field(min_length=1, max_length=8)


class PlanValidationResult(BaseModel):
    """Deterministic validation outcome and stable dependency order."""

    model_config = ConfigDict(extra='forbid', strict=True)

    valid: bool
    errors: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list,
        max_length=20,
    )
    topological_order: list[str] = Field(default_factory=list)
