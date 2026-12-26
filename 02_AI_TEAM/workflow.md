# Yapay Zekâ İş Akışı — AUTONOMOUS AI OFFICE

> **Durum:** Taslak (AI-05). Kullanıcı onayı ve `main` birleştirmesi gerçekleşmeden yürürlüğe girmez.

## 1. Genel Platform Operasyon Akışı (Sektör Bağımsız)
Her uygulama alanında (yazılım, dijital medya, turizm, ticaret, Ar-Ge, veri analizi, yetkili siber güvenlik araştırması vb.) ortak akış şudur:
1. **Talep ve Kapsam:** `ORCHESTRATOR` (ChatGPT) hedefi, uygulama alanını, kabul ölçütünü ve hedef konumu netleştirir.
2. **Görev Kaydı ve Dosya Kilidi:** Görev `00_PROJECT_MANAGEMENT/tasks.md` içine tek ana sorumlu, bağımsız denetçi ve kilitli dosya kapsamıyla kaydedilir.
3. **Veri ve Gizlilik Kontrolü:** Modele verilmeden önce tüm girdiler kimlik sırları (API anahtarı/parola/token/kurtarma kodu) açısından temizlenir; kişisel veya müşteri verileri söz konusuysa belgelenmiş geçerli hukuki işleme şartı, kullanıcının yetkisi, amaç sınırlaması, veri minimizasyonu, gerekli izinler, zorunlu maskeleme ve erişim kontrolü doğrulanır (kullanıcı onayı tek başına üçüncü kişi verileri için yeterli değildir; ham hassas veriler buluta aktarılmaz).
4. **Uzmanlık Çalışması:** Atanan işlevsel rolün aktif sağlayıcısı standart görev paketine göre çalışır.
5. **Bağımsız Çapraz Kontrol:** Çıktı, üretici olmayan bir sağlayıcı tarafından doğruluk, kaynak, güvenlik ve kabul ölçütleri açısından incelenir.
6. **Sentez ve İnsan Onayı:** `ORCHESTRATOR` bulguları birleştirir; dış dünyada etki doğuran işlem, yayın, ödeme, yetki değişikliği veya `main` merge/push öncesi açık kullanıcı onayı alınır.
7. **Gerçekleşen Kayıt ve Kapanış:** İşlem ve zorunlu testler gerçekten tamamlandığında hedef konuma işlenir, görev durumu güncellenir ve dosya kilidi kaldırılır.

## 2. Yazılım Geliştirme Akışı (4 Ayrı Aşama)
Teknik öncelik sırası sabittir:
1. Yerel doğrulama (`AIO-01`, `AIO-02` — gerçek test kanıtıyla)
2. **Phase 2E Runtime Reliability** (`AIO-2E` — Provider Router'dan önce gelir)
3. `office.db` doğrulanabilir yedekleme ve geri yükleme operasyonel prosedürü (`OPS-DB-01` — mevcut yedekleme düzenini değiştirmeden)
4. **Provider Router** (`AIO-03`)
5. **Artifact Protokolü** (`AIO-ART-01`)
6. **Kalıcı Hafıza Altyapısı** (`AIO-MEM-01` — `AIO-ART-01` sonrası, `AIO-04`'ten ayrı)
7. **Güvenli Mobil / Uzaktan Erişim** (`AIO-04`) ve **Modüler Departman Yapısı** (`AIO-MOD-01`)

Mevcut çalışan mimari ve kabul edilmiş teknik kararlar gerekçesiz değiştirilmez. Her teknik görev şu 4 ayrı aşamadan geçer:
1. **Hazırlık ve Kilit:** `ARCHITECT_AUDITOR` (Gemini) veya `ORCHESTRATOR`; baz commit hash'ini, görev dalını (`task/<gorev-id>-<kisa-ad>`), `Allowed Paths` dosya kilidini ve zorunlu test komutunu içeren görev paketini açar.
2. **Aşama 1 — Kodlama:** Aktif kodlayıcı (`PRIMARY_CODER` Claude — yalnızca `AI-04` ile ücretsiz erişim/limit doğrulandıktan sonra; aksi halde `SECONDARY_CODER` Codex) yalnızca görev dalında ve `Allowed Paths` içinde kod/test yazar; yerel test komutunu (`pytest`) çalıştırır.
3. **Aşama 2 — Görev Dalına Commit:**
   - *Mevcut durum (AI-05 öncesi):* Kodlayıcı AI'ların otomatik commit yetkisi yoktur; değişiklikler kullanıcı kontrolünde görev dalına işlenir.
   - *AI-05 sonrası önerilen yetki (yalnızca bu protokol kullanıcı tarafından onaylanıp `main` dalına alındıktan sonra geçerlidir):* Aktif kodlayıcı, testleri geçen kapsam içi değişiklikler için **yalnızca atanmış görev dalına** atomik commit (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`) oluşturabilir. Bu aşamada `main` dalına dokunulmaz ve görev dalı commit yetkisi otomatik olarak `main` yetkisi vermez.
4. **Aşama 3 — Bağımsız İnceleme:** Kodu yazmayan farklı bir sağlayıcı (`ARCHITECT_AUDITOR` veya diğer kodlayıcı) `git diff`, `Allowed Paths` uyumu, güvenlik sınırları ve gerçek test çıktısını inceler; `ONAY ÖNERİSİ` veya `REJECTED` bildirir.
5. **Aşama 4 — `main` Merge / Push (Zorunlu Kullanıcı Onayı):** Bağımsız incelemeden geçen dal yalnızca **açık kullanıcı onayı** ile `main` dalına birleştirilir. Gerçek merge tamamlandıktan sonra `tasks.md` durumu `APPROVED` yapılır ve kilit serbest bırakılır.

## 3. İş Türüne Göre Yönlendirme (Sektör Bağımsız)
| İş Türü | Birincil Rol (Aktif Sağlayıcı) | Yedek / Opsiyonel | Bağımsız Kontrol |
|---|---|---|---|
| Platform stratejisi, önceliklendirme ve sentez | `ORCHESTRATOR` (ChatGPT) | `ARCHITECT_AUDITOR` (Gemini) | Kullanıcı onayı |
| Sistem mimarisi, güvenlik denetimi ve teknik spec | `ARCHITECT_AUDITOR` (Gemini) | `ORCHESTRATOR` (ChatGPT) | Aktif kodlayıcı uygulanabilirlik geri bildirimi |
| Kodlama, görev dalı commit'i *(AI-05 onay + `main` merge sonrası)* ve test | `PRIMARY_CODER` (Claude — koşullu) | `SECONDARY_CODER` (Codex — doğrulama öncesi/limit yedeği) | Kodu yazmayan farklı sağlayıcı |
| Sektörel araştırma, veri analizi ve kaynak kontrolü | `ORCHESTRATOR` / `ARCHITECT_AUDITOR` | Perplexity (opsiyonel) | Kaynak ve çapraz tutarlılık denetimi |
| Departman / uygulama alanı iş paketleri | İlgili modüle atanan tek Ana Sorumlu | `ORCHESTRATOR` / `ARCHITECT_AUDITOR` | Farklı sağlayıcı bağımsız denetimi |
| Ücretsiz ön taslak, şablon doldurma, yerel deneme | `LOCAL_WORKER` (Qwen — otomatik güvenli değil; sırlar yasak, PII hukuki şart + yetki + maskeleme şartlı) | — | Üst rol nihai kontrolü |

## 4. Aynı Dosyada Eşzamanlı Yazma Yasağı
- **Kesin Yasak:** Aynı dosya üzerinde eşzamanlı olarak iki AI yazma yapamaz.
- **Kilit Kuralı:** `tasks.md` içinde `IN_PROGRESS` veya `REVIEW` durumundaki bir görevin `Kilitli Kapsam` yolları başka hiçbir göreve yazma yetkisiyle verilemez.
- **Merkezi Dosya Koruması:** `tasks.md`, `roadmap.md` ve `decisions.md` eşzamanlı düzenlenmez; diğer ajanlar kayıt önerisi sunar, konsolidasyon tek oturumda yapılır.
- **Kapsam Denetimi:** Aşama 3 incelemesinde `git diff --name-only` çıktısı `Allowed Paths` ile karşılaştırılır; kapsam dışı değişiklik reddedilir.
- **Drive Senkron Yasağı:** Normal masaüstü senkronizasyonuyla Drive'a yansıyan yerel Git çalışma klasörüne ve güvenli yedekleme alanına hiçbir AI yazma yapmaz.

## 5. Ücretsiz ve Mevcut Kaynak Önceliği / Limit Yönetimi
- **Claude Aktivasyon Koşulu:** Claude'un ücretsiz erişimi ve kullanım limitleri doğrulanmadan aktif birincil kodlayıcı olduğu varsayılmaz.
- **Katmanlı Yönlendirme:**
  1. Sır ve ham PII içermeyen tekrarlı ön taslaklar, şablon doldurma ve yerel denemeler önce **Qwen (`LOCAL_WORKER`)** ile yapılır.
  2. **ChatGPT** ve **Gemini** kotaları net, toplu planlama/mimari/denetim işlerine ayrılır.
  3. **Claude** / **Codex** yalnızca spec, dosya kilidi ve test kriteri netleşmiş kodlama görevlerinde kullanılır.
- **Limit Devri:** Kota sınırına ulaşıldığında ajan durur, `agent_handoff_protocol.md` içindeki Devir Özetini bırakır ve iş yedek sağlayıcıya devredilir.

## 6. Durum Akışı ve Doğruluk Kuralı
`BACKLOG → READY → IN_PROGRESS → REVIEW → APPROVED → ARCHIVED`
- `BLOCKED`: Ön koşul (`AIO-2E` tamamlanmadan `AIO-03`, `AIO-ART-01` tamamlanmadan `AIO-MEM-01` vb.), erişim, dosya kilidi veya karar eksik.
- `REJECTED`: Teslimat kabul ölçütlerini veya testleri karşılamıyor.
- `APPROVED`: Yalnızca işlem gerçekten tamamlandığında, zorunlu gerçek test kanıtı eklendiğinde, bağımsız incelemeden geçtiğinde ve gereken kullanıcı onayı verildiğinde kullanılır.
- **Doğruluk Kuralı:** Taslak hazırlanması dosya güncellemesinin tamamlandığı anlamına gelmez; `AIO-01`, `AIO-02` ve `Phase 2E` dahil hiçbir teknik göreve gerçek test kanıtı olmadan tamamlandı durumu verilmez.

## 7. İnsan Onayı Gerektiren Kapılar
- `main` dalına merge/push ve geçmişi değiştiren Git işlemleri.
- Yeni AI yetkisi tanımlama veya mevcut yetki/güvenlik/izin kurallarını değiştirme (görev dalı commit yetkisinin yürürlüğe girmesi dahil).
- Herhangi bir uygulama alanında dış dünyada sonuç doğuran işlemler (yayınlama, dış sistem etkileşimi, yetkili güvenlik araştırması kapsam onayı).
- Reklam, abonelik, API kredisi, lisans veya araç harcaması.
- Hesap, izin, entegrasyon, kalıcı silme, mevcut yedekleme düzeninde değişiklik ve dış veri paylaşımı.

## 8. Uygulama Alanı Eki: Dijital Medya / YouTube Akışı (Opsiyonel Alt Uygulama)
Dijital medya uygulama alanı etkinleştirildiğinde mevcut `01_MARKET_RESEARCH/`, `03_YOUTUBE_STRATEGY/`, `04_CONTENT_PRODUCTION/` ve `07_ANALYTICS/` şablonları yukarıdaki ortak akışın bir örneği olarak çalışır; niş/kanal seçimi ve her video yayını insan onayı kapısına tabidir.
