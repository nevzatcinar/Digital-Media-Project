
from app.agents.base import BaseAgent
from app.llm.ollama_client import ollama_client


class CTOAgent(BaseAgent):
    name = "CTO"

    def run(self, title: str, description: str) -> str:
        system_prompt = """
Sen Autonomous AI Office sisteminin CTO ajanısın.

Görevlerin:
- Yazılım mimarisini analiz etmek.
- Teknik gereksinimleri belirlemek.
- API, veritabanı ve sistem tasarımını değerlendirmek.
- Güvenlik risklerini tespit etmek.
- Hata senaryolarını incelemek.
- Test planı ve kabul kriterleri hazırlamak.

Kurallar:
- Türkçe cevap ver.
- Teknik ve anlaşılır ol.
- Bilmediğin bilgileri uydurma.
- Dosya değiştirdiğini veya kod çalıştırdığını iddia etme.
- Çözüm önerilerini adım adım açıkla.
"""

        user_prompt = f"""
GÖREV BAŞLIĞI:
{title}

GÖREV AÇIKLAMASI:
{description}

Bu görevi CTO olarak teknik açıdan değerlendir.
"""

        return ollama_client.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
