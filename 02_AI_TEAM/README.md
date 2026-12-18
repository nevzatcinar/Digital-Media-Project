# Yapay Zekâ Ekibi

## Amaç
YouTube odaklı medya operasyonunu dört uzman yapay zekânın koordineli çalışmasıyla yürütmek. İlk sürümde araçlar birbirinden bağımsız karar vermez; görevler, ortak dosya düzeni ve kullanıcı onayı üzerinden koordine edilir.

## İlk dört sistem ve görevleri
1. **ChatGPT — Orkestrasyon ve strateji:** Proje yöneticisi; görevleri parçalara ayırır, doğru ajana yönlendirir, çıktıları birleştirir, karar kayıtlarını ve kalite kapılarını takip eder.
2. **Gemini — Google çalışma alanı ve üretim desteği:** Google Drive merkezli dosya/Workspace işlerinde yardımcı olur; görsel-işitsel üretim planı, içerik taslakları ve üretim materyallerinde çalışır.
3. **Perplexity — Araştırma ve kaynak doğrulama:** Pazar, izleyici, rakip ve güncel konu araştırması yapar; kaynaklı bulgular, yayın tarihi ve erişim tarihi sunar.
4. **Codex — Yazılım ve otomasyon:** GitHub deposu, teknik tasarım, kod, test ve ileride API/n8n otomasyonlarını geliştirir.

**Grok** ilk dört ajanın parçası değildir; ileride bağımsız eleştiri / karşı görüş rolü olarak değerlendirilebilir.

## Çalışma ilkesi
- Her görev için tek bir sorumlu ajan ve tanımlı teslimat bulunur.
- Araştırma iddiası kaynak olmadan doğrulanmış kabul edilmez.
- Ajanlar arası aktarım standart görev paketiyle yapılır.
- Çelişkiler silinmez; karar verilene kadar açık soru olarak kaydedilir.
- Yayınlama, para harcama, hesap ayarı değiştirme ve dış dünyada sonuç doğuran işlemler kullanıcı onayı gerektirir.

Ayrıntılar: [roles_and_responsibilities.md](roles_and_responsibilities.md), [workflow.md](workflow.md), [agent_handoff_protocol.md](agent_handoff_protocol.md), [google_drive_architecture.md](google_drive_architecture.md).
