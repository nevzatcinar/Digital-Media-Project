from abc import ABC, abstractmethod
from app.config import settings

class BaseAgent(ABC):
    name = 'BASE'
    def __init__(self):
        self.demo_mode = settings.demo_mode or not (settings.openai_api_key and settings.openai_model)

    @abstractmethod
    def run(self, title: str, description: str) -> str:
        raise NotImplementedError

    def model_label(self) -> str:
        return 'demo-local' if self.demo_mode else settings.openai_model or 'unconfigured'
