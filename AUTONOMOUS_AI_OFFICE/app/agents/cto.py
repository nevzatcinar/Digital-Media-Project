from app.agents.base import BaseAgent

class CTOAgent(BaseAgent):
    name = 'CTO'
    def run(self, title: str, description: str) -> str:
        return (f'[DEMO TEKNİK DEĞERLENDİRME] Görev: {title}\n\n'
                f'Gereksinim: {description}\n\n'
                'Teknik inceleme başlıkları: kapsam, bileşenler, veri akışı, güvenlik sınırları, '
                'hata durumları, test planı ve kabul ölçütleri. Bu demo ajanı kod çalıştırmaz, '
                'dosya sistemi değiştirmez ve dış sistemlere erişmez.')
