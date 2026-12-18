# Google Drive Mimari Tasarımı

## Amaç
Google Drive, içerik üretiminde kullanılan ortak çalışma ve medya dosyası alanıdır. GitHub; proje mimarisi, standartlar, teknik işler, kararlar ve kod için ana kaynaktır.

İlk aşamada otomatik senkronizasyon varsayılmaz. Dosya Drive'a kaydedilir, bağlantısı görev kaydına eklenir. API veya n8n otomasyonu manuel süreç doğrulandıktan sonra tasarlanır.

## Önerilen klasör yapısı
```text
DIGITAL_MEDIA_WORKSPACE/
├── 00_ADMIN/
├── 01_RESEARCH/
│   ├── market/
│   ├── audience/
│   ├── competitors/
│   └── source_material/
├── 02_CHANNEL_STRATEGY/
├── 03_CONTENT/
│   ├── ideas/
│   ├── briefs/
│   ├── scripts/
│   └── fact_checks/
├── 04_PRODUCTION/
│   ├── voiceover/
│   ├── footage/
│   ├── generated_assets/
│   ├── thumbnails/
│   └── project_files/
├── 05_PUBLISHING/
├── 06_ANALYTICS/
└── 99_ARCHIVE/
```

## Tekil kaynak ilkesi
| İçerik | Ana konum |
|---|---|
| Proje kapsamı, görevler, kararlar | GitHub |
| Ajan rolleri, iş akışı, şablonlar | GitHub |
| Kod, otomasyon, teknik doküman | GitHub |
| Büyük video, ses, görsel ve kurgu dosyaları | Google Drive |
| Araştırma çalışma belgeleri ve tablolar | Google Drive; kaynak dizini GitHub |
| Yayına hazır dışa aktarımlar | Google Drive |

## İzin modeli
- Yalnızca gerekli kişilere erişim verilir; genel bağlantı paylaşımı varsayılan olarak kapalıdır.
- Gemini'ye mümkünse yalnızca proje klasörü açılır; tüm kişisel Drive'a erişim verilmesi gerekmez.
- Paylaşım/izin değiştirme, kalıcı silme ve dışarı aktarma kullanıcı onayı gerektirir.
- Token, parola ve erişim anahtarları hiçbir zaman dokümanlara yazılmaz.

## Dosya adlandırma
YYYY-MM-DD_topic_asset-type_v01.ext
Taslak sürümler v01, v02 şeklinde; onaylı çıktılar APPROVED klasöründe tutulur.

## Gemini çalışma şekli
1. Kullanıcı Gemini'yi Google hesabıyla yetkilendirir.
2. Proje için ayrılmış çalışma klasörünü seçer.
3. Yalnızca görevle ilgili dosyalar sağlanır.
4. Üretilen dosyanın Drive bağlantısı görev kaydına eklenir.
5. ChatGPT kabul ölçütlerini inceler; onaylı sürüm arşivlenir.

## Gelecekte otomasyon
Manuel akış istikrarlı hale geldikten sonra Drive API veya n8n değerlendirilebilir. En az yetki ilkesi uygulanır; otomasyon kullanıcı onayı olmadan yayın, ödeme veya izin değişikliği yapmaz.
