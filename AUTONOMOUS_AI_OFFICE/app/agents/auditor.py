class AuditorAgent:
    name = 'AUDITOR'
    def audit(self, title: str, description: str, result: str) -> tuple[bool, str]:
        checks = [
            ('Çıktı boş değil', bool(result.strip())),
            ('Görev başlığına referans var', title.lower() in result.lower()),
            ('Demo sınırı belirtilmiş', 'demo' in result.lower()),
            ('İstenen kapsam aktarılmış', bool(description.strip())),
        ]
        report = '\n'.join(f'- [{"x" if ok else " "}] {label}' for label, ok in checks)
        passed = all(ok for _, ok in checks)
        return passed, ('Demo denetimi: ' + ('BAŞARILI' if passed else 'BAŞARISIZ') + '\n' + report +
                        '\nNot: Bu kontrol gerçek içerik doğruluğunu, telifi veya güvenliği kanıtlamaz.')
