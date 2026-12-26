# Ajanlar Arası Görev ve Teslim Protokolü

> **Durum:** Taslak (AI-05). Kullanıcı onayı ve `main` birleştirmesi gerçekleşmeden yürürlüğe girmez.
> **Not:** Bu belge ajanlar arası manuel/doküman tabanlı görev devir standardını tanımlar. Programatik **Artifact Protokolü (`AIO-ART-01`)** ve **Kalıcı Hafıza Altyapısı (`AIO-MEM-01`)** henüz uygulanmamış hedef mimari görevleridir.

## 1. Amaç
`AUTONOMOUS AI OFFICE` çekirdeği ve tüm sektörel uygulama alanları üzerinde çalışan sağlayıcı bağımsız AI ekibi (`ORCHESTRATOR` ChatGPT, `ARCHITECT_AUDITOR` Gemini, `PRIMARY_CODER` Claude [koşullu], `SECONDARY_CODER` Codex, `LOCAL_WORKER` Qwen ve opsiyonel Perplexity) arasında bağlam kaybını, tekrar işi, sır/PII sızıntısını ve eşzamanlı dosya çakışmalarını önlemek.

## 2. Standart Görev Paketi
Her görev aktarımı aşağıdaki alanları eksiksiz içerir:
- **Görev Kimliği ve Başlık:** (`tasks.md` ile birebir aynı ID)
- **Katman / Uygulama Alanı:** (`Çekirdek Platform — Mevcut`, `Çekirdek Platform — Hedef Mimari` veya belirli bir sektör modülü)
- **Hedef ve Kapsam:** Yapılacaklar ve açıkça yapılmayacaklar (`Non-goals`)
- **Rol ve Sağlayıcı:** Tek Ana Sorumlu rol/sağlayıcı, yedek sağlayıcı ve bağımsız denetçi
- **Baz Commit ve Görev Dalı (Teknik işler için):** Başlangıç `main` commit hash'i ve görev dalı (`task/<id>-<ad>`)
- **İzinli Yazma Yolları (`Allowed Paths` / Tek Yazar Kilidi):** Yalnızca değiştirilebilecek dosya veya klasörler (aynı yol eşzamanlı başka göreve verilemez)
- **Salt-Okunur Giriş Dosyaları (`Read-Only Inputs`):** Referans alınacak dosyalar
- **Kaynak, Kota ve Gizlilik Katmanı:** (`Yerel / Qwen` veya `Bulut / Ücretsiz-Mevcut Plan`; veri sınıfı; kimlik sırrı bulunmadığı ve kişisel/müşteri verisi varsa geçerli hukuki şart, kullanıcı yetkisi, amaç sınırlaması, minimizasyon, gerekli izinler ve maskeleme sağlandığına dair teyit — ham hassas veriler buluta aktarılmaz)
- **Beklenen Çıktı Biçimi ve Hedef Konum:** GitHub yolu veya `AUTONOMOUS_AI_OFFICE_WORKSPACE/` aktif çalışma yolu
- **Ölçülebilir Kabul Ölçütleri ve Test Komutu:** (Ör. `pytest -q`, kaynak doğrulama, biçim kuralları)
- **Gerçek Mevcut Durum ve Açık Sorular:** Yalnızca gerçekleşmiş durumu yansıtan durum kodu

## 3. 4 Aşamalı Teknik Teslimat Kontrol Noktaları
Yazılım görevlerinde her aşama ayrı teslimat kaydıyla kapatılır:
1. **Aşama 1 — Kodlama Teslimi:** Değiştirilen dosya listesi (`git diff --name-only`), `Allowed Paths` teyidi, çalıştırılan test komutu ve gerçek test çıktısı.
2. **Aşama 2 — Görev Dalı Commit Teslimi:** Yalnızca görev dalındaki commit hash'i ve açıklaması (`main` değişmemiştir). *Yetki notu: Kodlayıcının görev dalına commit oluşturması, AI-05 protokolü kullanıcı tarafından onaylanıp `main` dalına alındıktan sonra geçerli olacak önerilen yetkidir (onay öncesi commit kullanıcı tarafından yapılır) ve hiçbir koşulda otomatik olarak `main` merge/push yetkisi vermez.*
3. **Aşama 3 — Bağımsız İnceleme Teslimi:** Kodu yazmayan sağlayıcının diff, güvenlik, kapsam ve gerçek test kanıtı değerlendirmesi (`ONAY ÖNERİSİ` veya `REJECTED`).
4. **Aşama 4 — `main` Merge / Push Kapanışı:** Yalnızca açık kullanıcı onayı ve gerçek merge sonrası kapanış kaydı.

## 4. Genel Teslimat Kuralları
1. Teslimat kısa özetle başlar.
2. Araştırma kaynakları bağlantı, yayın tarihi ve erişim tarihiyle listelenir.
3. Doğrulanmış bulgu, yorum, varsayım ve öneri ayrı tutulur.
4. Eksik bilgi veya erişilemeyen dosya uydurulmaz; açık soru olarak kaydedilir.
5. **Taslak / Gerçekleşen Ayrımı:** Taslak hazırlanması, dosyanın GitHub'da güncellendiği anlamına gelmez; teknik görevler gerçek test kanıtı olmadan tamamlandı işaretlenmez.
6. **Sır ve PII Temizliği:** Handoff paketlerinde ve log özetlerinde hiçbir API anahtarı, parola, token veya kurtarma kodu yer almaz; kişisel/müşteri verileri belgelenmiş hukuki şart ve yetki olmadan işlenmez ve maskesiz aktarılmaz.
7. Teslim eden ajan sınırlamaları, kalan riskleri ve güven seviyesini açıklar.

## 5. Limit / Oturum Devir Özeti (Fallback Handoff)
Bir sağlayıcı ücretsiz kullanım/kota sınırına yaklaştığında veya oturum bittiğinde işi yedek sağlayıcıya devretmek için şu 5 maddeyi bırakır:
1. **Gerçekten tamamlanan adımlar** (taslak ile uygulanmış iş ayrı belirtilir)
2. **Değiştirilen dosyalar, baz commit, mevcut görev dalı ve varsa son commit hash'i**
3. **Çalıştırılan son test komutu ve gerçek sonucu**
4. **Kalan adımlar ve bilinen engeller**
5. **Devralacak sağlayıcının başlaması gereken tam nokta**

## 6. Çelişki Çözümü
- Farklı sonuçlar veya mimari görüşler silinmez; iki görüş de gerekçesiyle kaydedilir.
- Olgusal iddialarda birincil kaynak, teknik iddialarda doğrulanabilir kod/test kanıtı esas alınır.
- Mevcut çalışan mimari ve kabul edilmiş teknik kararlar gerekçesiz değiştirilmez; çelişki varsa kullanıcı kararına sunulur.
- `ORCHESTRATOR` (ChatGPT) seçenekleri sentezler; nihai kararı kullanıcı verir.

## 7. Dosya ve Sürüm Düzeni
- **GitHub (Tek Yetkili Kaynak):** Platform kuralları, şablonlar, görev/karar kayıtları, teknik dokümanlar ve tüm kaynak kod burada tutulur.
- **Google Drive Aktif Çalışma Klasörü (`AUTONOMOUS_AI_OFFICE_WORKSPACE/`):**
  - Çalışma taslakları ilgili alan altındaki `draft/` klasöründe `YYYY-MM-DD_domain_topic_asset-type_v01.ext` adıyla tutulur.
  - Onaylı çalışma ve medya çıktıları ilgili alan altındaki `approved/` klasörüne taşınır.
- Normal masaüstü senkronizasyonu ve güvenli yedekleme alanları aktif çalışma alanı değildir; bunlara AI yazması yapılmaz.
