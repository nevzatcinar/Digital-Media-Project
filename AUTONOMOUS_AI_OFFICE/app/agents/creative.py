from app.agents.base import BaseAgent

class CreativeAgent(BaseAgent):
    name = 'CREATIVE'
    def run(self, title: str, description: str) -> str:
        return (f'[DEMO YARATICI TASLAK] Görev: {title}\n\n'
                f'Brief: {description}\n\n'
                'Önerilen çıktı iskeleti:\n1. Hedef kitle ve amaç\n2. Ana fikir ve farklılaşma\n'
                '3. İçerik akışı / taslak\n4. Gerekli görsel-işitsel varlıklar\n5. Üretim ve kalite kontrol notları\n\n'
                'Bu bir demo taslağıdır; gerçek model üretimi değildir.')
