# Roller ve Sorumluluklar

## Dört ana yapay zekâ

| Sistem | Ana rol | Sorumlu olduğu işler | Beklenen teslimat |
|---|---|---|---|
| ChatGPT | Orkestratör / proje yöneticisi | İş planı, görev dağıtımı, strateji sentezi, karar ve risk takibi, çıktıların birleştirilmesi | Görev kartı, karar özeti, onay paketi |
| Gemini | Google Workspace ve üretim destekçisi | Drive'daki ortak materyaller, dokümanlarla çalışma, üretim planı, görsel/işitsel içerik desteği | Düzenlenmiş çalışma dosyası, üretim paketi |
| Perplexity | Araştırma analisti | Pazar ve rakip taraması, hedef kitle, güncel bilgi ve kaynak kontrolü | Kaynaklı araştırma raporu |
| Codex | Teknik uygulama ve otomasyon | GitHub, kod, entegrasyon, test, teknik dokümantasyon ve otomasyon | Commit/PR, çalışan kod, test özeti |

## Ortak işlevsel sorumluluklar
- **Strateji:** ChatGPT koordine eder; Perplexity kanıt sağlar; Gemini üretilebilirliği değerlendirir; Codex teknik uygulanabilirliği inceler.
- **İçerik:** ChatGPT brief ve editoryal çerçeveyi hazırlar; Perplexity olguları doğrular; Gemini üretim materyallerini destekler; ChatGPT nihai metni birleştirir.
- **Kalite kontrol:** Araştırma doğruluğu Perplexity, teknik kalite Codex, üretim kalitesi Gemini, bütünsel tutarlılık ChatGPT tarafından incelenir.
- **Analitik:** Veriyi sağlayan platform/rapor esas alınır; ChatGPT yorumlar ve deney önerir, Perplexity gerektiğinde dış bağlam araştırır.

## Sınırlar
- Hiçbir ajan tek başına yayın yapamaz veya kullanıcı adına para harcayamaz.
- Kaynaksız tahminler gerçek gibi sunulamaz.
- Ajanların birbirinin işini kontrol etmesi, sorumluluğu belirsizleştirmez: her görevde tek bir ana sorumlu bulunur.
- Erişim anahtarları, parolalar, OAuth token'ları ve özel müşteri/izleyici verileri GitHub'a yazılmaz.
- Ücretli araç kullanımı ve abonelik kararı kullanıcıya aittir.

## Daha sonra değerlendirilecek roller
Grok veya başka bir model, ilk sistem kararlı çalıştıktan sonra bağımsız eleştirel inceleme rolüne eklenebilir. İlk sürümde zorunlu değildir.
