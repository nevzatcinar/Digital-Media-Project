from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from app.models import TaskCreate
from app.orchestrator import (
    TaskCancellationError,
    TaskNotFoundError,
    orchestrator,
)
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


@router.post('/{task_id}/cancel')
def cancel_task(task_id: str, response: Response):
    try:
        result = orchestrator.cancel_task(task_id)
    except TaskNotFoundError:
        raise HTTPException(status_code=404, detail='Task not found.') from None
    except TaskCancellationError:
        raise HTTPException(
            status_code=409,
            detail='Task cannot be cancelled in its current state.',
        ) from None

    response.status_code = 202 if result['cancellation_pending'] else 200
    return result
