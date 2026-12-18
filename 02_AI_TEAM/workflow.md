# Yapay Zekâ İş Akışı

## Standart akış
1. **Talep:** ChatGPT hedefi, kapsamı, başarı ölçütünü ve teslim tarihini netleştirir.
2. **Görev dağıtımı:** Araştırma Perplexity'ye, Google dosyası/üretim desteği Gemini'ye, teknik uygulama Codex'e atanır.
3. **Çalışma:** Her ajan kendi uzmanlık alanında çalışır ve standart teslimat formatını kullanır.
4. **Çapraz kontrol:** Araştırma iddiaları kaynaklardan; teknik işler testlerden; üretim işleri brief ve varlık haklarından geçirilir.
5. **Sentez:** ChatGPT çıktıları birleştirir, çelişkileri ve açık noktaları görünür kılar.
6. **İnsan onayı:** Yayın, ödeme, hesap/izin değişikliği veya geri alınması zor işlem öncesinde kullanıcı onayı alınır.
7. **Arşiv:** Nihai doküman Drive'da çalışma materyali, GitHub'da proje standardı/teknik kayıt olarak saklanır.

## İş türüne göre yönlendirme
| İş türü | Birincil | Destek / kontrol |
|---|---|---|
| Pazar ve rakip araştırması | Perplexity | ChatGPT sentezler; Gemini üretilebilirliği inceler |
| Niş ve kanal kararı | ChatGPT | Perplexity kanıt; Gemini üretim fizibilitesi |
| Senaryo ve içerik brief'i | ChatGPT | Perplexity doğrulama; Gemini üretim desteği |
| Görsel/ses/video üretim hazırlığı | Gemini | ChatGPT brief ve kalite; Perplexity olgusal kontrol |
| Web, API, otomasyon, GitHub | Codex | ChatGPT gereksinim ve kabul testi |
| Performans raporu | ChatGPT | Gemini dosya düzenleme; Perplexity dış kıyas |

## Durum akışı
`BACKLOG → READY → IN_PROGRESS → REVIEW → APPROVED → ARCHIVED`
- `BLOCKED`: Gerekli bilgi, erişim veya karar eksik.
- `REJECTED`: Teslimat kabul ölçütlerini karşılamıyor; düzeltme istenir.
- `APPROVED`: Yalnızca tanımlı kabul ölçütleri tamamlandığında kullanılır.

## İnsan onayı gerektiren kapılar
- Niş ve kanal kimliğinin kesinleştirilmesi.
- İçeriğin yayınlanması veya silinmesi.
- Reklam/abonelik/üretim harcaması.
- Hesap, izin, entegrasyon ve güvenlik ayarları.
- Kullanıcı veya üçüncü taraf verisinin paylaşılması.

## Kayıt
Önemli kararlar `00_PROJECT_MANAGEMENT/decisions.md` içine; açık işler `tasks.md` içine; araştırma kaynakları `01_MARKET_RESEARCH/sources.md` içine kaydedilir.
