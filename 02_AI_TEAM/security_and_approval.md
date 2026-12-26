# Güvenlik, Yetki ve İnsan Onayı — AUTONOMOUS AI OFFICE

> **Yürürlük Kuralı:** Bu belge taslaktır (AI-05). Mevcut yetkiler ile AI-05 sonrasında önerilen yetkiler aşağıda açıkça ayrılmıştır. Bu belgede önerilen yeni yetki sınırları (özellikle görev dalına commit yetkisi), yalnızca kullanıcı tarafından açıkça onaylanıp GitHub `main` dalına alındığında geçerlilik kazanır. Kullanıcı onayı olmadan yeni AI yetkisi tanımlanamaz veya etkinleştirilemez.

## 1. Temel Prensip
Yapay zekâlar yardımcı araştırma, mühendislik ve operasyon sistemleridir; platform sahibi, depo yöneticisi ve nihai karar verici kullanıcıdır. Platformun tüm departmanları ve uygulama alanları bu ortak güvenlik katmanına tabidir.

## 2. Sıfır Sır Paylaşımı (Kesin Yasak — Tüm Modeller Dahil)
- **API anahtarları, parolalar, OAuth/oturum token'ları, özel anahtarlar, kurtarma kodları ve gerçek kimlik bilgisi içeren `.env` / `.env.*` içerikleri HİÇBİR AI modeline gönderilemez.**
- Bu yasak tüm bulut modelleri (**ChatGPT, Gemini, Claude, Codex, Perplexity, Grok**) ve **Yerel Qwen (Ollama)** dahil istisnasız her model için geçerlidir.
- **Yerel Qwen Otomatik Olarak Güvenli Kabul Edilmez:** Bir modelin yerel makinede çalışması; prompt enjeksiyonu, sohbet/komut geçmişi logları, geçici önbellekler, ekran paylaşımı, yedekleme veya araç çağırma sızıntılarını otomatik olarak ortadan kaldırmaz. Bu nedenle gizli kimlik bilgileri Yerel Qwen'e de verilmez.
- Gizli bilgiler repoya, sohbet geçmişine, ekran görüntülerine, loglara, Drive dokümanlarına, planlanan Artifact Protokolüne (`AIO-ART-01`) veya planlanan Kalıcı Hafızaya (`AIO-MEM-01`) asla yazılmaz.
- **`.env.example` Kontrollü İstisnası:** Yalnızca gerçek sır içermeyen, yer tutucularla temizlenmiş `.env.example` şablonu gizli bilgi sayılmaz; bu istisna gerçek kimlik bilgilerini içeren hiçbir dosyayı kapsamaz.

## 3. Hassas Kişisel ve Müşteri Verileri (PII) ve Veri Koruma Koşulları
Kişisel verilerin ve üçüncü kişilere ait hassas müşteri/izleyici verilerinin işlenmesinde aşağıdaki 5 unsur birbirinden ayrı tutulur ve tamamı sağlanmadan işlem yapılmaz:
1. **Belgelenmiş Geçerli Hukuki İşleme Şartı:** Her kişisel veri işleme faaliyeti için yürürlükteki veri koruma mevzuatına uygun, belgelenmiş bir hukuki işleme şartı bulunmalıdır.
2. **Kullanıcının Yetkisi:** Kullanıcının ilgili veriyi işlemeye hukuki ve operasyonel olarak yetkili olması gerekir. **Kullanıcı onayı tek başına üçüncü kişilerin kişisel verilerini işlemek için yeterli değildir.**
3. **Amaç Sınırlaması:** Veri yalnızca önceden belirlenmiş, açık, meşru ve sınırlı bir görev amacı için işlenir; amaç dışı kullanılamaz.
4. **Veri Minimizasyonu ve Zorunlu Maskeleme:** Yalnızca görev için zorunlu olan en az veri seçilir. Ad-soyad, e-posta, telefon, kimlik numarası, adres, hesap/kart bilgisi ve benzersiz tanımlayıcılar herhangi bir AI iş akışına girmeden önce maskelenir veya anonimleştirilir.
5. **Gerekli İzinler ve Erişim Kontrolü:** İlgili kişilerden veya veri sorumlularından alınması gereken izin, açık rıza veya aydınlatma yükümlülükleri eksiksiz sağlanmalıdır. **Ham hassas veriler bulut modellerine aktarılmaz.** Ham dosyalar yalnızca kullanıcı kontrolündeki en az yetkili yerel dizinde tutulur; Yerel Qwen dahil hiçbir modele otomatik veya kontrolsüz ham PII erişimi verilmez. İşlem sonrası geçici kopyalar temizlenir; maskelenmemiş PII GitHub'a, Drive çalışma klasörlerine veya gelecekteki artifact/hafıza depolarına yazılmaz.

## 4. Veri Gizliliği ve Sağlayıcı Katmanları
| Veri Sınıfı | Örnekler | Politika ve İzin Verilen İşleme |
|---|---|---|
| **Seviye 1 — Açık / Platform Standartları** | Yol haritası, genel mimari, anonim kaynak kod, temizlenmiş `.env.example` şablonu | ChatGPT, Gemini, Claude, Codex, Qwen, opsiyonel Perplexity |
| **Seviye 2 — Dahili Çalışma Materyali** | Departman taslakları, analiz raporları, sırsız ve PII'sız şablonlar | Görev kapsamıyla sınırlı yetkili bulut sağlayıcılar ve Yerel Qwen |
| **Seviye 3 — Hassas Kişisel / Müşteri Verileri (PII)** | İletişim bilgileri, kullanıcı/müşteri/üçüncü kişi kayıtları, özel finansal/operasyonel veriler | **Ham halde bulut modellerine aktarılmaz.** Yerel Qwen dahil otomatik serbest değildir; yalnızca **belgelenmiş geçerli hukuki işleme şartı + kullanıcının yetkisi + amaç sınırlaması + veri minimizasyonu + gerekli izinler + zorunlu maskeleme + erişim kontrolü** ile işlenir. Kullanıcı onayı tek başına üçüncü kişi verileri için yeterli değildir |
| **Seviye 4 — Kimlik Sırları (Secrets)** | API anahtarı, parola, token, özel anahtar, kurtarma kodu, gerçek `.env` / sır içeren `.env.*` | **KESİN YASAK: Bulut veya yerel HİÇBİR AI modeline gönderilmez**, repoya veya Drive dokümanlarına yazılmaz |

## 5. Mevcut Yetkiler ile AI-05 Sonrası Önerilen Yetkilerin Ayrımı
### 5.1 Mevcut Yetkiler (AI-05 Öncesi Yürürlükte Olanlar)
- Taslak, mimari analiz, araştırma özeti, teknik spec ve öneri hazırlamak.
- Onaylanmış proje dokümanlarını ve kaynak kodunu salt-okunur incelemek.
- Görev paketine göre çalışma taslağı oluşturmak.
- Atanmış görev dalında (`task/<id>-<ad>`) ve kilitli `Allowed Paths` içinde kod/test değişikliği önermek ve güvenli yerel birim testlerini çalıştırmak.
- *(Mevcut durumda AI'ların otonom Git commit yetkisi yoktur; commit işlemleri kullanıcı kontrolündedir.)*

### 5.2 AI-05 Sonrası Önerilen Yetki *(Henüz Yürürlükte Değildir)*
- **Görev Dalına Commit Yetkisi:** Yalnızca AI-05 protokolü kullanıcı tarafından açıkça onaylanıp GitHub `main` dalına alındıktan sonra geçerli olmak üzere; aktif kodlayıcı (`SECONDARY_CODER` veya `AI-04` ile doğrulandıysa `PRIMARY_CODER`), **yalnızca atanmış görev dalına (`task/<id>-<ad>`)** ve `Allowed Paths` içinde atomik commit oluşturabilir.
- **Kesin Sınır:** Görev dalına commit yetkisi hiçbir koşulda otomatik olarak `main` dalına merge veya push yetkisi vermez.

## 6. Açık Kullanıcı Onayı Gereken İşler (Değişmez)
- **`main` dalına merge veya push yapmak** (görev dalı commit yetkisi otomatik `main` yetkisi vermez).
- Yeni bir AI rolü veya yeni bir AI yetkisi tanımlamak, genişletmek ya da etkinleştirmek.
- Geçmişi değiştiren Git işlemleri (`force-push`, `reset --hard`, dal silme) veya depo görünürlük/izin ayarlarını değiştirmek.
- Güvenlik, kimlik doğrulama, izin, ağ/TLS veya sandbox koruma kodlarını değiştirmek (`app/security/*`, `app/mcp_server.py`, `app/codex_bridge.py` vb.).
- Yerel makinede otomatik ajan/kabuk komutu çalıştırmak. *Not: `app/codex_bridge.py` içindeki fail-closed koruma (`_CODEX_OS_SANDBOX_VERIFIED = False`), gerçek Windows OS sandbox doğrulamasının tamamlandığı anlamına gelmez; gerçek OS sandbox kabul testi tamamlanmadan ve kullanıcı onayı alınmadan yerel yürütme açılmaz.*
- Yeni dış paket/bağımlılık eklemek veya üretim ortamına dağıtım yapmak.
- Dış dünyada sonuç doğuran her türlü operasyonel işlem (yayınlama, dış sistemlere istek/yazma, müşteri/kullanıcı iletişimi, ticari işlem).
- Reklam, abonelik, API kredisi, lisans veya araç için ödeme yapmak.
- Google Drive, GitHub veya hesap izinlerini değiştirmek; herhangi bir dosya/klasörü kalıcı silmek, taşımak ya da dışarıya paylaşmak; kullanıcının mevcut yedekleme düzenini değiştirmek veya devre dışı bırakmak.
- Kişisel veya üçüncü taraf verisini yeni bir hizmete aktarmak.

## 7. Bütünlük Yasakları
- **Aynı dosyada eşzamanlı yazma yasaktır:** Kilitli bir dosya yolu üzerinde ikinci bir AI eşzamanlı düzenleme yapamaz.
- **Drive senkronize Git klasörüne ve güvenli yedekleme alanına yazma yasaktır:** Bu alanlara AI yazması veya silmesi yapılamaz; kullanıcının mevcut yedekleme düzeni değiştirilmez ve devre dışı bırakılmaz.
- **Kendi işini onaylama yasaktır:** Kod veya kritik doküman üreten sağlayıcı kendi teslimatına bağımsız inceleme onayı veremez.
- **Durum ve güvenlik doğruluğu:** Gerçekleşmemiş iş veya gerçek test kanıtı bulunmayan teknik görev tamamlandı (`APPROVED`) işaretlenemez; doğrulanmamış güvenlik koruması kanıtlanmış özellik gibi gösterilemez.

## 8. Yetkili Ortamlarda Siber Güvenlik Araştırmaları İçin Özel Sınırlar
- Siber güvenlik araştırmaları yalnızca kullanıcının kendisine ait izole laboratuvar ortamlarında veya yazılı ve doğrulanabilir yetki kapsamı bulunan hedeflerde yürütülür.
- Yetkisiz tarama, istismar, kimlik bilgisi toplama, dış sistemlere izinsiz erişim veya zararlı yazılım üretimi kesinlikle yasaktır.
- Her araştırma görevi öncesinde kapsam, hedef sınırı ve yetki kanıtı kullanıcı tarafından onaylanır; hassas zafiyet bulguları veya test anahtarları herkese açık depolara, Drive dokümanlarına veya AI sohbetlerine yazılmaz.

## 9. Maliyet ve Kota Güvenliği
- Varsayılan çalışma biçimi yerel ve ücretsiz/mevcut kaynak sınırları içindedir.
- Claude'un `PRIMARY_CODER` olarak aktif kabul edilmesi `AI-04` ile ücretsiz erişim ve kullanım limitlerinin doğrulanmasına bağlıdır.
- Kullanıcı onayı olmadan ücretli servis, API kredisi, abonelik veya otomatik yeniden deneme döngüsü başlatılamaz.

## 10. Uygulama Alanı Kuralları: Dijital Medya ve Yayın (Modüler Ek)
- Dijital medya alt uygulaması kullanıldığında görsel, müzik, ses, font ve video varlıklarının kullanım hakları kaydedilir.
- Gerçek kişi, marka ve konumlarla ilgili yanıltıcı sunum yapılmaz; bilgi iddiaları birincil kaynakla doğrulanır.
- YouTube veya diğer platformlara video/içerik yükleme, yayınlama, zamanlama ve silme işlemleri açık kullanıcı onayı gerektirir.
