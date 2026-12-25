import secrets
from fastapi import Header, HTTPException, Request
from pydantic import SecretStr
from app.config import settings

MIN_OWNER_TOKEN_BYTES = 32
INVALID_CONFIG_DETAIL = 'Owner authentication is not configured securely.'
INVALID_REQUEST_DETAIL = 'Invalid or missing owner token.'


def _is_usable_token(value: str | None) -> bool:
    if not isinstance(value, str) or not value.isascii():
        return False
    if len(value.encode('utf-8')) < MIN_OWNER_TOKEN_BYTES:
        return False
    return all(0x21 <= ord(character) <= 0x7E for character in value)


def validate_owner_token(
    x_owner_token: str | None,
    *,
    header_count: int = 1,
) -> bool:
    configured_secret = settings.owner_token
    expected = (
        configured_secret.get_secret_value()
        if isinstance(configured_secret, SecretStr)
        else None
    )
    if not _is_usable_token(expected):
        raise HTTPException(status_code=503, detail=INVALID_CONFIG_DETAIL)
    if header_count != 1 or not _is_usable_token(x_owner_token):
        raise HTTPException(status_code=401, detail=INVALID_REQUEST_DETAIL)
    if not secrets.compare_digest(x_owner_token, expected):
        raise HTTPException(status_code=401, detail=INVALID_REQUEST_DETAIL)
    return True


def require_owner(
    request: Request,
    x_owner_token: str | None = Header(default=None),
):
    header_count = sum(
        1
        for name, _value in request.scope.get('headers', [])
        if name.lower() == b'x-owner-token'
    )
    return validate_owner_token(x_owner_token, header_count=header_count)
