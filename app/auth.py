import hashlib
import secrets

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import ApiKey, Tenant

KEY_PREFIX = "mb_test_"
_bearer = HTTPBearer(auto_error=False)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


def issue_api_key(db: Session, tenant_id: str) -> str:
    """Creates a key and returns the plaintext ONCE. Only the hash is stored."""
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    db.add(ApiKey(tenant_id=tenant_id, prefix=raw[:12], key_hash=hash_api_key(raw)))
    return raw


def _unauthorized() -> HTTPException:
    return HTTPException(401, "Missing or invalid API key",
                         headers={"WWW-Authenticate": "Bearer"})


def get_current_tenant(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> Tenant:
    if creds is None:
        raise _unauthorized()
    key = db.scalar(select(ApiKey).where(
        ApiKey.key_hash == hash_api_key(creds.credentials),
        ApiKey.revoked_at.is_(None)))
    if key is None:
        raise _unauthorized()
    return db.get(Tenant, key.tenant_id)
