# Yol Haritası — AUTONOMOUS AI OFFICE

> **Durum:** Taslak (AI-05). Bu yol haritası ana platform önceliklerini yansıtır; mevcut çalışan özellikler ile hedef mimari ayrılmıştır. Gerçek test kanıtı olmadan hiçbir teknik aşama tamamlandı işaretlenmez. Mevcut GitHub depo adı (`Digital-Media-Project`) ve fiziksel klasör düzeni şimdilik değiştirilmez.

## 1. Genel Proje Yönetişimi ve Güvenlik
1. [x] İlk proje klasör mimarisini oluştur (`PM-01`).
2. [x] İlk AI ekip dokümanlarını, teslim protokolünü, Google Drive mimarisini ve güvenlik/onay kurallarını oluştur (`AI-01`, `AI-02`, `AI-03`, `SEC-01`).
3. [ ] Platform vizyonunu (`AUTONOMOUS AI OFFICE`), mevcut/hedef mimari ayrımını, sağlayıcı bağımsız rolleri, eşzamanlı yazma yasağını, 4 aşamalı yazılım akışını (AI-05 onaylanıp `main`'e alındıktan sonra geçerli olacak görev dalı commit kuralı dahil) ve sıfır-sır/PII güvenlik politikasını (`AI-05`) kullanıcı onayıyla GitHub'a işle.
4. [ ] Kapsam dışı kök yönetişim belgelerini (`00_PROJECT_MANAGEMENT/project_charter.md`, `00_PROJECT_MANAGEMENT/decisions.md` ve kök `README.md`) ayrı `PM-02` göreviyle yeni platform vizyonuna hizala.

## 2. `AUTONOMOUS_AI_OFFICE` Çekirdek Mimarisinin Güvenilirliği
5. [ ] Mevcut çekirdeğin (`commit 640fa69`) Windows kurulumunu ve uçtan uca demo doğrulamasını gerçek test kanıtıyla tamamla (`AIO-01`, `AIO-02`).
6. [ ] **Phase 2E Runtime Reliability** (`AIO-2E`) geliştirmelerini ve doğrulama testlerini gerçek test kanıtıyla tamamla — **Provider Router geliştirmesinden önce gelir**.
7. [ ] `office.db` için mevcut yedekleme düzenini değiştirmeden veya devre dışı bırakmadan, tutarlı yedekleme/bütünlük/geri yükleme komut ve doğrulama çıktılarını tanımlayan ayrı operasyonel prosedürü oluştur ve doğrula.

## 3. Ajanlar, Sağlayıcı Bağımsızlığı, Artifact ve Kalıcı Hafıza (Hedef Mimari)
8. [ ] Gemini salt-okunur Workspace doğrulamasını (`GEM-01`), Claude ücretsiz erişim/kullanım limiti testini ve çoklu sağlayıcı handoff testini (`AI-04`) tamamla.
9. [ ] Phase 2E tamamlandıktan sonra **Provider Router**, maliyet/kota koruması ve onay kuyruğunu geliştir (`AIO-03`).
10. [ ] **Artifact Protokolü** (`AIO-ART-01`) ile ajanlar arası standart, izlenebilir çıktı teslim katmanını kur.
11. [ ] **Kalıcı Hafıza Altyapısını** (`AIO-MEM-01`) — henüz uygulanmamıştır — `AIO-ART-01` sonrasında ve `AIO-04` uzaktan erişimden tamamen ayrı bir görev olarak geliştir ve doğrula.
12. [ ] **Güvenli Mobil / Uzaktan Erişim** (`AIO-04`) katmanını hafıza altyapısından ayrı olarak tasarla, güvenlik testlerinden geçir ve kullanıcı onayıyla doğrula.

## 4. Departman ve Uygulama Modülerliği (Hedef Mimari)
13. [ ] Sektör bağımsız departman ve uzman ajan kayıt/yükleme yapısını (`AIO-MOD-01`) mevcut çalışan çekirdeği bozmadan tasarla ve doğrula.
14. [ ] Her departmanın ortak görev, denetim, güvenlik ve tamamlanan artifact/kalıcı hafıza altyapısını kullanmasını standartlaştır.

## 5. İlk Gerçek Kullanım Alanlarında Pilot Uygulamalar
15. [ ] Kullanıcı onayıyla seçilecek ilk gerçek kullanım alanlarında (ör. yazılım geliştirme desteği, dijital medya, veri analizi veya diğer sektörler) uçtan uca pilot uygulama yürüt (`PILOT-01`).

## 6. Ölçümleme, İyileştirme ve Yeni Sektörlere Genişleme
16. [ ] Platform güvenilirliğini, maliyet/kota verimliliğini ve pilot sonuçlarını ölç; öğrenimleri kaydet ve yeni sektör/ürün modüllerini ekle.

---

## Ek — Uygulama Alanı Alt Yol Haritası: Dijital Medya / YouTube (Opsiyonel Alt Uygulama)
> Ana platformun çalışması veya ilerlemesi bu alt listeye bağlı değildir; dijital medya pilotu seçildiğinde yürütülür.

- [ ] Pazar, rakip ve hedef kitle araştırmasını tamamla (`01_MARKET_RESEARCH/`).
- [ ] Aday nişleri 6 ölçüt üzerinden puanla ve kullanıcı onayıyla kanal nişini seç (`03_YOUTUBE_STRATEGY/niche_evaluation.md`).
- [ ] Kanal stratejisi ve marka kimliğini kesinleştir (`channel_strategy.md`, `brand_identity.md`).
- [ ] Pilot içerik üret, kalite/telif kontrolünden geçir ve kullanıcı onayıyla yayınla (`04_CONTENT_PRODUCTION/`).
- [ ] Yayın sonrası KPI'ları ölç ve deneyleri kaydet (`07_ANALYTICS/`).
