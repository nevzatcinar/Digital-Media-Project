
import httpx

from app.config import settings


class OllamaClient:
    def __init__(self):
        self.base_url = settings.ollama_base_url.rstrip("/")
        self.model = settings.ollama_model
        self.timeout = settings.ollama_timeout

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        url = f"{self.base_url}/api/chat"

        payload = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        try:
            response = httpx.post(
                url,
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()

            data = response.json()
            content = data.get("message", {}).get("content", "").strip()

            if not content:
                raise RuntimeError("Ollama boş yanıt döndürdü.")

            return content

        except httpx.ConnectError as exc:
            raise RuntimeError(
                "Ollama sunucusuna bağlanılamadı. Ollama çalışıyor mu?"
            ) from exc

        except httpx.TimeoutException as exc:
            raise RuntimeError(
                "Ollama yanıt süresi aşıldı."
            ) from exc


ollama_client = OllamaClient()
