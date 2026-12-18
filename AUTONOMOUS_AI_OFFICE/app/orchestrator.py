import uuid
from app.agents.ceo import CEOAgent
from app.agents.cto import CTOAgent
from app.agents.research import ResearchAgent
from app.agents.creative import CreativeAgent
from app.agents.auditor import AuditorAgent
from app.database import connect
from app.models import utc_now

class Orchestrator:
    def __init__(self):
        self.ceo = CEOAgent()
        self.auditor = AuditorAgent()
        self.agents = {'CTO': CTOAgent(), 'RESEARCH': ResearchAgent(), 'CREATIVE': CreativeAgent()}

    def _event(self, conn, task_id: str, agent: str, event_type: str, message: str):
        conn.execute('INSERT INTO events(task_id, agent, event_type, message, created_at) VALUES(?,?,?,?,?)',
                     (task_id, agent, event_type, message, utc_now()))

    def create_task(self, title: str, description: str) -> str:
        task_id = str(uuid.uuid4())
        now = utc_now()
        with connect() as conn:
            conn.execute('INSERT INTO tasks(id,title,description,status,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                         (task_id, title, description, 'queued', now, now))
            self._event(conn, task_id, 'OWNER', 'TASK_CREATED', 'Görev oluşturuldu.')
        return task_id

    def run_task(self, task_id: str):
        with connect() as conn:
            task = conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not task or task['status'] not in ('queued', 'failed'):
                return
            agent_name = self.ceo.route(task['title'], task['description'])
            now = utc_now()
            conn.execute('UPDATE tasks SET status=?, assigned_agent=?, updated_at=? WHERE id=?',
                         ('in_progress', agent_name, now, task_id))
            self._event(conn, task_id, 'CEO', 'TASK_ROUTED', f'Görev {agent_name} ajanına yönlendirildi.')
            try:
                result = self.agents[agent_name].run(task['title'], task['description'])
                self._event(conn, task_id, agent_name, 'AGENT_COMPLETED', 'Uzman ajan demo çıktısını oluşturdu.')
                passed, audit = self.auditor.audit(task['title'], task['description'], result)
                status = 'completed' if passed else 'review'
                conn.execute('UPDATE tasks SET status=?, result=?, audit_result=?, updated_at=? WHERE id=?',
                             (status, result, audit, utc_now(), task_id))
                self._event(conn, task_id, 'AUDITOR', 'AUDIT_PASSED' if passed else 'AUDIT_REVIEW', audit)
            except Exception as exc:
                conn.execute('UPDATE tasks SET status=?, updated_at=? WHERE id=?', ('failed', utc_now(), task_id))
                self._event(conn, task_id, 'SYSTEM', 'TASK_FAILED', f'Beklenmeyen hata: {type(exc).__name__}')

    def list_tasks(self):
        with connect() as conn:
            return [dict(r) for r in conn.execute('SELECT * FROM tasks ORDER BY created_at DESC').fetchall()]

    def get_task(self, task_id: str):
        with connect() as conn:
            task = conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not task:
                return None
            events = [dict(r) for r in conn.execute('SELECT * FROM events WHERE task_id=? ORDER BY id', (task_id,)).fetchall()]
            return {'task': dict(task), 'events': events}

orchestrator = Orchestrator()
