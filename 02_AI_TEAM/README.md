# Yapay Zekâ Ekibi — AUTONOMOUS AI OFFICE

> **Durum:** Taslak (AI-05). Kullanıcı onayı ve `main` birleştirmesi gerçekleşmeden yürürlüğe girmez.

## Amaç
Sektör bağımsız, modüler ve genel amaçlı **AUTONOMOUS AI OFFICE** platformunun geliştirilmesini, denetimini ve bu platform üzerinde çalışacak tüm uygulama alanlarının (yazılım, dijital medya, turizm, ticaret/e-ticaret, Ar-Ge, veri analizi, yetkili siber güvenlik araştırmaları ve gelecekteki diğer disiplinler) koordinasyonunu sağlayıcı bağımsız işlevsel rollerle yürütmek.

Araçlar birbirinden bağımsız karar vermez; tüm çalışmalar GitHub tekil kaynağı, standart görev paketi, eşzamanlı yazma yasağı, sıfır-sır güvenlik politikası ve insan onayı üzerinden yönetilir.

## Sağlayıcı Bağımsız Rol Modeli ve Eşleşme
1. **`ORCHESTRATOR` — ChatGPT (Yedek: Gemini):** Ana koordinasyon merkezi; önceliklendirme, strateji/analiz sentezi, görev açma, risk/karar takibi ve onay paketi hazırlığı.
2. **`ARCHITECT_AUDITOR` — Gemini (Yedek: ChatGPT):** Sistem mimarisi, güvenlik/test kontratı denetimi, teknik spesifikasyon (spec) yazımı, Workspace düzeni ve uygulama alanlarında analiz/üretim desteği.
3. **`PRIMARY_CODER` — Claude (Koşullu; Yedek: Codex):** Ana kod geliştirme, refactoring ve otomatik test yazımı. *Koşul: Ücretsiz erişim ve kullanım limitleri `AI-04` ile doğrulanmadan aktif birincil kodlayıcı olduğu varsayılmaz; doğrulanana kadar veya limit dolduğunda `SECONDARY_CODER` devralır.*
4. **`SECONDARY_CODER` — Codex (Yedek: Claude):** Yedek/paralel kodlama, yerel patch/bridge görevleri ve bağımsız diff incelemesi. *Not: `app/codex_bridge.py` içinde `_CODEX_OS_SANDBOX_VERIFIED = False` koruması aktiftir; gerçek Windows OS sandbox doğrulaması henüz tamamlanmamıştır.*
5. **`LOCAL_WORKER` — Qwen (Yerel / Ollama):** Sıfır maliyetli ön taslaklar, tekrarlı şablon dönüşümleri ve çevrimdışı yerel denemeler. *Güvenlik notu: Yerel Qwen otomatik olarak güvenli kabul edilmez; API anahtarı, parola, token ve kurtarma kodları dahil hiçbir kimlik sırrı Qwen'e de gönderilemez. Hassas kişisel/müşteri verileri yalnızca belgelenmiş geçerli hukuki işleme şartı, kullanıcının yetkisi, amaç sınırlaması, veri minimizasyonu, gerekli izinler, zorunlu maskeleme ve erişim kontrolü sağlandığında işlenebilir; kullanıcı onayı tek başına üçüncü kişilerin kişisel verilerini işlemek için yeterli değildir.*

### Opsiyonel ve İleride Değerlendirilecek Sağlayıcılar
- **Perplexity (Opsiyonel Araştırma):** Pazar, rakip, bilimsel/teknik ve güncel kaynak doğrulamasında isteğe bağlı kullanılır; zorunlu değildir.
- **Grok (İleride Değerlendirilecek):** Sistem kararlılaştıktan sonra bağımsız eleştirel inceleme ("red team") rolü için değerlendirilebilir.

## Temel Çalışma İlkeleri
- **Mevcut ve hedef mimari ayrımı:** Depodaki çalışan özellikler ile henüz uygulanmamış hedef katmanlar (Phase 2E, Provider Router, Artifact Protokolü, Kalıcı Hafıza, Modüler Departmanlar) ve doğrulanmamış güvenlik bileşenleri (Windows OS sandbox) açıkça ayrılır.
- **Tek kaynak:** Proje standartları, görevler, kararlar ve tüm kaynak kod için tek yetkili kaynak GitHub'dır.
- **Tek ana sorumlu ve bağımsız denetçi:** Her görevde tek bir ana sorumlu vardır; çıktıyı üreten sağlayıcı kendi işini onaylayamaz.
- **4 ayrı yazılım aşaması ve yetki ayrımı:** Kodlama, görev dalına commit, bağımsız inceleme ve `main` merge/push ayrı aşamalardır. Görev dalına commit yetkisi mevcut durumda etkin değildir; yalnızca **AI-05 kullanıcı tarafından onaylanıp `main` dalına alındıktan sonra** geçerli olur ve otomatik olarak `main` yetkisi vermez.
- **Eşzamanlı yazma yasağı:** Aynı dosya üzerinde iki AI eşzamanlı yazma yapamaz.
- **Durum ve test kanıtı doğruluğu:** Taslak hazırlanması tamamlanma sayılmaz; teknik görevler gerçek test kanıtı olmadan tamamlandı işaretlenmez.
- **Sıfır sır paylaşımı ve yetki sınırı:** Kimlik sırları hiçbir AI modeline gönderilmez; kullanıcı onayı olmadan yeni AI yetkisi tanımlanmaz veya etkinleştirilmez; ücretli kullanım başlatılmaz.

## İlgili Belgeler
- [roles_and_responsibilities.md](roles_and_responsibilities.md) — İşlevsel roller, koşullu sağlayıcı eşleşmesi ve mevcut/önerilen yetki matrisi
- [workflow.md](workflow.md) — Platform ve uygulama alanı akışları, 4 aşamalı yazılım süreci, çakışma koruması ve limit yönetimi
- [agent_handoff_protocol.md](agent_handoff_protocol.md) — Standart görev paketi, aşama teslimleri ve limit devri protokolü
- [google_drive_architecture.md](google_drive_architecture.md) — Çalışma klasörü, normal senkronizasyon (`.env.example` istisnası dahil) ve güvenli yedekleme ayrımı
- [security_and_approval.md](security_and_approval.md) — Sıfır-sır kuralı, PII hukuki işleme koşulları, mevcut/önerilen yetkiler ve insan onayı
- [gemini_connection_checklist.md](gemini_connection_checklist.md) — Çoklu sağlayıcı erişim ve ücretsiz limit doğrulama kontrol listesi
