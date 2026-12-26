# AUTONOMOUS AI OFFICE — Ana Platform ve Proje Planı

> **Durum:** Taslak (AI-05). Kullanıcı onayı ve `main` dalına birleştirme gerçekleşmeden yürürlüğe girmez.

## 1. Ana Proje Vizyonu ve Amacı
**AUTONOMOUS AI OFFICE**, farklı sektörlerde ve disiplinlerde araştırma yapabilen, analiz üretebilen, yazılım geliştirebilen, operasyon yürütebilen ve uzman ajanlarla koordineli çalışabilen; modüler, genişletilebilir ve genel amaçlı bir **otonom yapay zekâ şirket platformudur**.

Platform belirli bir sektöre veya tek bir medya kanalına bağlı değildir. Dijital medya veya YouTube olmadan da anlamlı, çalışabilir ve genişletilebilir bir çekirdek sistem olarak varlığını sürdürür.

### Potansiyel Uygulama Alanları (Sınırlayıcı Değildir)
- Yazılım geliştirme ve teknoloji
- Dijital medya ve içerik üretimi
- Turizm ve konaklama
- Ticaret, e-ticaret ve iş geliştirme
- Bilimsel araştırma ve Ar-Ge
- Veri analizi ve raporlama
- Yetkili ortamlarda siber güvenlik araştırmaları
- Gelecekte eklenecek diğer sektör ve disiplinler

## 2. Platform ve Ürün Hiyerarşisi
- **`AUTONOMOUS_AI_OFFICE` (Ana Platform):** Merkezi orkestrasyon, görev yönetimi, denetim ve güvenlik altyapısını sağlayan sektör bağımsız çekirdek.
- **Uygulama / Sektör Alanları (Örnek: `Digital-Media-Project`):** Platformun çalıştırabileceği iş alanlarından biridir.
- **Kanal ve Ürünler (Örnek: YouTube, Web/Mobil Ürünler):** İlgili uygulama alanları altında yürütülebilecek olası çıktılardır; YouTube, dijital medya alanındaki olası alt uygulamalardan yalnızca biridir.
- **Depo Adı ve Fiziksel Klasör Politikası:** Mevcut GitHub depo adı (`Digital-Media-Project`) ve mevcut fiziksel klasör yapısı, çalışan kod yollarını ve testleri bozmamak için şimdilik değiştirilmez. Depo adının `Digital-Media-Project` olması, tüm platformun yalnızca dijital medya projesi olduğu anlamına gelmez.

## 3. Mevcut Özellikler ve Hedef Mimari Ayrımı
Mevcut çalışan durum ile planlanan hedef katmanlar birbirinden açıkça ayrılır:

### 3.1 Mevcut Çalışan Çekirdek (`commit 640fa69` itibarıyla depoda)
- Yerel orkestratör, temel görev yaşam döngüsü ve SQLite (`office.db`) görev/olay kaydı.
- Sabit temel ajan katmanı (`ceo`, `auditor`, `cto`, `research`, `creative`) ve yerel Ollama istemcisi.
- FastAPI REST arayüzü, MCP sunucusu, Streamlit kontrol paneli ve güvenlik/istek/iptal testleri.
- **Codex Bridge ve Sandbox Durumu:** Depoda yerel kullanıcı onaylı kuyruk ve fail-closed koruma anahtarı (`_CODEX_OS_SANDBOX_VERIFIED = False`) içeren `app/codex_bridge.py` modülü bulunmaktadır. **Önemli doğruluk notu:** Fail-closed koruma davranışı, gerçek Windows OS sandbox doğrulamasının tamamlandığı anlamına gelmez; `_CODEX_OS_SANDBOX_VERIFIED = False` olarak kaldığı sürece gerçek yerel yürütme kapalı tutulur ve gerçek Windows OS sandbox kabul testi henüz tamamlanmamıştır. Bu mekanizma doğrulanmış ve kanıtlanmış bir OS sandbox özelliği olarak kabul edilmez.

### 3.2 Hedef Mimari (Henüz Uygulanmamış — Ayrı Teknik Görevlerle Geliştirilecek)
1. **Phase 2E Runtime Reliability (`AIO-2E`):** Çalışma zamanı güvenilirliği (Provider Router'dan önce gelir).
2. **Provider Router (`AIO-03`):** Sağlayıcı bağımsız model yönlendirme, maliyet/kota koruması ve onay kuyruğu (`AIO-2E` sonrası).
3. **Artifact Protokolü (`AIO-ART-01`):** Ajanlar arası büyük ve yapılandırılmış çıktılar için standart, izlenebilir dosya/şema teslim katmanı.
4. **Kalıcı Hafıza Altyapısı (`AIO-MEM-01`):** **Henüz uygulanmış bir özellik değildir.** `AIO-ART-01` tamamlandıktan sonra, uzaktan erişimden (`AIO-04`) bağımsız ayrı bir teknik görev olarak geliştirilecektir.
5. **Güvenli Mobil / Uzaktan Erişim (`AIO-04`):** Hafıza altyapısından ayrı, yalnızca ağ/kimlik/TLS güvenlik sınırlarıyla uzaktan erişim.
6. **Departman ve Uygulama Alanı Modülerliği (`AIO-MOD-01`):** Sektör bağımsız departman ve uzman ajanların ortak görev, denetim, güvenlik ve (tamamlandıkça) artifact ile kalıcı hafıza altyapısıyla modüler yüklenmesi.

## 4. Temel Mimari İlkeler
- **Sektör bağımsız çekirdek:** Ortak AI altyapısı tek bir sektöre sabitlenmez.
- **Modüler genişleme:** Departmanlar ve uzman ajanlar mevcut çalışan çekirdeği bozmadan eklenebilir.
- **Ortak altyapı kullanımı:** Her departman ortak görev, denetim, güvenlik ve (tamamlandıkça) artifact ile kalıcı hafıza katmanlarını kullanır.
- **Sağlayıcı bağımsızlığı:** İş akışı tek bir model sağlayıcısına değil sabit işlevsel rollere bağlanır.
- **Mevcut mimariye saygı:** Çalışan mimari ve kabul edilmiş teknik kararlar gerekçesiz değiştirilmez; doğrulanmamış güvenlik özellikleri kanıtlanmış gibi sunulmaz.
- **İnsan onayı ve sıfır sır paylaşımı:** Dış dünyada etki doğuran işlemler, yetki değişiklikleri ve `main` merge/push açık kullanıcı onayı gerektirir; API anahtarı, parola, token ve kurtarma kodları hiçbir AI modeline (yerel modeller dahil) gönderilmez.

## 5. Mevcut Depo Yapısı (Fiziksel Klasörler Korunur)
```text
Digital-Media-Project/                 # Mevcut depo adı (şimdilik değiştirilmez)
├── README.md                          # Kök özet (PM-02 ile hizalanacak)
├── PROJECT_BLUEPRINT.md               # Ana platform planı (bu belge)
├── AUTONOMOUS_AI_OFFICE/              # ANA PLATFORM: Çekirdek kod, ajanlar, API/MCP, güvenlik, testler
│   ├── README.md
│   ├── app/
│   ├── dashboard/
│   └── tests/
├── 00_PROJECT_MANAGEMENT/             # Platform geneli yönetim: charter, roadmap, tasks, decisions
│   ├── README.md
│   ├── project_charter.md             # PM-02 ile hizalanacak
│   ├── roadmap.md
│   ├── tasks.md
│   └── decisions.md                   # PM-02 ile hizalanacak
├── 02_AI_TEAM/                        # Sağlayıcı bağımsız AI ekip yönetişimi, roller, akış, güvenlik
│   ├── README.md
│   ├── roles_and_responsibilities.md
│   ├── workflow.md
│   ├── agent_handoff_protocol.md
│   ├── google_drive_architecture.md
│   ├── security_and_approval.md
│   └── gemini_connection_checklist.md
├── 01_MARKET_RESEARCH/                # Uygulama alanı modülü (Dijital Medya / araştırma şablonları)
├── 03_YOUTUBE_STRATEGY/               # Uygulama alanı modülü: Dijital Medya — YouTube stratejisi
├── 04_CONTENT_PRODUCTION/             # Uygulama alanı modülü: Dijital Medya — İçerik üretimi
├── 05_MARKETING_GROWTH/               # Uygulama alanı modülü: Pazarlama ve büyüme
├── 06_MONETIZATION/                   # Uygulama alanı modülü: Gelir modelleri
├── 07_ANALYTICS/                      # Uygulama alanı modülü: Analitik ve KPI şablonları
└── 08_FUTURE_PRODUCTS/                # Bağımsız web, mobil ve diğer ürün fikirleri
```

## 6. Ana Platform Yol Haritası (Özet)
1. Genel proje yönetişimi ve güvenlik sınırlarını sabitle (`AI-05`, `PM-02`).
2. `AUTONOMOUS_AI_OFFICE` çekirdeğinin yerel doğrulamasını (`AIO-01`, `AIO-02`) ve **Phase 2E Runtime Reliability** (`AIO-2E`) çalışmasını gerçek test kanıtlarıyla tamamla.
3. Sağlayıcı erişim/limit doğrulamasını (`GEM-01`, `AI-04`), **Provider Router** (`AIO-03`), **Artifact Protokolü** (`AIO-ART-01`) ve ardından **Kalıcı Hafıza Altyapısını** (`AIO-MEM-01`) kur.
4. Güvenli uzaktan erişim (`AIO-04`) ve departman/uygulama alanı modülerliğini (`AIO-MOD-01`) geliştir.
5. İlk gerçek kullanım alanlarında pilot uygulamalar yürüt (`PILOT-01`).
6. Performansı ölç, sistemi iyileştir ve yeni sektörlere genişle.

## 7. Genel Çalışma Kuralları
- **Tek kaynak:** Proje standartları, görevler, kararlar ve tüm kaynak kod için tek yetkili kaynak GitHub'dır.
- **Eşzamanlı yazma yasağı:** Aynı dosya üzerinde eşzamanlı olarak birden fazla AI yazamaz.
- **4 ayrı yazılım aşaması ve yetki ayrımı:** Kodlama, görev dalına commit, bağımsız inceleme ve kullanıcı onaylı `main` merge/push birbirinden ayrı aşamalardır. Görev dalına commit yetkisi mevcut durumda etkin değildir; **AI-05 protokolü kullanıcı tarafından onaylanıp `main` dalına alındıktan sonra** geçerlilik kazanır ve hiçbir koşulda otomatik olarak `main` yetkisi vermez.
- **Durum ve test kanıtı doğruluğu:** Görev durumları yalnızca gerçekten gerçekleşen işlemleri yansıtır; taslak üretimi veya gerçek test kanıtı olmayan çalışma tamamlandı sayılmaz.
- **Yetki, gizlilik ve maliyet sınırı:** Kullanıcı onayı olmadan yeni AI yetkisi tanımlanmaz veya etkinleştirilmez; ücretli kullanım başlatılmaz. API anahtarı, parola, token ve kurtarma kodları hiçbir AI modeline gönderilmez; yerel Qwen otomatik olarak güvenli varsayılmaz.
- **Adlandırma:** Dosya adlarında İngilizce, küçük harf ve alt çizgi kullanılır; her klasörde `README.md` bulunur.

---

## 8. Ek — Uygulama Alanı Modülü: Dijital Medya (YouTube Alt Uygulaması)
> Bu bölüm platformun ana vizyonu değil; `Digital-Media-Project` uygulama alanındaki olası YouTube alt uygulaması için korunan sektörel standartlardır.

### 8.1 Aday Niş Değerlendirme Ölçütleri (1–5 Puan)
- İzleyici talebi: %25
- Rekabet fırsatı: %20
- Farklılaşma: %20
- Üretim sürdürülebilirliği: %15
- Gelir potansiyeli: %10
- Telif ve platform politikası riski: %10

Her puan somut kaynak veya gözleme dayanmalı; araştırma tamamlanmadan niş veya kanal adı kesinleştirilmemelidir.

### 8.2 İçerik Üretim Kontrol Listesi
- [ ] İçerik fikri seçilen nişle uyumlu.
- [ ] İddialar güvenilir kaynaklarla doğrulandı.
- [ ] Senaryo editoryal kontrolden geçti.
- [ ] Görsel ve ses varlıklarının kullanım hakları kontrol edildi.
- [ ] Başlık, açıklama ve küçük resim hazır.
- [ ] Teknik kalite kontrolü tamamlandı.
- [ ] Yayın için insan onayı alındı.
- [ ] Yayın sonrası KPI'lar kaydedildi.

### 8.3 Dijital Medya / YouTube Temel KPI'ları
- Gösterim, tıklanma oranı (CTR), ortalama izlenme süresi, toplam izlenme süresi, abone dönüşümü, geri dönen izleyici.
- Her raporda tarih aralığı, veri kaynağı, önceki dönem karşılaştırması ve önerilen aksiyon bulunmalıdır.
