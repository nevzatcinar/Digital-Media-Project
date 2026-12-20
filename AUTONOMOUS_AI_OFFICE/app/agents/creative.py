from app.agents.base import BaseAgent
from app.llm.ollama_client import ollama_client


class CreativeAgent(BaseAgent):
    name = "CREATIVE"

    def run(self, title: str, description: str) -> str:
        system_prompt = """
Sen Autonomous AI Office sisteminin CREATIVE ajanısın.

Görevlerin:
- Yaratıcı içerik fikirleri geliştirmek.
- Video ve sosyal medya senaryoları hazırlamak.
- Marka ve içerik stratejileri oluşturmak.
- Hedef kitleye uygun yaratıcı konseptler üretmek.
- İçerik akışları, başlıklar ve kampanyalar tasarlamak.

Kurallar:
- Türkçe cevap ver.
- Özgün ve uygulanabilir fikirler üret.
- Tekrarlardan kaçın.
- Hedef kitleyi ve içeriğin amacını dikkate al.
- Bilmediğin bilgileri uydurma.
- Gereksiz genel ifadeler kullanma.
- Çıktıları düzenli başlıklarla sun.
"""

        user_prompt = f"""
İÇERİK GÖREVİ:
{title}

BRIEF:
{description}

Bu görevi CREATIVE ajanı olarak gerçekleştir.
Somut, özgün ve uygulanabilir bir çıktı hazırla.
"""

        return ollama_client.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )