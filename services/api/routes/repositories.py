"""Connected repository discovery, full sync, branch listing, and metadata indexing."""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from database.models.repository import Repository
from database.models.user import Organization, User
from database.repositories.audit_repository import AuditRepository
from database.repositories.repository_repository import (
    GitHubInstallationRepository,
    RepositoryRepository,
)
from integrations.github.client import GitHubAppClient
from packages.shared.constants import OrganizationRole
from packages.shared.errors import GitHubIntegrationError
from packages.shared.logging import get_logger
from services.api.dependencies import get_current_organization, get_current_user, require_org_role
from services.api.rate_limit import rate_limit_sensitive
from services.api.routes.github import _upsert_repositories_batch

logger = get_logger("aegiscode.routes.repositories")
router = APIRouter(prefix="/api/repositories", tags=["Repositories"])


async def _resolve_repo_token(repo: Repository, organization_id: str) -> str:
    """Resolve decrypted PAT or App installation token strictly scoped to current_org."""
    inst_repo = GitHubInstallationRepository()
    inst = None
    inst_id = repo.github_installation_id if repo.github_installation_id is not None else repo.installation_id
    if inst_id is not None:
        inst = await inst_repo.get_by_installation_id(inst_id, organization_id=organization_id)
    if not inst:
        insts = await inst_repo.list_by_org(organization_id)
        if insts:
            inst = insts[0]
    if not inst:
        raise GitHubIntegrationError("No connected GitHub installation found for this workspace.")
    if inst.auth_type == "pat":
        if not inst.access_token:
            raise GitHubIntegrationError("Stored GitHub PAT token missing; please reconnect GitHub.")
        return inst.access_token
    return await GitHubAppClient().get_installation_token(inst.installation_id)


@router.get("")
async def list_repositories(
    search: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    current_org: Organization = Depends(get_current_organization),
):
    """List repositories belonging to the active organization."""
    query: dict = {"organization_id": current_org.id}
    if search:
        safe_q = re.escape(search.strip()[:120])
        if safe_q:
            query["full_name"] = {"$regex": safe_q, "$options": "i"}
    repos = await RepositoryRepository().list(query=query, skip=skip, limit=limit, sort_field="updated_at")
    return [r.model_dump() for r in repos]


@router.post("/sync")
async def sync_repositories(
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
    _: None = Depends(rate_limit_sensitive),
):
    """Synchronize all repositories across all workspace GitHub connections with full pagination."""
    inst_repo = GitHubInstallationRepository()
    gh_client = GitHubAppClient()

    installations = await inst_repo.list_by_org(current_org.id)
    if not installations:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No GitHub installation or Personal Access Token is connected to this workspace.",
        )

    synced = []
    errors = []
    for inst in installations:
        try:
            gh_repos = (
                await gh_client.list_pat_repositories(inst.access_token or "")
                if inst.auth_type == "pat"
                else await gh_client.list_repositories(inst.installation_id)
            )
            synced.extend(await _upsert_repositories_batch(current_org.id, inst.installation_id, gh_repos))
        except Exception as exc:
            logger.warning(f"Sync failed for installation {inst.installation_id}: {exc}")
            errors.append(f"{inst.account_login}: {exc}")

    await AuditRepository().log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id="system",
        actor_type="user",
        actor_id=current_user.id,
        action="REPOSITORIES_SYNCED",
        resource=f"organization:{current_org.id}",
        result="PARTIAL" if errors else "SUCCESS",
        details={"synced_count": len(synced), "errors": errors},
    )

    return {
        "synced_count": len(synced),
        "repositories": synced,
        "errors": errors,
    }


@router.get("/{repo_id}")
async def get_repository(
    repo_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    repo = await RepositoryRepository().get_by_id_or_slug(current_org.id, repo_id)
    if not repo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found.")
    return repo.model_dump()


@router.get("/{repo_id}/branches")
async def list_repository_branches(
    repo_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    """Fetch real branches from GitHub for base branch selection."""
    repo = await RepositoryRepository().get_by_id_or_slug(current_org.id, repo_id)
    if not repo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found.")

    token = await _resolve_repo_token(repo, current_org.id)
    branches = await GitHubAppClient().list_branches(repo.full_name, token)
    return {
        "repository_id": repo.id,
        "full_name": repo.full_name,
        "default_branch": repo.default_branch,
        "branches": [
            {
                "name": b["name"],
                "protected": bool(b.get("protected", False)),
                "sha": (b.get("commit") or {}).get("sha"),
            }
            for b in branches
        ],
    }


@router.post("/{repo_id}/index")
async def refresh_repository_head(
    repo_id: str,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_org: Organization = Depends(get_current_organization),
):
    """Verify live default branch HEAD commit SHA via GitHub REST API."""
    repo_repo = RepositoryRepository()
    repo = await repo_repo.get_by_id_or_slug(current_org.id, repo_id)
    if not repo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found.")

    token = await _resolve_repo_token(repo, current_org.id)
    head_sha = await GitHubAppClient().get_branch_head_sha(repo.full_name, repo.default_branch or "main", token)
    updated = await repo_repo.update(
        repo.id,
        {"indexing_status": "INDEXED", "last_indexed_commit": head_sha},
    )
    return (updated or repo).model_dump()


@router.delete("/{repo_id}")
async def remove_repository(
    repo_id: str,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN)),
    current_org: Organization = Depends(get_current_organization),
):
    """Detach repository metadata from the AegisCode workspace (does not modify GitHub)."""
    repo_repo = RepositoryRepository()
    repo = await repo_repo.get_by_id_or_slug(current_org.id, repo_id)
    if not repo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found.")
    await repo_repo.delete(repo.id)
    return {"status": "deleted", "repository_id": repo.id}
