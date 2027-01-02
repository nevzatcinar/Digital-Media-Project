from functools import lru_cache
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.models import MAX_EFFECTIVE_NUM_CTX

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8', extra='ignore')
    app_name: str = 'Autonomous AI Office'
    app_env: str = 'development'
    database_path: str = 'data/office.db'
    log_level: str = 'INFO'
    owner_token: SecretStr = SecretStr('')
    office_api_url: str = 'http://127.0.0.1:8000'
    office_api_allowed_origins: str = 'http://127.0.0.1:8000'
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    openai_model: str | None = None
    max_retries: int = 1
    max_task_steps: int = 8
    max_daily_budget_usd: float = 2.0
    demo_mode: bool = True
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout: float = 180.0

    # Internal Auditor deterministic threshold, separate char limits, and
    # token reservation/budget settings. Real Ollama num_ctx verification is
    # performed solely at runtime in Stage 2 (never via .env declaration).
    audit_approval_threshold: int = Field(default=70, ge=0, le=100)
    audit_max_title_chars: int = Field(default=200, ge=1, le=2000)
    audit_max_description_chars: int = Field(default=10_000, ge=1, le=100_000)
    audit_max_result_chars: int = Field(default=24_000, ge=1, le=200_000)
    audit_max_total_chars: int = Field(default=32_000, ge=1, le=250_000)
    audit_reserved_prompt_tokens: int = Field(default=1024, ge=256, le=16_384)
    audit_reserved_output_tokens: int = Field(default=1024, ge=256, le=16_384)
    audit_estimated_input_token_budget: int = Field(default=4096, ge=256, le=131_072)

    @model_validator(mode='after')
    def _validate_audit_budgets(self) -> 'Settings':
        if self.audit_max_total_chars < self.audit_max_result_chars:
            raise ValueError(
                'audit_max_total_chars must be greater than or equal to audit_max_result_chars'
            )
        if self.audit_max_total_chars < self.audit_max_title_chars:
            raise ValueError(
                'audit_max_total_chars must be greater than or equal to audit_max_title_chars'
            )
        if self.audit_max_total_chars < self.audit_max_description_chars:
            raise ValueError(
                'audit_max_total_chars must be greater than or equal to audit_max_description_chars'
            )
        total_default_ctx = (
            self.audit_reserved_prompt_tokens
            + self.audit_reserved_output_tokens
            + self.audit_estimated_input_token_budget
        )
        if total_default_ctx > MAX_EFFECTIVE_NUM_CTX:
            raise ValueError(
                'combined audit token budgets must not exceed MAX_EFFECTIVE_NUM_CTX'
            )
        return self

@lru_cache
def get_settings() -> Settings:
    return Settings()

settings = get_settings()
