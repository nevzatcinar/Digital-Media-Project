import os
import httpx
import streamlit as st

st.set_page_config(page_title='Autonomous AI Office', page_icon='🏢', layout='wide')
st.title('🏢 Autonomous AI Office')
st.caption('Yerel MVP · Demo ajanlar · Veriler bilgisayarındaki SQLite dosyasında tutulur.')
api_url = st.sidebar.text_input('API adresi', os.getenv('OFFICE_API_URL', 'http://127.0.0.1:8000')).rstrip('/')
token = st.sidebar.text_input('Owner token', type='password', help='.env dosyasındaki OWNER_TOKEN değeri')
headers = {'X-Owner-Token': token}

if not token:
    st.info('Başlamak için sol menüye .env içindeki OWNER_TOKEN değerini gir.')
    st.stop()

try:
    health = httpx.get(f'{api_url}/health', timeout=3).json()
    st.sidebar.success('API bağlantısı hazır' if health.get('status') == 'ok' else 'API yanıtı bekleniyor')
except Exception:
    st.error('API sunucusuna ulaşılamıyor. Önce FastAPI sunucusunu çalıştır.')
    st.stop()

st.subheader('Yeni görev')
with st.form('new_task'):
    title = st.text_input('Görev başlığı', placeholder='Örn. YouTube niş fikirlerini araştır')
    description = st.text_area('Görev açıklaması', placeholder='Beklenen sonucu ve sınırları yaz...', height=130)
    submitted = st.form_submit_button('Görevi CEO ajanına gönder')
    if submitted:
        try:
            response = httpx.post(f'{api_url}/api/tasks', headers=headers,
                json={'title': title, 'description': description}, timeout=10)
            response.raise_for_status()
            st.success(f"Görev kuyruğa alındı: {response.json()['task_id']}")
        except Exception as exc:
            st.error(f'Görev oluşturulamadı: {exc}')

st.divider()
left, right = st.columns([1, 1])
try:
    response = httpx.get(f'{api_url}/api/tasks', headers=headers, timeout=10)
    response.raise_for_status()
    tasks = response.json()
    with left:
        st.subheader('Görev geçmişi')
        if tasks:
            st.dataframe([{'Başlık': t['title'], 'Durum': t['status'], 'Ajan': t['assigned_agent'] or 'CEO bekliyor', 'Oluşturma': t['created_at']} for t in tasks], use_container_width=True, hide_index=True)
        else:
            st.write('Henüz görev yok.')
    with right:
        st.subheader('Görev ayrıntısı')
        choices = {f"{t['title']} · {t['id'][:8]}": t['id'] for t in tasks}
        if choices:
            selected = st.selectbox('Görev seç', list(choices.keys()))
            detail = httpx.get(f"{api_url}/api/tasks/{choices[selected]}", headers=headers, timeout=10).json()
            st.write('**Durum:**', detail['task']['status'])
            st.write('**Atanan ajan:**', detail['task']['assigned_agent'])
            st.write('**Ajan çıktısı**')
            st.text(detail['task']['result'] or 'Henüz sonuç yok.')
            st.write('**Denetim**')
            st.text(detail['task']['audit_result'] or 'Henüz denetim yok.')
            with st.expander('Olay geçmişi'):
                for event in detail['events']:
                    st.write(f"{event['created_at']} · {event['agent']} · {event['event_type']}")
                    st.caption(event['message'])
except Exception as exc:
    st.error(f'Görevler alınamadı: {exc}')

st.caption('Güvenlik: API yalnızca localhost üzerinde dinler. Dış ağdan erişime açma; uzaktan erişim sonraki aşamada güvenli tünel ve ek kimlik doğrulamayla kurulacaktır.')
