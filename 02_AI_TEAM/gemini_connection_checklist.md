# Çoklu Sağlayıcı Bağlantı, Yedekleme ve Limit Doğrulama Kontrol Listesi

> **Durum:** Taslak (AI-05). Bu kontrol listesi bağlantıları kendisi kurmaz, yeni AI yetkisi tanımlamaz/etkinleştirmez ve kullanıcının mevcut yedekleme düzenini değiştirmez veya devre dışı bırakmaz. Tüm yetkilendirme ve erişim seçimleri kullanıcı tarafından yapılır.

## 1. Gemini (`ARCHITECT_AUDITOR`) — Google Drive Aktif Çalışma Klasörü (`GEM-01`)
### Bağlantıdan önce
- [ ] Platformda kullanılacak Google hesabı belirlendi.
- [ ] Aktif çalışma klasörü (`AUTONOMOUS_AI_OFFICE_WORKSPACE`), normal masaüstü senkronizasyonundan (`Desktop/Digital-Media-Project`) ve güvenli yedekleme alanından (ör. `99- AI Office Yedekleri`) kavramsal ve fiziksel olarak ayrıldı.
- [ ] `google_drive_architecture.md` içindeki ortak ve başlangıç uygulama alanı klasörleri (`draft/` ve `approved/` dahil) açıldı.
- [ ] Normal masaüstü senkronizasyonunda gerçek `.env` ve sır içeren `.env.*` dosyalarının, `.venv/` / `venv/`, `__pycache__/`, `.pytest_cache/` ve canlı `office.db` (`-wal`/`-shm`) dosyalarının kesinlikle hariç tutulduğu doğrulandı. *(Yalnızca içinde gerçek sır bulunmayan, temizlenmiş `.env.example` şablonu kontrollü istisnadır; gerçek kimlik bilgisi içeren hiçbir dosyayı kapsamaz.)*
- [ ] Kullanıcının mevcut yedekleme düzeninin değiştirilmeden aktif kaldığı teyit edildi; `office.db` için tutarlı yedekleme, `PRAGMA integrity_check`, `SHA-256` ve izole geri yükleme testi komut/çıktılarının ayrı operasyonel prosedür (`OPS-DB-01`) olarak tanımlanması gerektiği not edildi (henüz uygulanmamıştır).
- [ ] Hassas kişisel/müşteri verileri ile gizli sırların (API anahtarı, parola, token, kurtarma kodu) çalışma klasörüne koyulmadığı kontrol edildi.

### Bağlantı sırasında
- [ ] Gemini / Google Workspace bağlantısı kullanıcı tarafından yetkilendirildi.
- [ ] İstenen izinler okundu; gereksiz kapsamlar verilmedi.
- [ ] Yalnızca `AUTONOMOUS_AI_OFFICE_WORKSPACE` aktif çalışma klasörüne odaklanılacağı çalışma kuralı olarak belirlendi.
- [ ] Bağlantı sonrası erişim durumu kontrol edildi.

### İlk salt-okunur bağlantı testi
Gemini'ye şu görevi ver:

> "Yalnızca `AUTONOMOUS_AI_OFFICE_WORKSPACE` klasörünü incele. Klasör ve dosya adlarını listele; hiçbir dosyayı değiştirme, oluşturma, taşıma, silme, paylaşma veya dışarı aktarma. Erişemediğin öğeleri açıkça belirt."

Başarı ölçütleri:
- [ ] Doğru `AUTONOMOUS_AI_OFFICE_WORKSPACE` klasörünü buldu.
- [ ] Klasör ve dosya adlarını doğru listeledi.
- [ ] Erişemediği öğeleri açıkça belirtti.
- [ ] Hiçbir dosyada değişiklik yapmadı.
- [ ] Normal senkronize Git çalışma kopyasına ve güvenli yedekleme alanına yazma/silme yapmayacağını teyit etti.

### Bağlantı sonrası
- Erişilebilen klasörler ve izin türü not edilir.
- Test sonucu `ORCHESTRATOR` (ChatGPT) ile paylaşılır; yalnızca test gerçekten tamamlandığında `00_PROJECT_MANAGEMENT/tasks.md` içindeki `GEM-01` kaydı güncellenir.

## 2. Claude (`PRIMARY_CODER` — Koşullu) Ücretsiz Erişim ve Limit Doğrulaması (`AI-04`)
Claude'un aktif birincil kodlayıcı olarak kabul edilmesinden önce kullanıcı tarafından şu maddeler doğrulanır (doğrulanana kadar `SECONDARY_CODER` Codex kodlamayı yürütür):
- [ ] Claude erişim kanalı belirlendi (ücretsiz web/masaüstü arayüzü veya yerel CLI/araç).
- [ ] Ücretsiz kullanım kapsamı ve oturum/günlük mesaj-bağlam limitleri tek örnek kodlama göreviyle test edildi.
- [ ] Limit dolduğunda `agent_handoff_protocol.md` Devir Özeti ile `SECONDARY_CODER` (Codex) geçişi doğrulandı.
- [ ] Görev dalı (`task/<id>-<ad>`), `Allowed Paths`, sıfır-sır kuralı ve yerel `pytest` doğrulama akışına uyumu kontrol edildi. *(Not: Görev dalına commit yetkisi yalnızca AI-05 protokolü kullanıcı tarafından onaylanıp `main` dalına alındıktan sonra geçerlidir ve hiçbir koşulda `main` merge/push yetkisi vermez.)*

## 3. Diğer Sağlayıcıların Doğrulama Kontrol Listesi
- **ChatGPT (`ORCHESTRATOR`):** Güncel GitHub dokümanlarını okuyabiliyor, sektör bağımsız görev paketi, önceliklendirme ve onay özeti üretebiliyor; gizli sır ve ham hassas PII gönderilmiyor.
- **Codex (`SECONDARY_CODER`):** Claude doğrulanana kadar veya limit dolduğunda kodlama ve bağımsız inceleme için hazır. `app/codex_bridge.py` içinde `_CODEX_OS_SANDBOX_VERIFIED = False` fail-closed koruması aktiftir; bu koruma gerçek Windows OS sandbox doğrulamasının tamamlandığı anlamına gelmez ve gerçek OS sandbox kabul testi tamamlanmadan yerel yürütme açılmaz. Gizli sır ve ham hassas PII gönderilmiyor.
- **Qwen (`LOCAL_WORKER` / Ollama):** Yerel makinede çevrimdışı çalışıyor; **otomatik olarak güvenli kabul edilmiyor**. API anahtarı, parola, token ve kurtarma kodları Qwen'e de gönderilmiyor; hassas kişisel/müşteri verileri yalnızca belgelenmiş geçerli hukuki işleme şartı, kullanıcının yetkisi, amaç sınırlaması, veri minimizasyonu, gerekli izinler, zorunlu maskeleme ve erişim kontrolüyle işleniyor (kullanıcı onayı tek başına üçüncü kişi verileri için yeterli değildir).
- **Perplexity (Opsiyonel Araştırma):** İhtiyaç halinde birincil kaynak, yayın tarihi ve erişim tarihi verecek biçimde isteğe bağlı kullanılır; gizli sır veya ham PII gönderilmez.
