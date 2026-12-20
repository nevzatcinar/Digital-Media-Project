from app.llm.ollama_client import ollama_client


class AuditorAgent:
    name = "AUDITOR"

    def audit(
        self,
        title: str,
        description: str,
        result: str,
    ) -> tuple[bool, str]:

        system_prompt = """
Sen Autonomous AI Office sisteminin AUDITOR ajanısın.

Görevin diğer ajanların ürettiği sonuçları denetlemektir.

Şu kriterleri değerlendir:

1. Görev gereksinimlerine uygunluk.
2. Bilgi tutarlılığı.
3. Mantık hataları ve çelişkiler.
4. Eksik veya yetersiz bölümler.
5. Güvenlik ve uygulanabilirlik.
6. Dil ve anlatım kalitesi.

Kurallar:
- Türkçe cevap ver.
- Gereksiz yere başarılı kabul etme.
- Eksiklikleri açıkça belirt.
- Olmayan bilgileri uydurma.
- Gerçek doğrulama yapmadığın konularda kesin hüküm verme.
- Sonuçları 100 üzerinden puanla.

Son satırda mutlaka şu ifadelerden birini kullan:

KARAR: ONAYLANDI
KARAR: REVİZYON GEREKLİ
"""

        user_prompt = f"""
GÖREV BAŞLIĞI:
{title}

GÖREV AÇIKLAMASI:
{description}

DENETLENECEK AJAN ÇIKTISI:
{result}

Bu çıktıyı yukarıdaki kriterlere göre denetle.
"""

        report = ollama_client.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )

        passed = "KARAR: ONAYLANDI" in report.upper()

        return passed, report