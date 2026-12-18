# Autonomous AI Office — MVP

Kullanıcının kendi bilgisayarında çalışan, çok ajanlı görev koordinasyon ofisinin ilk yerel sürümüdür.

## MVP kapsamı
- Görev oluşturma ve SQLite'a kalıcı kaydetme.
- CEO ajanının görevi CTO / RESEARCH / CREATIVE uzmanına yönlendirmesi.
- Uzman ajanın demo çıktısı üretmesi.
- Auditor ajanının temel kabul kontrolü yapması.
- Olay geçmişi ve Streamlit yönetim paneli.
- Owner token ile API koruması.

**Önemli:** Bu sürüm varsayılan olarak DEMO MODE'dadır. Gerçek Gemini, OpenAI, Perplexity veya Codex API çağrısı yapmaz; demo çıktıları gerçek araştırma/üretim olarak değerlendirilmemelidir. Gerçek model adaptörleri ve maliyet hesaplama ikinci aşamadadır. Mevcut denetçi yalnızca temel biçim kontrolleri yapar; olgusal doğruluk, telif veya güvenlik sertifikası değildir.

## Gereksinimler
- Python 3.11+
- Windows, macOS veya Linux

## Windows PowerShell kurulumu
1. Bu klasörü bilgisayarına indir veya Git ile klonla.
2. PowerShell'de bu klasöre gir.
3. Sanal ortam oluştur ve etkinleştir:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

4. `.env` dosyasını aç ve `OWNER_TOKEN` değerini uzun, tahmin edilmesi zor bir değerle değiştir. İlk kurulumda `DEMO_MODE=true` kalsın.
5. API sunucusunu başlat:

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

6. İkinci PowerShell penceresinde aynı klasöre gir, sanal ortamı etkinleştir ve paneli başlat:

```powershell
streamlit run dashboard/dashboard.py
```

7. Panelde `.env` içindeki OWNER_TOKEN değerini gir. Tarayıcıda Streamlit'in gösterdiği yerel adresi aç.

## İlk test
Panelden başlığı `YouTube içerik fikri` olan bir görev gönder. CEO görevi CREATIVE ajanına yönlendirmeli; uzman demo çıktısı üretmeli; AUDITOR denetlemeli; görev geçmişi panelde görünmelidir.

Testleri çalıştır:

```powershell
pytest -q
```

## Güvenlik notları
- `.env` dosyasını paylaşma veya GitHub'a yükleme; `.gitignore` ile dışlanır.
- İlk sürümde API yalnızca 127.0.0.1 üzerinde çalıştırılır.
- Bu paneli internete açma. Telefonla güvenli uzaktan erişim ikinci aşamada kurulacaktır.
- Dosya silme, yayınlama, ödeme veya dış sistem değiştirme işlevleri bu MVP'de uygulanmamıştır.
- Docker dosyası başlangıç içindir; güvenli üretim dağıtımı olarak değerlendirilmemelidir.

## Sonraki aşama
Gerçek model sağlayıcı adaptörleri, görev bütçesi ve token/maliyet kaydı, kontrollü yeniden deneme, insan onay kuyruğu, APScheduler, ayrıntılı ajan izinleri ve güvenli telefon erişimi eklenecektir.
