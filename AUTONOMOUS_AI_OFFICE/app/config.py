from functools import lru_cache
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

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

@lru_cache
def get_settings() -> Settings:
    return Settings()

settings = get_settings()
