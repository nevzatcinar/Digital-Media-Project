import os
import httpx
import streamlit as st

st.set_page_config(
    page_title="Autonomous AI Office",
    page_icon="🏢",
    layout="wide"
)

st.title("🏢 Autonomous AI Office")
st.caption(
    "Yerel yapay zekâ ofisi · Çoklu ajan yönetimi · "
    "SQLite görev kayıtları"
)

# --------------------------------------------------
# API BAĞLANTISI
# --------------------------------------------------

api_url = st.sidebar.text_input(
    "API adresi",
    os.getenv("OFFICE_API_URL", "http://127.0.0.1:8000")
).rstrip("/")

token = st.sidebar.text_input(
    "Owner token",
    type="password",
    help=".env dosyasındaki OWNER_TOKEN değeri"
)

headers = {"X-Owner-Token": token}

if not token:
    st.info("Başlamak için sol menüye OWNER_TOKEN değerini gir.")
    st.stop()

try:
    health_response = httpx.get(
        f"{api_url}/health",
        timeout=3
    )
    health_response.raise_for_status()
    health = health_response.json()

    if health.get("status") == "ok":
        st.sidebar.success("API bağlantısı hazır")
    else:
        st.sidebar.warning("API yanıtı bekleniyor")

except Exception:
    st.sidebar.error("API bağlantısı kurulamadı.")
    st.error(
        "FastAPI sunucusunun çalıştığını kontrol et. "
        "API adresi: http://127.0.0.1:8000"
    )
    st.stop()

# --------------------------------------------------
# GÖREVLERİ AL
# --------------------------------------------------

try:
    response = httpx.get(
        f"{api_url}/api/tasks",
        headers=headers,
        timeout=10
    )
    response.raise_for_status()
    tasks = response.json()

except Exception as exc:
    st.error(f"Görevler alınamadı: {exc}")
    st.stop()

# --------------------------------------------------
# ÜST PANEL
# --------------------------------------------------

st.divider()

top_left, top_right = st.columns([4, 1])

with top_left:
    st.subheader("Ofis kontrol merkezi")
    st.caption("Ajanların görevlerini ve çalışma sonuçlarını takip et.")

with top_right:
    st.button("🔄 Paneli yenile")

total_tasks = len(tasks)
completed_tasks = sum(
    1 for task in tasks if task["status"] == "completed"
)
active_tasks = sum(
    1 for task in tasks
    if task["status"] in ("queued", "in_progress")
)
review_tasks = sum(
    1 for task in tasks if task["status"] == "review"
)
failed_tasks = sum(
    1 for task in tasks if task["status"] == "failed"
)

m1, m2, m3, m4, m5 = st.columns(5)

m1.metric("Toplam görev", total_tasks)
m2.metric("Tamamlanan", completed_tasks)
m3.metric("Devam eden", active_tasks)
m4.metric("İnceleme bekleyen", review_tasks)
m5.metric("Başarısız", failed_tasks)

st.divider()

# --------------------------------------------------
# AJAN EKİBİ
# --------------------------------------------------

st.subheader("🤖 Yapay zekâ ekibi")

agent_columns = st.columns(5)

agents = [
    ("CEO", "Yönetim ve görev dağıtımı"),
    ("CTO", "Yazılım ve teknik işler"),
    ("RESEARCH", "Araştırma ve analiz"),
    ("CREATIVE", "İçerik ve yaratıcı üretim"),
    ("AUDITOR", "Kalite kontrol ve denetim")
]

for column, agent in zip(agent_columns, agents):
    with column:
        st.markdown(f"### {agent[0]}")
        st.caption(agent[1])
        st.success("Sistem içinde kayıtlı")

st.divider()

# --------------------------------------------------
# YENİ GÖREV
# --------------------------------------------------

st.subheader("📌 Yeni görev oluştur")

with st.form("new_task"):
    title = st.text_input(
        "Görev başlığı",
        placeholder="Örn. YouTube kanal stratejisi araştırması"
    )

    description = st.text_area(
        "Görev açıklaması",
        placeholder="Beklenen sonucu, kapsamı ve sınırları yaz.",
        height=120
    )

    submitted = st.form_submit_button(
        "Görevi CEO ajanına gönder"
    )

    if submitted:
        if len(title.strip()) < 3 or len(description.strip()) < 5:
            st.warning("Lütfen görev başlığını ve açıklamasını doldur.")
        else:
            try:
                result = httpx.post(
                    f"{api_url}/api/tasks",
                    headers=headers,
                    json={
                        "title": title,
                        "description": description
                    },
                    timeout=10
                )

                result.raise_for_status()

                st.success(
                    f"Görev oluşturuldu: {result.json()['task_id']}"
                )

            except Exception as exc:
                st.error(f"Görev oluşturulamadı: {exc}")

st.divider()

# --------------------------------------------------
# GÖREV GEÇMİŞİ VE AYRINTILAR
# --------------------------------------------------

left, right = st.columns([1, 1])

with left:
    st.subheader("📋 Görev geçmişi")

    if tasks:
        task_table = []

        for task in tasks:
            task_table.append({
                "Başlık": task["title"],
                "Durum": task["status"],
                "Atanan ajan": task["assigned_agent"] or "CEO",
                "Oluşturma": task["created_at"]
            })

        st.dataframe(
            task_table,
            use_container_width=True,
            hide_index=True
        )

    else:
        st.info("Henüz oluşturulmuş görev bulunmuyor.")

with right:
    st.subheader("🔎 Görev ayrıntısı")

    choices = {
        f"{task['title']} · {task['id'][:8]}": task["id"]
        for task in tasks
    }

    if choices:
        selected = st.selectbox(
            "İncelenecek görevi seç",
            list(choices.keys())
        )

        try:
            detail_response = httpx.get(
                f"{api_url}/api/tasks/{choices[selected]}",
                headers=headers,
                timeout=10
            )

            detail_response.raise_for_status()
            detail = detail_response.json()

            task = detail["task"]
            events = detail["events"]

            st.write("**Görev durumu:**", task["status"])
            st.write(
                "**Atanan ajan:**",
                task["assigned_agent"] or "Henüz atanmadı"
            )

            st.write("**Ajan çıktısı**")
            st.text(task["result"] or "Henüz sonuç oluşturulmadı.")

            st.write("**Auditor denetimi**")
            st.text(
                task["audit_result"] or "Henüz denetim yapılmadı."
            )

            st.divider()

            st.markdown("### 🔄 Ajan işlem akışı")

            if events:
                for event in events:
                    st.markdown(
                        f"**{event['agent']}** — {event['event_type']}"
                    )
                    st.caption(
                        f"{event['created_at']} · {event['message']}"
                    )
            else:
                st.info("Henüz işlem kaydı bulunmuyor.")

        except Exception as exc:
            st.error(f"Görev ayrıntısı alınamadı: {exc}")

    else:
        st.info("Detayını görüntülemek için önce bir görev oluştur.")

# --------------------------------------------------
# GÜVENLİK
# --------------------------------------------------

st.divider()

st.caption(
    "Güvenlik: API yalnızca localhost üzerinde çalışır. "
    "Uzaktan erişim sonraki aşamada güvenli kimlik doğrulama "
    "ve tünel altyapısıyla kurulacaktır."
)