import secrets
from fastapi import Header, HTTPException
from app.config import settings

def require_owner(x_owner_token: str | None = Header(default=None)):
    expected = settings.owner_token
    if not expected or expected == 'change-this-local-owner-token':
        raise HTTPException(status_code=503, detail='Önce .env içinde güçlü bir OWNER_TOKEN belirleyin.')
    if not x_owner_token or not secrets.compare_digest(x_owner_token, expected):
        raise HTTPException(status_code=401, detail='Geçersiz veya eksik OWNER_TOKEN.')
    return True
