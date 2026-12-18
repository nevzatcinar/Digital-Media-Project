from app.agents.base import BaseAgent

class ResearchAgent(BaseAgent):
    name = 'RESEARCH'
    def run(self, title: str, description: str) -> str:
        return (f'[DEMO ARAŞTIRMA ÇIKTISI] Görev: {title}\n\n'
                f'Araştırma kapsamı: {description}\n\n'
                'Bu yerel demo ajanı henüz internette arama yapmadı ve dış kaynak doğrulaması yapmadı. '
                'Gerçek kullanımda kaynak bağlantıları, yayın tarihleri, erişim tarihi, bulgular, '
                'belirsizlikler ve öneriler eklenmelidir. Sonuçlar doğrulanmış araştırma olarak kabul edilmemelidir.')
