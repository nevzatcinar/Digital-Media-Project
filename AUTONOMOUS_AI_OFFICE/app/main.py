from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.config import settings
from app.database import init_db
from app.api.tasks import router as tasks_router
from app.security.rest_request_guard import RestTaskRequestGuard

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield

app = FastAPI(title=settings.app_name, version='0.1.0', lifespan=lifespan)
app.add_middleware(RestTaskRequestGuard)
app.include_router(tasks_router)

@app.get('/health')
def health():
    return {'status': 'ok', 'demo_mode': settings.demo_mode, 'app': settings.app_name}
