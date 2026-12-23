"""FastAPI authentication, token revocation, and RBAC dependencies."""
from typing import Callable, Optional
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from database.models.user import Membership, Organization, User
from database.repositories.telemetry_repository import RevokedTokenRepository
from database.repositories.user_repository import (
    MembershipRepository,
    OrganizationRepository,
    UserRepository,
)
from packages.shared.auth import decode_access_token
from packages.shared.constants import OrganizationRole
from packages.shared.errors import AuthError, AuthorizationError

_bearer = HTTPBearer(auto_error=False)


async def get_current_user_and_claims(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> tuple[User, dict]:
    if not credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    try:
        payload = decode_access_token(credentials.credentials)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=exc.message)

    jti = payload.get("jti")
    if jti:
        revoked_repo = RevokedTokenRepository()
        if await revoked_repo.is_revoked(jti):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session token has been revoked")

    user_repo = UserRepository()
    user = await user_repo.get_by_id(payload["sub"])
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")
    return user, payload


async def get_current_user(
    pair: tuple[User, dict] = Depends(get_current_user_and_claims),
) -> User:
    return pair[0]


async def get_optional_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Optional[User]:
    if not credentials:
        return None
    try:
        user, _ = await get_current_user_and_claims(credentials)
        return user
    except HTTPException:
        return None


async def get_current_organization(
    pair: tuple[User, dict] = Depends(get_current_user_and_claims),
    x_organization_id: Optional[str] = Header(default=None, alias="X-Organization-Id"),
) -> Organization:
    current_user, claims = pair
    org_repo = OrganizationRepository()
    mem_repo = MembershipRepository()

    requested_org_id = x_organization_id.strip() if isinstance(x_organization_id, str) else ""
    if requested_org_id:
        org = await org_repo.get_by_id(requested_org_id)
        if not org:
            raise AuthorizationError("Requested workspace organization does not exist or is inaccessible.")
        if org.owner_id == current_user.id:
            existing_mem = await mem_repo.get_membership(org.id, current_user.id)
            if not existing_mem:
                await mem_repo.create(
                    Membership(organization_id=org.id, user_id=current_user.id, role=OrganizationRole.OWNER)
                )
            return org
        existing_mem = await mem_repo.get_membership(org.id, current_user.id)
        if not existing_mem:
            raise AuthorizationError("You do not belong to the requested workspace organization.")
        return org

    token_org_id = (claims.get("org_id") or "").strip() if isinstance(claims, dict) else ""
    if token_org_id:
        org = await org_repo.get_by_id(token_org_id)
        if org and (org.owner_id == current_user.id or await mem_repo.get_membership(org.id, current_user.id)):
            return org

    orgs = await org_repo.list({"owner_id": current_user.id}, limit=1)
    if orgs:
        org = orgs[0]
        existing_mem = await mem_repo.get_membership(org.id, current_user.id)
        if not existing_mem:
            await mem_repo.create(
                Membership(organization_id=org.id, user_id=current_user.id, role=OrganizationRole.OWNER)
            )
        return org

    memberships = await mem_repo.list({"user_id": current_user.id}, limit=1)
    if memberships:
        found_org = await org_repo.get_by_id(memberships[0].organization_id)
        if found_org:
            return found_org

    new_org = Organization(
        name=f"{current_user.full_name or current_user.username}'s Workspace",
        slug=f"{current_user.username}-workspace",
        owner_id=current_user.id,
    )
    saved_org = await org_repo.create(new_org)
    await mem_repo.create(
        Membership(organization_id=saved_org.id, user_id=current_user.id, role=OrganizationRole.OWNER)
    )
    return saved_org


def require_org_role(*allowed_roles: OrganizationRole) -> Callable:
    """Enforce workspace RBAC role check on protected routes."""
    async def _dependency(
        current_user: User = Depends(get_current_user),
        current_org: Organization = Depends(get_current_organization),
    ) -> Membership:
        mem_repo = MembershipRepository()
        membership = await mem_repo.get_membership(current_org.id, current_user.id)
        if not membership:
            if current_org.owner_id == current_user.id:
                return Membership(
                    organization_id=current_org.id,
                    user_id=current_user.id,
                    role=OrganizationRole.OWNER,
                )
            raise AuthorizationError("User does not belong to this workspace organization.")
        raw_role = membership.role.value if isinstance(membership.role, OrganizationRole) else str(membership.role)
        role_val = OrganizationRole(raw_role.upper())
        if allowed_roles and role_val not in allowed_roles:
            raise AuthorizationError(
                f"Role '{role_val.value}' is not authorized to perform this operation."
            )
        return membership

    return _dependency
