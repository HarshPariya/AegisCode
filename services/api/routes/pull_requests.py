"""Pull Requests listing routes strictly scoped to organization."""
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status

from database.models.pull_request import PullRequest
from database.models.user import Organization
from database.repositories.base import BaseRepository
from packages.shared.errors import AuthorizationError
from services.api.dependencies import get_current_organization

router = APIRouter(prefix="/api/pull-requests", tags=["Pull Requests"])


@router.get("")
async def list_pull_requests(
    state: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    current_org: Organization = Depends(get_current_organization),
):
    """List verified Pull Requests created by AegisCode inside the workspace."""
    query: dict = {"organization_id": current_org.id}
    if state:
        query["state"] = state.lower()

    prs = await BaseRepository(PullRequest, "pull_requests").list(
        query=query,
        skip=skip,
        limit=limit,
        sort_field="created_at",
        sort_direction=-1,
    )
    return [p.model_dump() for p in prs]


@router.get("/{pr_id}")
async def get_pull_request(
    pr_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    pr = await BaseRepository(PullRequest, "pull_requests").get_by_id(pr_id)
    if not pr:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pull Request not found.")
    if pr.organization_id != current_org.id:
        raise AuthorizationError("Pull Request does not belong to your workspace.")
    return pr.model_dump()
