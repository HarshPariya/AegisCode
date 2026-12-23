"""Authentication helpers: password hashing, strength validation, JWT creation & decoding."""
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import bcrypt
from jose import JWTError, jwt
from packages.config.settings import get_settings
from packages.shared.errors import AuthError


def hash_password(plain: str) -> str:
    """Hash a password with bcrypt (cost 12)."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """Verify a plaintext password against a bcrypt hash."""
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def validate_password_strength(password: str) -> None:
    """Enforce baseline password complexity for new accounts."""
    if len(password) < 8:
        raise AuthError("Password must be at least 8 characters long.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"[0-9!@#$%^&*()_+\-=\[\]{};':\"\\|,.<>/?]", password):
        raise AuthError("Password must include at least one letter and one number or symbol.")


def create_access_token(data: Dict[str, Any], expires_delta: timedelta | None = None) -> str:
    """Issue a signed JWT with unique jti for revocation support."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    payload = data.copy()
    payload.update({
        "iat": int(now.timestamp()),
        "exp": expire,
        "jti": payload.get("jti") or str(uuid.uuid4()),
        "type": "access",
    })
    return jwt.encode(payload, settings.resolved_jwt_secret, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> Dict[str, Any]:
    """Verify signature and expiration of a JWT access token."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.resolved_jwt_secret,
            algorithms=[settings.JWT_ALGORITHM],
        )
        if not payload.get("sub"):
            raise AuthError("Token missing subject claim.")
        return payload
    except JWTError as exc:
        raise AuthError("Invalid or expired access token.") from exc
