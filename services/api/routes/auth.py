"""Authentication routes: registration, password login, verified Google OAuth, and token revocation."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import re
import time
from typing import Any, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
import httpx
from jose import JWTError, jwt as jose_jwt
from pydantic import BaseModel, EmailStr

from database.models.user import Membership, Organization, User
from database.repositories.audit_repository import AuditRepository
from database.repositories.telemetry_repository import (
    AgentConfigRepository,
    RevokedTokenRepository,
    WorkspacePolicyRepository,
)
from database.repositories.user_repository import (
    MembershipRepository,
    OrganizationRepository,
    UserRepository,
)
from packages.config.settings import get_settings
from packages.shared.auth import (
    create_access_token,
    hash_password,
    validate_password_strength,
    verify_password,
)
from packages.shared.constants import OrganizationRole
from packages.shared.errors import AuthError
from packages.shared.logging import get_logger
from services.api.dependencies import (
    get_current_organization,
    get_current_user,
    get_current_user_and_claims,
)
from services.api.rate_limit import rate_limit_auth

logger = get_logger("aegiscode.routes.auth")
router = APIRouter(prefix="/api/auth", tags=["Authentication"])


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    username: Optional[str] = None
    full_name: Optional[str] = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class GoogleAuthRequest(BaseModel):
    credential: Optional[str] = None
    access_token: Optional[str] = None


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


def _sanitize_username(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", raw.lower().replace(" ", "-"))
    return cleaned[:24] or f"dev-{uuid.uuid4().hex[:6]}"


async def _ensure_workspace_for_user(user: User) -> tuple[Organization, Membership]:
    """Resolve or provision the user's workspace organization, membership, and default policies."""
    org_repo = OrganizationRepository()
    mem_repo = MembershipRepository()

    org: Optional[Organization] = None
    mem: Optional[Membership] = None
    orgs = await org_repo.list({"owner_id": user.id}, limit=1)
    if orgs:
        org = orgs[0]
        mem = await mem_repo.get_membership(org.id, user.id)
        if not mem:
            mem = await mem_repo.create(
                Membership(organization_id=org.id, user_id=user.id, role=OrganizationRole.OWNER)
            )
    else:
        memberships = await mem_repo.list({"user_id": user.id}, limit=1)
        if memberships:
            org = await org_repo.get_by_id(memberships[0].organization_id)
            mem = memberships[0]

        if not org:
            base_slug = _sanitize_username(user.username)
            slug = base_slug
            if await org_repo.get_by_slug(slug):
                slug = f"{base_slug}-{uuid.uuid4().hex[:4]}"
            org = await org_repo.create(
                Organization(
                    name=f"{user.full_name or user.username}'s Workspace",
                    slug=slug,
                    owner_id=user.id,
                )
            )
            mem = await mem_repo.create(
                Membership(organization_id=org.id, user_id=user.id, role=OrganizationRole.OWNER)
            )

    assert org is not None
    assert mem is not None
    await asyncio.gather(
        WorkspacePolicyRepository().get_or_create_default(org.id),
        AgentConfigRepository().list_or_seed_for_org(org.id),
    )
    return org, mem


def _serialize_user(user: User, org: Organization, role: OrganizationRole | str) -> dict:
    role_val = role.value if isinstance(role, OrganizationRole) else str(role)
    return {
        "id": user.id,
        "email": user.email,
        "username": user.username,
        "full_name": user.full_name,
        "avatar_url": user.avatar_url,
        "github_username": user.github_username,
        "organization_id": org.id,
        "organization_name": org.name,
        "role": role_val,
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(
    req: RegisterRequest,
    _: None = Depends(rate_limit_auth),
):
    """Register a new user account, workspace organization, and default governance policies."""
    user_repo = UserRepository()
    audit_repo = AuditRepository()

    email_normalized = req.email.strip().lower()
    if await user_repo.get_by_email(email_normalized):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Email is already registered.")

    try:
        validate_password_strength(req.password)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message)

    desired_username = _sanitize_username(req.username or email_normalized.split("@")[0])
    if await user_repo.get_by_username(desired_username):
        if req.username:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username is already taken.")
        desired_username = f"{desired_username}-{uuid.uuid4().hex[:5]}"

    user = User(
        email=email_normalized,
        username=desired_username,
        full_name=(req.full_name or desired_username).strip(),
        hashed_password=hash_password(req.password),
        is_active=True,
    )
    user = await user_repo.create(user)
    org, mem = await _ensure_workspace_for_user(user)

    await audit_repo.log_action(
        organization_id=org.id,
        user_id=user.id,
        task_id="system",
        actor_type="user",
        actor_id=user.id,
        action="USER_REGISTERED",
        resource=f"user:{user.id}",
        result="SUCCESS",
        details={"email": email_normalized},
    )

    token = create_access_token({"sub": user.id, "org_id": org.id})
    return AuthResponse(access_token=token, user=_serialize_user(user, org, mem.role))


@router.post("/login", response_model=AuthResponse)
async def login(
    req: LoginRequest,
    _: None = Depends(rate_limit_auth),
):
    """Authenticate an existing user with email and bcrypt password verification."""
    user_repo = UserRepository()
    audit_repo = AuditRepository()

    email_normalized = req.email.strip().lower()
    user = await user_repo.get_by_email(email_normalized)
    if not user or not user.hashed_password or not verify_password(req.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is disabled.")

    org, mem = await _ensure_workspace_for_user(user)
    await audit_repo.log_action(
        organization_id=org.id,
        user_id=user.id,
        task_id="system",
        actor_type="user",
        actor_id=user.id,
        action="USER_LOGIN",
        resource=f"user:{user.id}",
        result="SUCCESS",
        details={"method": "password"},
    )

    token = create_access_token({"sub": user.id, "org_id": org.id})
    return AuthResponse(access_token=token, user=_serialize_user(user, org, mem.role))


_GOOGLE_HTTP_CLIENT: Optional[httpx.AsyncClient] = None
_GOOGLE_HTTP_LOOP: Optional[asyncio.AbstractEventLoop] = None
_GOOGLE_JWKS_CACHE: dict[str, Any] = {"keys": {}, "expires_at": 0.0}
_GOOGLE_CLIENT_STATUS_CACHE: dict[str, Any] = {"client_id": "", "valid": True, "error": None, "checked_at": 0.0}
_GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


def _get_google_http_client() -> httpx.AsyncClient:
    global _GOOGLE_HTTP_CLIENT, _GOOGLE_HTTP_LOOP
    loop = asyncio.get_running_loop()
    if _GOOGLE_HTTP_CLIENT is None or _GOOGLE_HTTP_CLIENT.is_closed or _GOOGLE_HTTP_LOOP != loop:
        _GOOGLE_HTTP_CLIENT = httpx.AsyncClient(timeout=8.0)
        _GOOGLE_HTTP_LOOP = loop
    return _GOOGLE_HTTP_CLIENT


async def _validate_google_client_id(client_id: str) -> tuple[bool, Optional[str]]:
    if not client_id:
        return False, "GOOGLE_CLIENT_ID is not configured."
    settings = get_settings()
    if settings.is_test:
        return True, None

    now = time.monotonic()
    if (
        _GOOGLE_CLIENT_STATUS_CACHE["client_id"] == client_id
        and now - _GOOGLE_CLIENT_STATUS_CACHE["checked_at"] < 300.0
    ):
        return _GOOGLE_CLIENT_STATUS_CACHE["valid"], _GOOGLE_CLIENT_STATUS_CACHE["error"]

    valid = True
    err_msg: Optional[str] = None
    try:
        client = _get_google_http_client()
        redirect_uri = (
            settings.FRONTEND_URL or ("" if settings.is_production else "http://localhost:3000")
        ).strip().rstrip("/")
        if not redirect_uri:
            return False, "FRONTEND_URL is not configured for Google OAuth validation."
        resp = await client.get(
            "https://accounts.google.com/o/oauth2/v2/auth",
            params={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "token",
                "scope": "openid email",
            },
            follow_redirects=False,
            timeout=4.0,
        )
        loc = resp.headers.get("location", "")
        if "/signin/oauth/error" in loc and "Cg5pbnZhbGlkX2NsaWVud" in loc:
            valid = False
            err_msg = (
                "Google rejected the configured GOOGLE_CLIENT_ID with 401 invalid_client "
                "(OAuth client not found in Google Cloud Console). Replace GOOGLE_CLIENT_ID and "
                "GOOGLE_CLIENT_SECRET in .env with an active Web OAuth 2.0 Client ID."
            )
            logger.warning(err_msg)
    except Exception as exc:
        logger.debug(f"Google Client ID live probe skipped: {exc}")

    _GOOGLE_CLIENT_STATUS_CACHE.update(
        {"client_id": client_id, "valid": valid, "error": err_msg, "checked_at": now}
    )
    return valid, err_msg


async def warm_google_jwks() -> None:
    """Best-effort JWKS + Client ID warm-up during API startup."""
    try:
        settings = get_settings()
        if settings.GOOGLE_CLIENT_ID and not settings.is_test:
            await asyncio.gather(
                _get_google_jwks(force_refresh=False),
                _validate_google_client_id(settings.GOOGLE_CLIENT_ID),
            )
    except Exception as exc:
        logger.debug(f"Google JWKS startup warm-up skipped: {exc}")


async def close_google_http_client() -> None:
    global _GOOGLE_HTTP_CLIENT, _GOOGLE_HTTP_LOOP
    if _GOOGLE_HTTP_CLIENT and not _GOOGLE_HTTP_CLIENT.is_closed:
        try:
            await _GOOGLE_HTTP_CLIENT.aclose()
        except Exception:
            pass
    _GOOGLE_HTTP_CLIENT = None
    _GOOGLE_HTTP_LOOP = None


async def _get_google_jwks(force_refresh: bool = False) -> dict[str, dict]:
    now = time.monotonic()
    if not force_refresh and _GOOGLE_JWKS_CACHE["keys"] and now < _GOOGLE_JWKS_CACHE["expires_at"]:
        return _GOOGLE_JWKS_CACHE["keys"]

    client = _get_google_http_client()
    resp = await client.get("https://www.googleapis.com/oauth2/v3/certs")
    if resp.status_code != 200:
        return _GOOGLE_JWKS_CACHE["keys"]

    data = resp.json()
    keys_by_kid = {str(k["kid"]): k for k in data.get("keys", []) if k.get("kid")}
    ttl = 3600.0
    cache_control = resp.headers.get("cache-control", "")
    m = re.search(r"max-age=(\d+)", cache_control)
    if m:
        ttl = max(300.0, min(86400.0, float(m.group(1))))
    _GOOGLE_JWKS_CACHE["keys"] = keys_by_kid
    _GOOGLE_JWKS_CACHE["expires_at"] = now + ttl
    return keys_by_kid


async def _verify_google_id_token(id_token: str, expected_client_id: str) -> dict:
    try:
        header = jose_jwt.get_unverified_header(id_token)
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Google ID token.",
        ) from exc

    kid = str(header.get("kid") or "")
    if kid:
        keys = await _get_google_jwks(force_refresh=False)
        jwk = keys.get(kid)
        if not jwk:
            keys = await _get_google_jwks(force_refresh=True)
            jwk = keys.get(kid)
        if jwk:
            try:
                info = jose_jwt.decode(
                    id_token,
                    jwk,
                    algorithms=[str(header.get("alg") or "RS256")],
                    audience=expected_client_id or None,
                    options={
                        "verify_aud": bool(expected_client_id),
                        "verify_at_hash": False,
                    },
                )
                if info.get("iss") not in _GOOGLE_ISSUERS:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Google token issuer mismatch.",
                    )
                if not info.get("email_verified") or not info.get("email") or not info.get("sub"):
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Google account email is not verified or missing identity claims.",
                    )
                return info
            except JWTError as exc:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid or expired Google ID token.",
                ) from exc

    client = _get_google_http_client()
    resp = await client.get(
        "https://oauth2.googleapis.com/tokeninfo",
        params={"id_token": id_token},
    )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Google ID token.",
        )
    info = resp.json()
    if expected_client_id and info.get("aud") != expected_client_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google token audience mismatch.",
        )
    if str(info.get("email_verified", "")).lower() != "true":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google account email is not verified.",
        )
    if not info.get("email") or not info.get("sub"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google token missing verified identity claims.",
        )
    return info


async def _verify_google_identity(req: GoogleAuthRequest) -> dict:
    """Strictly verify Google ID token (local JWKS cache + tokeninfo fallback) or OAuth access token."""
    if not req.credential and not req.access_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing Google credential or access_token.",
        )

    settings = get_settings()
    if not settings.GOOGLE_CLIENT_ID:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google OAuth is not configured on the server.",
        )

    if req.credential:
        return await _verify_google_id_token(req.credential, settings.GOOGLE_CLIENT_ID)

    if req.access_token:
        client = _get_google_http_client()
        ti_resp, ui_resp = await asyncio.gather(
            client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"access_token": req.access_token},
            ),
            client.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {req.access_token}"},
            ),
        )
        if ti_resp.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired Google access token.",
            )
        ti_data = ti_resp.json()
        if settings.GOOGLE_CLIENT_ID:
            aud_or_azp = {ti_data.get("aud"), ti_data.get("azp")}
            if settings.GOOGLE_CLIENT_ID not in aud_or_azp:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Google access token client mismatch.",
                )

        if ui_resp.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Failed to fetch verified Google profile.",
            )
        info = ui_resp.json()
        if not info.get("email") or not info.get("sub") or not info.get("email_verified"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Google profile email is missing or unverified.",
            )
        return info

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Missing Google credential or access_token.",
    )


@router.post("/google", response_model=AuthResponse)
async def google_login(
    req: GoogleAuthRequest,
    _: None = Depends(rate_limit_auth),
):
    """Authenticate via cryptographically verified Google OAuth credential/access token."""
    info = await _verify_google_identity(req)
    google_sub = str(info["sub"])
    email = str(info["email"]).strip().lower()
    full_name = info.get("name")
    avatar_url = info.get("picture")

    user_repo = UserRepository()
    audit_repo = AuditRepository()

    user = await user_repo.get_by_google_id(google_sub)
    if not user:
        user = await user_repo.get_by_email(email)
        if user:
            updates = {"google_id": google_sub}
            if avatar_url and not user.avatar_url:
                updates["avatar_url"] = avatar_url
            if full_name and not user.full_name:
                updates["full_name"] = full_name
            user = await user_repo.update(user.id, updates) or user
        else:
            base_uname = _sanitize_username(email.split("@")[0])
            uname = base_uname
            if await user_repo.get_by_username(uname):
                uname = f"{base_uname}-{uuid.uuid4().hex[:5]}"
            user = await user_repo.create(
                User(
                    email=email,
                    username=uname,
                    full_name=full_name or uname,
                    google_id=google_sub,
                    avatar_url=avatar_url,
                    is_active=True,
                )
            )

    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is disabled.")

    org, mem = await _ensure_workspace_for_user(user)
    await audit_repo.log_action(
        organization_id=org.id,
        user_id=user.id,
        task_id="system",
        actor_type="user",
        actor_id=user.id,
        action="USER_LOGIN",
        resource=f"user:{user.id}",
        result="SUCCESS",
        details={"method": "google_oauth"},
    )

    token = create_access_token({"sub": user.id, "org_id": org.id})
    return AuthResponse(access_token=token, user=_serialize_user(user, org, mem.role))


@router.post("/logout")
async def logout(
    pair: tuple[User, dict] = Depends(get_current_user_and_claims),
    current_org: Organization = Depends(get_current_organization),
):
    """Revoke current access token JTI so it cannot be reused."""
    user, claims = pair
    jti = claims.get("jti")
    exp_ts = claims.get("exp")
    if jti:
        expires_at = (
            datetime.fromtimestamp(int(exp_ts), tz=timezone.utc)
            if exp_ts
            else datetime.now(timezone.utc)
        )
        await RevokedTokenRepository().revoke(jti=jti, user_id=user.id, expires_at=expires_at)

    await AuditRepository().log_action(
        organization_id=current_org.id,
        user_id=user.id,
        task_id="system",
        actor_type="user",
        actor_id=user.id,
        action="USER_LOGOUT",
        resource=f"user:{user.id}",
        result="SUCCESS",
    )
    return {"status": "logged_out"}


@router.get("/config")
async def get_auth_config():
    """Return public authentication capabilities (never exposes secrets)."""
    settings = get_settings()
    cid = (settings.GOOGLE_CLIENT_ID or "").strip()
    valid, err = await _validate_google_client_id(cid)
    return {
        "google_enabled": bool(cid),
        "google_client_id": cid or None,
        "google_client_valid": valid if cid else False,
        "google_error": err if cid else None,
    }


@router.get("/me")
async def get_me(
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Return authenticated user profile and workspace role without sensitive fields."""
    mem = await MembershipRepository().get_membership(current_org.id, current_user.id)
    role = mem.role if mem else OrganizationRole.OWNER
    return _serialize_user(current_user, current_org, role)
