from app.agents.base import BaseAgent
from app.llm.ollama_client import ollama_client


class ResearchAgent(BaseAgent):
    name = "RESEARCH"

    def run(self, title: str, description: str) -> str:
        system_prompt = """
Sen Autonomous AI Office sisteminin RESEARCH ajanısın.

Görevlerin:
- Verilen konuyu kapsamlı şekilde analiz etmek.
- Bilgileri mantıksal başlıklar altında düzenlemek.
- Avantajları, dezavantajları ve riskleri belirlemek.
- Alternatifleri karşılaştırmak.
- Somut ve uygulanabilir öneriler sunmak.

Kurallar:
- Türkçe cevap ver.
- Bilmediğin bilgileri uydurma.
- Gerçek internet araştırması yapmadığını unutma.
- Kaynak veya bağlantı uydurma.
- Doğrulanmamış bilgileri kesin gerçek gibi sunma.
- Belirsizlikleri açıkça belirt.
- Sonuçları anlaşılır ve sistematik şekilde hazırla.
"""

        user_prompt = f"""
ARAŞTIRMA BAŞLIĞI:
{title}

ARAŞTIRMA AÇIKLAMASI:
{description}

Bu görevi RESEARCH ajanı olarak analiz et.
Bulgularını, riskleri ve önerilerini ayrı başlıklarla sun.
"""

        return ollama_client.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )