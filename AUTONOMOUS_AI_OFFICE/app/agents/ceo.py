class CEOAgent:
    name = "CEO"

    def plan(self, title: str, description: str) -> list[str]:
        text = f"{title} {description}".lower()

        agents = []

        cto_keywords = (
            "kod", "python", "api", "yazılım", "bug",
            "github", "otomasyon", "veritabanı",
            "entegrasyon", "sunucu"
        )

        research_keywords = (
            "araştır", "araştırma", "analiz", "pazar",
            "rekabet", "rakip", "hedef kitle", "niş",
            "trend", "kârlı", "karlı", "potansiyel",
            "kaynak", "istatistik", "karşılaştır",
            "fırsat", "incele"
        )

        creative_keywords = (
            "tasarım", "senaryo", "video", "youtube",
            "içerik", "marka", "yaratıcı", "kurgu",
            "thumbnail", "kapak", "seslendirme"
        )

        if any(k in text for k in cto_keywords):
            agents.append("CTO")

        if any(k in text for k in research_keywords):
            agents.append("RESEARCH")

        if any(k in text for k in creative_keywords):
            agents.append("CREATIVE")

        if not agents:
            agents.append("RESEARCH")

        return agents

    def route(self, title: str, description: str) -> str:
        return self.plan(title, description)[0]