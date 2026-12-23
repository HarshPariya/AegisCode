"""GitHub App OAuth/installation, encrypted PAT connection, repo sync, and verified webhooks."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
import httpx
from urllib.parse import urlencode
from pydantic import BaseModel, Field

from database.models.repository import GitHubInstallation
from database.models.user import Organization, User
from database.repositories.audit_repository import AuditRepository
from database.repositories.repository_repository import (
    GitHubInstallationRepository,
    RepositoryRepository,
)
from database.repositories.user_repository import UserRepository
from integrations.github.client import GitHubAppClient
from integrations.github.webhooks import handle_github_webhook_event, verify_github_signature
from packages.config.settings import get_settings
from packages.shared.constants import OrganizationRole
from packages.shared.errors import GitHubIntegrationError, SecurityBlockError
from packages.shared.logging import get_logger
from services.api.dependencies import get_current_organization, get_current_user, require_org_role
from services.api.rate_limit import rate_limit_sensitive

logger = get_logger("aegiscode.routes.github")
router = APIRouter(prefix="/api/github", tags=["GitHub"])


class InstallationRegisterRequest(BaseModel):
    installation_id: int
    setup_action: Optional[str] = "install"
    state: Optional[str] = None


class PATConnectRequest(BaseModel):
    personal_access_token: str = Field(min_length=10, max_length=256)
    account_label: Optional[str] = None


def _sign_state_token(user_id: str, org_id: str, ttl_seconds: int = 900) -> str:
    settings = get_settings()
    payload = json.dumps(
        {
            "uid": user_id,
            "oid": org_id,
            "nonce": secrets.token_urlsafe(12),
            "exp": int(time.time()) + ttl_seconds,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("utf-8")
    sig = hmac.new(settings.resolved_jwt_secret.encode("utf-8"), b64.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_state_token(token: str, expected_org_id: str) -> dict:
    settings = get_settings()
    if "." not in token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed GitHub OAuth state token.")
    b64, sig = token.rsplit(".", 1)
    expected_sig = hmac.new(
        settings.resolved_jwt_secret.encode("utf-8"),
        b64.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected_sig, sig):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid GitHub OAuth state signature.")
    try:
        data = json.loads(base64.urlsafe_b64decode(b64.encode("utf-8")).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Corrupted GitHub OAuth state.") from exc
    if int(data.get("exp", 0)) < int(time.time()):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Expired GitHub OAuth state token.")
    if data.get("oid") != expected_org_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="GitHub OAuth state organization mismatch.")
    return data


def _validate_pat_scopes(headers: httpx.Headers) -> None:
    """Reject classic PATs that lack repo/public_repo scope before storing them."""
    raw_scopes = headers.get("X-OAuth-Scopes")
    if raw_scopes is None:
        return  # Fine-grained PATs do not return X-OAuth-Scopes
    scopes = {s.strip().lower() for s in raw_scopes.split(",") if s.strip()}
    if not ({"repo", "public_repo"} & scopes):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "GitHub token is missing the 'repo' scope required to read repositories, "
                "push branches, and create Pull Requests. Generate a new Classic PAT with 'repo' enabled."
            ),
        )


async def _upsert_repositories_batch(
    org_id: str,
    installation_id: int,
    repos_data: list[dict],
    *,
    prune_stale: bool = False,
) -> list[dict]:
    """Upsert synced GitHub repositories with bounded concurrency and optional stale-repo pruning."""
    repo_repo = RepositoryRepository()
    synced: list[dict] = []
    if repos_data:
        sem = asyncio.Semaphore(10)

        async def _save(item: dict) -> dict:
            async with sem:
                saved = await repo_repo.upsert_from_github(org_id, installation_id, item)
                return saved.model_dump()

        synced = await asyncio.gather(*(_save(item) for item in repos_data))

    if prune_stale:
        active_gh_ids = {int(r["id"]) for r in repos_data if r.get("id") is not None}
        existing = await repo_repo.list(
            {"organization_id": org_id, "github_installation_id": installation_id},
            limit=500,
        )
        for repo in existing:
            if (
                repo.organization_id == org_id
                and repo.github_repo_id is not None
                and int(repo.github_repo_id) not in active_gh_ids
            ):
                await repo_repo.delete(repo.id)
    return synced


def _serialize_installation(inst: GitHubInstallation) -> dict:
    """Serialize installation safely — NEVER includes access_token."""
    return {
        "id": inst.id,
        "organization_id": inst.organization_id,
        "installation_id": inst.installation_id,
        "account_login": inst.account_login,
        "account_type": inst.account_type,
        "auth_type": inst.auth_type,
        "permissions": inst.permissions,
        "created_at": inst.created_at.isoformat() if inst.created_at else None,
        "updated_at": inst.updated_at.isoformat() if inst.updated_at else None,
    }


@router.get("/status")
async def github_connection_status(
    current_org: Organization = Depends(get_current_organization),
):
    """Return honest GitHub App readiness and sanitized workspace connections."""
    gh_client = GitHubAppClient()
    insts = await GitHubInstallationRepository().list_by_org(current_org.id)
    repos = await RepositoryRepository().list_by_org(current_org.id, limit=500)
    return {
        "app_configured": gh_client.is_configured,
        "connected": len(insts) > 0,
        "installations_count": len(insts),
        "repositories_count": len(repos),
        "installations": [_serialize_installation(i) for i in insts],
    }


@router.get("/install-url")
async def get_github_install_url(
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Generate a signed GitHub App installation URL."""
    settings = get_settings()
    gh_client = GitHubAppClient()
    state = _sign_state_token(current_user.id, current_org.id)
    app_slug = settings.GITHUB_APP_SLUG or "aegiscode"
    install_url = f"https://github.com/apps/{app_slug}/installations/new?state={state}"
    return {
        "install_url": install_url,
        "state": state,
        "app_configured": gh_client.is_configured,
        "callback_url": settings.GITHUB_CALLBACK_URL or f"{settings.BACKEND_URL.rstrip('/')}/api/github/callback",
    }


@router.get("/callback")
async def github_oauth_callback(
    installation_id: Optional[int] = Query(default=None),
    setup_action: Optional[str] = Query(default="install"),
    state: Optional[str] = Query(default=None),
    code: Optional[str] = Query(default=None),
):
    """Receive GitHub App installation/OAuth redirect and forward cleanly to frontend /repositories."""
    settings = get_settings()
    params = {}
    if installation_id is not None:
        params["installation_id"] = str(installation_id)
    if setup_action:
        params["setup_action"] = setup_action
    if state:
        params["state"] = state
    if code:
        params["code"] = code
    qs = f"?{urlencode(params)}" if params else ""
    target = f"{settings.FRONTEND_URL.rstrip('/')}/repositories{qs}"
    return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)


@router.post("/installations/register")
async def register_installation(
    req: InstallationRegisterRequest,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
    _: None = Depends(rate_limit_sensitive),
):
    """Verify state token, validate App installation against GitHub API, and sync repositories."""
    settings = get_settings()
    if req.state:
        _verify_state_token(req.state, current_org.id)
    elif settings.is_production:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Signed GitHub state token is required to bind installation securely.",
        )

    inst_col = await GitHubInstallationRepository()._col()
    claimed_other = await inst_col.find_one(
        {"installation_id": req.installation_id, "organization_id": {"$ne": current_org.id}}
    )
    if claimed_other:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This GitHub App installation is already linked to another organization.",
        )

    gh_client = GitHubAppClient()
    if not gh_client.is_configured:
        raise GitHubIntegrationError(
            "GitHub App credentials (GITHUB_APP_ID / GITHUB_PRIVATE_KEY) are not configured on the backend."
        )

    matched = await gh_client.get_installation(req.installation_id)
    permissions = matched.get("permissions") or {}
    gh_client.validate_installation_permissions(permissions)

    account = matched.get("account") or {}
    account_login = account.get("login") or f"installation-{req.installation_id}"
    account_type = account.get("type") or "Organization"

    repos_data = await gh_client.list_repositories(req.installation_id)

    inst = GitHubInstallation(
        organization_id=current_org.id,
        installation_id=req.installation_id,
        account_login=account_login,
        account_type=account_type,
        permissions=permissions,
        events=matched.get("events") or [],
        auth_type="app",
        target_id=account.get("id"),
    )
    await GitHubInstallationRepository().upsert(inst)

    synced = await _upsert_repositories_batch(current_org.id, req.installation_id, repos_data)

    await AuditRepository().log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id="system",
        actor_type="user",
        actor_id=current_user.id,
        action="GITHUB_APP_INSTALLED",
        resource=f"installation:{req.installation_id}",
        result="SUCCESS",
        details={"account_login": account_login, "synced_count": len(synced)},
    )
    return {
        "installation": _serialize_installation(inst),
        "synced_count": len(synced),
        "repositories": synced,
    }


@router.post("/pat/connect")
async def connect_github_pat(
    req: PATConnectRequest,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
    _: None = Depends(rate_limit_sensitive),
):
    """Connect GitHub via encrypted Personal Access Token and sync accessible repositories."""
    pat = req.personal_access_token.strip()
    gh_client = GitHubAppClient()

    async with httpx.AsyncClient(timeout=15.0) as client:
        user_resp = await client.get(
            "https://api.github.com/user",
            headers=gh_client._headers(pat, bearer=True),
        )
    if user_resp.status_code in (401, 403):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid, expired, or unauthorized GitHub Personal Access Token.",
        )
    if user_resp.status_code != 200:
        raise GitHubIntegrationError(f"GitHub authentication failed (HTTP {user_resp.status_code}).")

    _validate_pat_scopes(user_resp.headers)

    gh_user = user_resp.json()
    gh_user_id = int(gh_user.get("id") or 1)
    gh_login = gh_user.get("login") or req.account_label or "github-user"
    synthetic_install_id = -abs(gh_user_id)

    repos_data = await gh_client.list_pat_repositories(pat)
    perms_present = [r.get("permissions") for r in repos_data if isinstance(r.get("permissions"), dict)]
    if repos_data and len(perms_present) == len(repos_data):
        if not any(
            p.get("push") or p.get("admin") or p.get("maintain")
            for p in perms_present
            if isinstance(p, dict)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "GitHub token only grants read-only access to accessible repositories. "
                    "Grant 'Contents: Read and write' and 'Pull requests: Read and write'."
                ),
            )

    inst = GitHubInstallation(
        organization_id=current_org.id,
        installation_id=synthetic_install_id,
        account_login=gh_login,
        account_type=gh_user.get("type") or "User",
        permissions={"contents": "write", "pull_requests": "write"},
        auth_type="pat",
        access_token=pat,
        target_id=gh_user_id,
    )
    await GitHubInstallationRepository().upsert(inst)

    await UserRepository().update(
        current_user.id,
        {"github_user_id": str(gh_user_id), "github_username": gh_login},
    )

    synced = await _upsert_repositories_batch(
        current_org.id,
        synthetic_install_id,
        repos_data,
        prune_stale=True,
    )

    await AuditRepository().log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id="system",
        actor_type="user",
        actor_id=current_user.id,
        action="GITHUB_PAT_CONNECTED",
        resource=f"github:{gh_login}",
        result="SUCCESS",
        details={"synced_count": len(synced)},
    )
    return {
        "installation": _serialize_installation(inst),
        "synced_count": len(synced),
        "repositories": synced,
    }


@router.get("/installations")
async def list_installations(
    current_org: Organization = Depends(get_current_organization),
):
    """List workspace GitHub connections without exposing stored credentials."""
    insts = await GitHubInstallationRepository().list_by_org(current_org.id)
    return [_serialize_installation(i) for i in insts]


@router.post("/installations/{installation_id}/sync")
async def sync_installation(
    installation_id: int,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
    _: None = Depends(rate_limit_sensitive),
):
    """Sync repositories for a specific workspace installation with full pagination."""
    inst_repo = GitHubInstallationRepository()
    inst = await inst_repo.get_by_installation_id(installation_id, organization_id=current_org.id)
    if not inst:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="GitHub installation not found.")

    gh_client = GitHubAppClient()
    if inst.auth_type == "pat":
        if not inst.access_token:
            raise GitHubIntegrationError("Stored PAT credential is missing; please reconnect GitHub.")
        repos_data = await gh_client.list_pat_repositories(inst.access_token)
    else:
        repos_data = await gh_client.list_repositories(inst.installation_id)

    synced = await _upsert_repositories_batch(
        current_org.id,
        inst.installation_id,
        repos_data,
        prune_stale=True,
    )

    return {"synced_count": len(synced), "repositories": synced}


@router.delete("/installations/{installation_id}")
async def disconnect_installation(
    installation_id: int,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Remove GitHub connection and its synced repository metadata (OWNER/ADMIN only)."""
    inst_repo = GitHubInstallationRepository()
    repo_repo = RepositoryRepository()

    inst = await inst_repo.get_by_installation_id(installation_id, organization_id=current_org.id)
    if not inst:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="GitHub installation not found.")

    await repo_repo.delete_by_installation(current_org.id, inst.installation_id)
    await inst_repo.delete_by_installation_and_org(inst.installation_id, current_org.id)

    await AuditRepository().log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id="system",
        actor_type="user",
        actor_id=current_user.id,
        action="GITHUB_DISCONNECTED",
        resource=f"installation:{installation_id}",
        result="SUCCESS",
    )
    return {"status": "disconnected", "installation_id": installation_id}


@router.post("/webhooks")
async def github_webhook(
    request: Request,
    x_github_event: str = Header(..., alias="X-GitHub-Event"),
    x_hub_signature_256: Optional[str] = Header(default=None, alias="X-Hub-Signature-256"),
    x_github_delivery: Optional[str] = Header(default=None, alias="X-GitHub-Delivery"),
    _: None = Depends(rate_limit_sensitive),
):
    """Receive and verify GitHub webhook deliveries with HMAC-SHA256 & replay defense."""
    settings = get_settings()
    body = await request.body()
    try:
        verify_github_signature(
            payload=body,
            signature=x_hub_signature_256 or "",
            secret=settings.GITHUB_WEBHOOK_SECRET or "",
        )
    except SecurityBlockError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=exc.message)

    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON webhook payload.") from exc

    return await handle_github_webhook_event(
        event_type=x_github_event,
        payload=payload,
        delivery_id=x_github_delivery,
    )
