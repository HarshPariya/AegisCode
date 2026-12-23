"""Workspace Organization management routes with strict membership verification."""
import re
import uuid
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from database.models.user import Membership, Organization, User
from database.repositories.audit_repository import AuditRepository
from database.repositories.telemetry_repository import AgentConfigRepository, WorkspacePolicyRepository
from database.repositories.user_repository import (
    MembershipRepository,
    OrganizationRepository,
    UserRepository,
)
from packages.shared.constants import OrganizationRole
from packages.shared.errors import AuthorizationError
from services.api.dependencies import get_current_organization, get_current_user

router = APIRouter(prefix="/api/organizations", tags=["Organizations"])


class CreateOrganizationRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)


@router.get("")
async def list_my_organizations(
    current_user: User = Depends(get_current_user),
):
    """List all workspace organizations the authenticated user owns or belongs to."""
    org_repo = OrganizationRepository()
    mem_repo = MembershipRepository()

    owned_orgs = await org_repo.list({"owner_id": current_user.id}, limit=100)
    memberships = await mem_repo.list({"user_id": current_user.id}, limit=100)

    by_id: dict[str, dict] = {}
    for org in owned_orgs:
        existing_mem = await mem_repo.get_membership(org.id, current_user.id)
        if not existing_mem:
            await mem_repo.create(
                Membership(organization_id=org.id, user_id=current_user.id, role=OrganizationRole.OWNER)
            )
        role_str = (
            getattr(existing_mem.role, "value", str(existing_mem.role))
            if existing_mem
            else OrganizationRole.OWNER.value
        )
        by_id[org.id] = {**org.model_dump(), "role": role_str.upper()}

    for mem in memberships:
        if mem.organization_id in by_id:
            continue
        member_org = await org_repo.get_by_id(mem.organization_id)
        if member_org:
            role_str = getattr(mem.role, "value", str(mem.role))
            by_id[member_org.id] = {**member_org.model_dump(), "role": role_str.upper()}

    return list(by_id.values())


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_organization(
    req: CreateOrganizationRequest,
    current_user: User = Depends(get_current_user),
):
    """Create a new workspace organization and initialize default governance & agent configs."""
    org_repo = OrganizationRepository()
    mem_repo = MembershipRepository()

    base_slug = re.sub(r"[^a-z0-9-]+", "-", req.name.lower()).strip("-") or "workspace"
    slug = f"{base_slug}-{uuid.uuid4().hex[:6]}"
    org = await org_repo.create(
        Organization(
            name=req.name.strip(),
            slug=slug,
            owner_id=current_user.id,
        )
    )
    await mem_repo.create(
        Membership(organization_id=org.id, user_id=current_user.id, role=OrganizationRole.OWNER)
    )
    await WorkspacePolicyRepository().get_or_create_default(org.id)
    await AgentConfigRepository().list_or_seed_for_org(org.id)
    await AuditRepository().log_action(
        organization_id=org.id,
        user_id=current_user.id,
        task_id="system",
        actor_type="user",
        actor_id=current_user.id,
        action="ORGANIZATION_CREATED",
        resource=f"organization:{org.id}",
        result="SUCCESS",
        details={"name": org.name, "slug": org.slug},
    )
    return {**org.model_dump(), "role": OrganizationRole.OWNER.value}


@router.get("/me")
async def get_my_organization(
    current_org: Organization = Depends(get_current_organization),
):
    """Return the authenticated user's active workspace organization."""
    return current_org.model_dump()


@router.get("/me/members")
async def list_organization_members(
    current_org: Organization = Depends(get_current_organization),
):
    """List members and roles belonging to the active organization."""
    mem_repo = MembershipRepository()
    user_repo = UserRepository()
    memberships = await mem_repo.list({"organization_id": current_org.id}, limit=200)
    results = []
    for mem in memberships:
        user = await user_repo.get_by_id(mem.user_id)
        if not user:
            continue
        results.append({
            "user_id": user.id,
            "email": user.email,
            "username": user.username,
            "full_name": user.full_name,
            "role": getattr(mem.role, "value", str(mem.role)),
            "joined_at": mem.created_at.isoformat() if mem.created_at else None,
        })
    return results


@router.get("/{org_id}")
async def get_organization(
    org_id: str,
    current_user: User = Depends(get_current_user),
):
    """Fetch organization by ID only if the user is owner or active member."""
    org_repo = OrganizationRepository()
    org = await org_repo.get_by_id(org_id)
    if not org:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")

    if org.owner_id != current_user.id:
        mem = await MembershipRepository().get_membership(org.id, current_user.id)
        if not mem:
            raise AuthorizationError("You do not have access to this organization.")

    return org.model_dump()
