# Google Drive Mimari ve Yedekleme Politikası — AUTONOMOUS AI OFFICE

> **Durum:** Taslak (AI-05). Kullanıcı onayı olmadan Drive'da klasör veya dosya değişikliği yapılmaz ve kullanıcının mevcut yedekleme düzeni değiştirilmez ya da devre dışı bırakılmaz.

## 1. Amaç ve Üç Kavramın Kesin Ayrımı
**GitHub**; platform mimarisi, standartlar, görev/karar kayıtları, teknik dokümanlar ve kaynak kod için **tek yetkili kaynaktır**. Google Drive tarafında ise birbirine karıştırılmaması gereken **üç ayrı kavram** tanımlanır:

| Kavram | Amaç ve Örnek Konum | AI Erişimi | Kapsam ve Sınır |
|---|---|---|---|
| **1. Aktif Çalışma Klasörü** | Platform ve uygulama alanlarına ait çalışma belgeleri, büyük veri setleri ve medya varlıkları (`AUTONOMOUS_AI_OFFICE_WORKSPACE/`) | Görev kapsamıyla sınırlı (`draft/` taslak üretimi veya salt-okunur inceleme) | Yalnızca onaylı çalışma dosyaları; kod deposu veya gizli sır içermez |
| **2. Normal Masaüstü Senkronizasyonu** | Bilgisayardaki yerel klasörlerin buluta otomatik yansıması (ör. `Desktop/Digital-Media-Project`) | **Kesinlikle salt-okunur** (yazma, düzenleme, taşıma, silme yasak) | Gerçek `.env` ve sır içeren `.env.*` dosyaları, `.venv/` / `venv/`, `__pycache__/`, `.pytest_cache/` ve canlı çalışan `office.db` (`-wal`/`-shm` dahil) hariç tutulur; yalnızca içinde gerçek sır bulunmayan, temizlenmiş `.env.example` için kontrollü istisna tanınır |
| **3. Güvenli Yedekleme** | Veri kaybına karşı alınan kontrollü ve doğrulanabilir arşiv/yedekler (ör. kullanıcının mevcut `99- AI Office Yedekleri` düzeni) | **Yazma/silme kapalı** (kullanıcı yönetiminde; **mevcut yedekleme düzeni değiştirilmez ve devre dışı bırakılmaz**) | `office.db` için ayrı operasyonel prosedürle (`OPS-DB-01`) tanımlanacak doğrulanabilir yedekleme ve geri yükleme ilkeleri hedeflenir; gerçek kimlik sırları içeren `.env` dosyaları düz metin olarak eklenmez |

> **Depo ve Klasör Sabiti:** Mevcut GitHub depo adı (`Digital-Media-Project`) ve yerel fiziksel klasör düzeni şimdilik değiştirilmez.

## 2. Aktif Çalışma Klasörü Yapısı (`AUTONOMOUS_AI_OFFICE_WORKSPACE/`)
Klasör yapısı sektör bağımsızdır; her uygulama alanı `03_DOMAINS/` altında modüler olarak açılır ve tüm alanlarda tutarlı `draft/` – `approved/` ayrımı kullanılır (`agent_handoff_protocol.md` ile uyumlu):

```text
AUTONOMOUS_AI_OFFICE_WORKSPACE/
├── 00_PLATFORM_ADMIN/
│   ├── draft/
│   └── approved/
├── 01_SHARED_RESEARCH/
│   ├── sources/
│   ├── datasets/
│   └── reports/
│       ├── draft/
│       └── approved/
├── 02_SHARED_TEMPLATES/
├── 03_DOMAINS/
│   ├── digital_media/                 # Uygulama alanı: Dijital Medya (YouTube alt uygulaması dahil)
│   │   ├── research/
│   │   ├── channel_strategy/
│   │   │   ├── draft/
│   │   │   └── approved/
│   │   ├── content/
│   │   │   ├── ideas/
│   │   │   ├── briefs/
│   │   │   ├── scripts/
│   │   │   │   ├── draft/
│   │   │   │   └── approved/
│   │   │   └── fact_checks/
│   │   ├── production/
│   │   │   ├── voiceover/
│   │   │   ├── footage/
│   │   │   ├── generated_assets/
│   │   │   ├── thumbnails/
│   │   │   └── project_files/
│   │   ├── publishing/
│   │   │   ├── draft/
│   │   │   └── approved/
│   │   └── analytics/
│   ├── software_tech/                 # Uygulama alanı: Yazılım ve teknoloji
│   ├── tourism_hospitality/           # Uygulama alanı: Turizm ve konaklama
│   ├── commerce_business/             # Uygulama alanı: Ticaret, e-ticaret ve iş geliştirme
│   ├── rd_science/                    # Uygulama alanı: Bilimsel araştırma ve Ar-Ge
│   ├── data_analytics/                # Uygulama alanı: Veri analizi ve raporlama
│   └── authorized_security_research/  # Uygulama alanı: Yetkili siber güvenlik araştırmaları (sır/ham hassas veri içermez)
└── 99_ARCHIVE/
```

## 3. Normal Senkronizasyon Kuralları ve `.env.example` Kontrollü İstisnası
- Masaüstü senkronizasyonuyla Drive'a yansıyan yerel Git çalışma klasörleri (ör. `Desktop/Digital-Media-Project`) AI'lar için **salt-okunur referanstır**; hiçbir AI bu klasöre yazma, düzenleme, taşıma veya silme yapamaz.
- **Normal Senkronizasyondan Kesinlikle Hariç Tutulacak Öğeler:**
  - Gerçek `.env` dosyası ve gerçek kimlik bilgisi veya sır içeren tüm `.env.*` dosyaları (ör. `.env.local`, `.env.prod`, `.env.dev`).
  - Sanal ortamlar ve paket dizinleri: `.venv/`, `venv/`, `node_modules/`.
  - Geçici/derleme önbellekleri: `__pycache__/`, `.pytest_cache/`.
  - Canlı çalışan SQLite veritabanı dosyaları: aktif `office.db`, `office.db-wal`, `office.db-shm` (dosya kilitliyken normal senkronizasyon veri bozulmasına yol açabilir).
- **`.env.example` Kontrollü İstisnası:**
  - Yalnızca içinde **gerçek sır, API anahtarı, parola, token veya gerçek kullanıcı bilgisi bulunmayan**, yer tutucu değerlerle temizlenmiş `.env.example` şablon dosyasına kontrollü istisna tanınır.
  - **Kesin Sınır:** Bu istisna yalnızca temizlenmiş `.env.example` şablonu için geçerlidir; gerçek kimlik bilgilerini içeren hiçbir `.env` veya `.env.*` dosyasını kapsamaz.

## 4. `office.db` Yedekleme ve Geri Yükleme İlkeleri (Ayrı Operasyonel Prosedür Gerektirir)
Kullanıcının mevcut yedekleme düzeni (ör. `99- AI Office Yedekleri`) **değiştirilmez ve devre dışı bırakılmaz**. Aşağıdaki ilkeler, mevcut düzeni tamamlayıcı olarak **hedeflenen doğrulama standartlarını** tanımlar; **henüz uygulanmış bir prosedür değildir**:
1. **SQLite Tutarlı Yedekleme İlkesi:** Canlı çalışan dosya kopyalaması yerine SQLite ile tutarlı anlık yedekleme yaklaşımı esas alınır.
2. **Bütünlük Kontrolü İlkesi:** Alınan her yedek kopyasının SQLite bütünlük denetimi (`PRAGMA integrity_check`) ile doğrulanması hedeflenir.
3. **Değişmezlik Özeti İlkesi:** Yedek dosyalarının `SHA-256` özet değerlerinin kaydedilmesi ve saklama bütünlüğünün izlenmesi hedeflenir.
4. **İzole Geri Yükleme Testi İlkesi:** Yedeklerin çalışabilirliğinin canlı ortamı etkilemeyen izole bir test dizininde geri yükleme denemesiyle doğrulanması hedeflenir.
5. **Gizlilik Sınırı:** Yedeklere gerçek kimlik bilgisi içeren `.env` dosyaları veya sırlar eklenmez; yedek klasöründe genel bağlantı paylaşımı kapalı tutulur.

> **Uygulama Durumu (Henüz Uygulanmamıştır):** Uygulama aşamasında hangi somut komutların, betiklerin, dosya adlandırmasının ve doğrulama çıktılarının kullanılacağı ayrı bir operasyonel prosedür görevi (`OPS-DB-01`) olarak tanımlanacak ve test edilerek doğrulanacaktır.

## 5. Tekil Kaynak İlkesi
| İçerik | Tek Yetkili Ana Konum | Not |
|---|---|---|
| Platform vizyonu, yol haritası, görevler, kararlar | GitHub | Drive'da yalnızca salt-okunur yansı/yedek olabilir |
| Ajan rolleri, iş akışı, protokoller, güvenlik kuralları | GitHub | `02_AI_TEAM/` |
| Çekirdek kod, testler, otomasyon, teknik doküman | GitHub | `AUTONOMOUS_AI_OFFICE/` |
| Büyük veri setleri, sunumlar, video/ses/görsel ve kurgu varlıkları | Google Drive (Aktif Çalışma) | `AUTONOMOUS_AI_OFFICE_WORKSPACE/` |
| Onaylı dışa aktarımlar ve teslim paketleri | Google Drive (Aktif Çalışma) | İlgili alanın `approved/` klasörü |
| `office.db` yedekleri | Güvenli Yedekleme Alanı | Mevcut kullanıcı düzeni korunur; operasyonel doğrulama prosedürü `OPS-DB-01` ile tanımlanır |

## 6. İzin Modeli ve Dosya Adlandırma
- Yalnızca gerekli hesaplara erişim verilir; genel bağlantı paylaşımı varsayılan olarak kapalıdır.
- Paylaşım/izin değiştirme, kalıcı silme, taşıma ve dışarı aktarma açık kullanıcı onayı gerektirir.
- Gerçek token, parola, kurtarma kodu ve API anahtarları hiçbir zaman Drive dokümanlarına yazılmaz.
- **Aktif çalışma dosya adlandırması:** `YYYY-MM-DD_domain_topic_asset-type_v01.ext` (taslaklar `draft/`, onaylı sürümler `approved/`, eskiler `99_ARCHIVE/`).
