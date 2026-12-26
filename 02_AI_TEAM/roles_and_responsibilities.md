# Roller ve Sorumluluklar

> **Yürürlük Kuralı:** Bu belge taslaktır (AI-05). Mevcut yetkiler ile AI-05 sonrasında önerilen yetkiler aşağıda açıkça ayrılmıştır. Önerilen yetkiler (özellikle görev dalına commit yetkisi), yalnızca bu protokol kullanıcı tarafından açıkça onaylanıp GitHub `main` dalına alındıktan sonra geçerlilik kazanır. Kullanıcı onayı olmadan yeni bir AI yetkisi tanımlanamaz veya etkinleştirilemez.

## 1. Sağlayıcı Bağımsız Rol Eşleşmesi
Görevler şirket veya model adına değil, sabit işlevsel rollere atanır. Erişim kesintisi, kota dolumu veya maliyet değişikliğinde yalnızca sağlayıcı sütunu güncellenir; platform iş akışı değişmez.

| İşlevsel Rol | Birincil Sağlayıcı | Yedek Sağlayıcı | Durum / Aktivasyon Koşulu | Sorumlu Olduğu İşler | Beklenen Teslimat |
|---|---|---|---|---|---|
| `ORCHESTRATOR` | ChatGPT | Gemini | Aktif | Önceliklendirme, görev açma, disiplinler arası strateji/analiz sentezi, karar ve risk takibi, onay paketi | Görev kartı, karar özeti, onay paketi |
| `ARCHITECT_AUDITOR` | Gemini | ChatGPT | Aktif | Çekirdek ve hedef departman mimarisi, güvenlik/test kontratı denetimi, teknik spec, Workspace düzeni ve uygulama alanı desteği | Teknik spec, bağımsız denetim raporu, çalışma paketi |
| `PRIMARY_CODER` | Claude | Codex | **Koşullu (Doğrulanmadı):** Ücretsiz erişim ve kullanım limitleri `AI-04` ile doğrulanana kadar aktif birincil kodlayıcı varsayılmaz | Çekirdek platform, hedef altyapı katmanları ve otomasyon geliştirme, refactoring, test yazımı | Görev dalında kod, commit özeti, gerçek test çıktısı |
| `SECONDARY_CODER` | Codex | Claude | Aktif (Claude doğrulanana kadar veya limit dolduğunda kodlamayı devralır; yerel bridge `_CODEX_OS_SANDBOX_VERIFIED = False` nedeniyle yürütmeye kapalıdır) | Yedek/paralel kodlama, yerel patch/bridge görevleri, bağımsız diff incelemesi | Çalışan kod/patch, bağımsız inceleme notu |
| `LOCAL_WORKER` | Qwen (Yerel / Ollama) | — | Aktif (yerel donanım — **otomatik olarak güvenli kabul edilmez**) | Sıfır maliyetli ön taslaklar, şablon doldurma, çevrimdışı yerel ajan denemeleri; sır içermez, PII yalnızca geçerli hukuki şart, yetki, minimizasyon, maskeleme ve erişim kontrolüyle işlenebilir | Ön taslak, yerel özet ve test çıktısı |
| Opsiyonel Araştırma | Perplexity (opsiyonel) | ChatGPT / Gemini | Opsiyonel (zorunlu değil) | Sektörel pazar, rakip, bilimsel/teknik literatür ve güncel kaynak doğrulaması | Kaynaklı araştırma raporu |

## 2. Ortak Platform İşlevleri (Sektör Bağımsız)
- **Platform Mimarisi ve Güvenilirlik:** `ORCHESTRATOR` iş önceliğini belirler; `ARCHITECT_AUDITOR` mevcut çalışan mimari ile hedef mimariyi ayırarak teknik spec, baz commit, dosya kilidi ve kabul kriterlerini hazırlar; aktif kodlayıcı (`SECONDARY_CODER` veya `AI-04` doğrulaması sonrası `PRIMARY_CODER`) yalnızca görev dalında geliştirir ve test eder; farklı bir sağlayıcı bağımsız inceleme yapar.
- **Sektörel Araştırma ve Analiz:** `ORCHESTRATOR` araştırma sorusunu ve kapsamı tanımlar; kaynak doğrulama `ORCHESTRATOR`, `ARCHITECT_AUDITOR` veya opsiyonel Perplexity ile yapılır; ham ön derleme (kimlik sırları hariç; PII varsa hukuki işleme şartı, kullanıcı yetkisi, amaç sınırlaması, minimizasyon, gerekli izinler ve maskeleme sağlandıktan sonra) gerektiğinde `LOCAL_WORKER` tarafından hazırlanır.
- **Modüler Departman Operasyonları (Hedef Mimari):** Yazılım, dijital medya, turizm, ticaret/e-ticaret, Ar-Ge, veri analizi veya yetkili güvenlik araştırması gibi her uygulama alanı, ortak görev, denetim, güvenlik ve tamamlandıkça artifact ile kalıcı hafıza kurallarına tabidir.
- **Kalite ve Güvenlik Kontrolü:** Mimari/güvenlik/süreç denetimi `ARCHITECT_AUDITOR`, kod/test incelemesi kodu yazmayan sağlayıcı, bütünsel proje tutarlılığı `ORCHESTRATOR` tarafından yürütülür.

## 3. Yazılım Geliştirme Yetki Matrisi (Mevcut Yetkiler vs. AI-05 Sonrası Önerilen Yetkiler)
| Aşama / İşlem | Mevcut Durum (AI-05 Öncesi Yürürlükte) | AI-05 Sonrası Önerilen Yetki *(Yalnızca Kullanıcı Onayı + `main` Merge Sonrası Geçerlidir)* |
|---|---|---|
| **Hazırlık** (öncelik, teknik spec, dosya kilidi) | `ORCHESTRATOR` önceliklendirir; `ARCHITECT_AUDITOR` spec/kilit önerir; nihai onay Kullanıcıda | Aynı yetki dağılımı korunur |
| **Aşama 1 — Kodlama** (`Allowed Paths` içi, görev dalı) | Aktif kodlayıcı (`SECONDARY_CODER` veya doğrulandıysa `PRIMARY_CODER`) kod/test değişikliği önerir ve güvenli yerel birim testlerini çalıştırır; `LOCAL_WORKER` yalnızca ön taslak üretir | Aynı sınır korunur; kapsam dışı dosya değişikliği yasaktır |
| **Aşama 2 — Görev dalına commit** (`task/<id>-<ad>`) | **AI'lar için etkin değildir.** Görev dalı açma ve commit işlemi kullanıcı kontrolündedir | Aktif kodlayıcı (`PRIMARY_CODER` [doğrulandıysa] veya `SECONDARY_CODER`), **yalnızca atanmış görev dalına** ve `Allowed Paths` içinde atomik commit oluşturabilir. **Bu yetki otomatik olarak `main` yetkisi vermez.** |
| **Aşama 3 — Bağımsız inceleme** (diff, güvenlik, test) | Kodu yazmayan sağlayıcı (`ARCHITECT_AUDITOR` veya diğer kodlayıcı) inceler; `ORCHESTRATOR` destekler | Aynı bağımsız inceleme zorunluluğu korunur |
| **Aşama 4 — `main` merge / push** | **Zorunlu açık kullanıcı onayı** | **Zorunlu açık kullanıcı onayı** (değişmez; görev dalı commit yetkisi hiçbir koşulda `main` yetkisi doğurmaz) |

## 4. Kesin Sınırlar
- Kullanıcı onayı olmadan yeni AI yetkisi tanımlanamaz veya etkinleştirilemez; mevcut çalışan mimari ve kabul edilmiş teknik kararlar gerekçesiz değiştirilemez.
- Hiçbir ajan tek başına `main` dalına merge/push yapamaz, dosya silemez, dış sistemde yayın yapamaz veya kullanıcı adına para harcayamaz.
- Çıktıyı üreten sağlayıcı kendi teslimatını bağımsız incelemeden geçiremez veya onaylayamaz.
- Aynı dosyada eşzamanlı yazma yasaktır; her görevde tek bir ana sorumlu bulunur.
- **Sıfır sır paylaşımı:** API anahtarı, parola, token ve kurtarma kodları **hiçbir AI modeline (Yerel Qwen dahil)** gönderilmez.
- **PII ve yerel model güvenliği:** Yerel Qwen otomatik olarak güvenli kabul edilmez. Hassas kişisel/müşteri verileri yalnızca belgelenmiş geçerli hukuki işleme şartı, kullanıcının yetkisi, amaç sınırlaması, veri minimizasyonu, gerekli izinler, zorunlu maskeleme ve erişim kontrolüyle işlenebilir; **kullanıcı onayı tek başına üçüncü kişilerin kişisel verilerini işlemek için yeterli değildir.** Ham hassas veriler bulut modellerine aktarılmaz.
- Gerçek test kanıtı olmadan hiçbir teknik görev tamamlandı (`APPROVED`) işaretlenmez; taslak hazırlanması tamamlanma sayılmaz.

## 5. İleride Değerlendirilecek Roller
Grok veya diğer modeller, çekirdek platform kararlı çalıştıktan sonra bağımsız eleştirel inceleme rolüne eklenebilir. İlk aşamada zorunlu değildir.
