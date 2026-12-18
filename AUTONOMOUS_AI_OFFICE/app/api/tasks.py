from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from app.models import TaskCreate
from app.orchestrator import orchestrator
from app.security.permissions import require_owner

router = APIRouter(prefix='/api/tasks', tags=['tasks'], dependencies=[Depends(require_owner)])

@router.post('', status_code=202)
def create_task(payload: TaskCreate, background_tasks: BackgroundTasks):
    task_id = orchestrator.create_task(payload.title, payload.description)
    background_tasks.add_task(orchestrator.run_task, task_id)
    return {'task_id': task_id, 'status': 'queued', 'message': 'Görev kuyruğa alındı.'}

@router.get('')
def list_tasks():
    return orchestrator.list_tasks()

@router.get('/{task_id}')
def get_task(task_id: str):
    item = orchestrator.get_task(task_id)
    if not item:
        raise HTTPException(status_code=404, detail='Görev bulunamadı.')
    return item
