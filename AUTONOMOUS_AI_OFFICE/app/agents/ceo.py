class CEOAgent:
    name = 'CEO'
    def route(self, title: str, description: str) -> str:
        text = f'{title} {description}'.lower()
        if any(k in text for k in ('kod', 'python', 'api', 'yazılım', 'bug', 'github', 'otomasyon')):
            return 'CTO'
        if any(k in text for k in ('tasarım', 'senaryo', 'video', 'youtube', 'içerik', 'marka', 'yaratıcı')):
            return 'CREATIVE'
        return 'RESEARCH'
