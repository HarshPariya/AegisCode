"""Human-in-the-loop approval routes enforcing persisted workflow resumption or cancellation."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from database.models.approval import Approval
from database.models.base import utc_now
from database.models.user import Organization, User
from database.repositories.audit_repository import AuditRepository
from database.repositories.base import BaseRepository
from database.repositories.task_repository import TaskRepository
from orchestration.state.lifecycle import TaskStateManager
from packages.shared.constants import OrganizationRole, TaskStatus
from packages.shared.errors import AuthorizationError, WorkflowTransitionError
from packages.shared.logging import get_logger
from services.api.dependencies import get_current_organization, get_current_user, require_org_role

logger = get_logger("aegiscode.routes.approvals")
router = APIRouter(prefix="/api/approvals", tags=["Approvals"])


class ApprovalDecisionRequest(BaseModel):
    reason: Optional[str] = None


@router.get("")
async def list_approvals(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    task_id: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    current_org: Organization = Depends(get_current_organization),
):
    """List approval requests belonging strictly to the authenticated organization."""
    query: dict = {"organization_id": current_org.id}
    if status_filter:
        query["status"] = status_filter
    if task_id:
        query["task_id"] = task_id

    approvals = await BaseRepository(Approval, "approvals").list(
        query=query,
        skip=skip,
        limit=limit,
        sort_field="created_at",
        sort_direction=-1,
    )
    return [a.model_dump() for a in approvals]


@router.get("/{approval_id}")
async def get_approval(
    approval_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    approval = await BaseRepository(Approval, "approvals").get_by_id(approval_id)
    if not approval:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval request not found.")
    if approval.organization_id != current_org.id:
        raise AuthorizationError("Approval request does not belong to your workspace.")
    return approval.model_dump()


@router.post("/{approval_id}/approve")
async def approve_action(
    approval_id: str,
    req: Optional[ApprovalDecisionRequest] = None,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Approve a pending plan or PR/execution gate and transition the task for DurableWorker resume."""
    approval_repo = BaseRepository(Approval, "approvals")
    approval = await approval_repo.get_by_id(approval_id)
    if not approval:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval request not found.")
    if approval.organization_id != current_org.id:
        raise AuthorizationError("Approval request does not belong to your workspace.")
    if approval.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Approval request has already been {approval.status}.",
        )

    note = (req.reason if req and req.reason else "Approved via Governance Center").strip()
    now = utc_now()
    updated_approval = await approval_repo.update(
        approval.id,
        {
            "status": "approved",
            "decision": "approve",
            "approved_by": current_user.id,
            "decided_by_user_id": current_user.id,
            "decision_note": note,
            "decision_reason": note,
            "decided_at": now,
        },
    )

    task_repo = TaskRepository()
    audit_repo = AuditRepository()
    task = await task_repo.get_by_id(approval.task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Associated task not found.")

    state_mgr = TaskStateManager(task_repo, audit_repo)
    cur_status = task.status if isinstance(task.status, TaskStatus) else TaskStatus(str(task.status))
    if cur_status in {TaskStatus.WAITING_FOR_PLAN_APPROVAL, TaskStatus.WAITING_FOR_APPROVAL}:
        try:
            task = await state_mgr.resume_task(task, approved_stage=True)
        except WorkflowTransitionError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message)
        await task_repo.update(
            task.id,
            {"locked_by": None, "heartbeat_at": None, "pending_recovery": False},
            organization_id=current_org.id,
        )

    await audit_repo.log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id=task.id,
        actor_type="user",
        actor_id=current_user.id,
        action="APPROVAL_GRANTED",
        resource=f"approval:{approval.id}",
        result="APPROVED",
        details={"approval_type": approval.approval_type, "note": note, "new_task_status": str(task.status)},
    )

    return {
        "approval": (updated_approval or approval).model_dump(),
        "task_id": task.id,
        "task_status": getattr(task.status, "value", str(task.status)),
    }


@router.post("/{approval_id}/reject")
async def reject_action(
    approval_id: str,
    req: Optional[ApprovalDecisionRequest] = None,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Reject a pending approval request and halt/cancel the associated task."""
    approval_repo = BaseRepository(Approval, "approvals")
    approval = await approval_repo.get_by_id(approval_id)
    if not approval:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval request not found.")
    if approval.organization_id != current_org.id:
        raise AuthorizationError("Approval request does not belong to your workspace.")
    if approval.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Approval request has already been {approval.status}.",
        )

    note = (req.reason if req and req.reason else "Rejected by human reviewer").strip()
    now = utc_now()
    updated_approval = await approval_repo.update(
        approval.id,
        {
            "status": "rejected",
            "decision": "reject",
            "approved_by": current_user.id,
            "decided_by_user_id": current_user.id,
            "decision_note": note,
            "decision_reason": note,
            "decided_at": now,
        },
    )

    task_repo = TaskRepository()
    audit_repo = AuditRepository()
    task = await task_repo.get_by_id(approval.task_id, organization_id=current_org.id)
    if task:
        task = await TaskStateManager(task_repo, audit_repo).cancel_task(
            task,
            reason=f"Rejected at approval gate ({approval.approval_type}): {note}",
        )
        await task_repo.update(task.id, {"locked_by": None, "heartbeat_at": None}, organization_id=current_org.id)
        if getattr(task, "audit_id", None):
            try:
                from database.repositories.repo_audit_repository import (
                    RepairPlanRepository,
                    RepositoryAuditRepository,
                )

                audit_id = task.audit_id
                assert audit_id is not None
                await RepositoryAuditRepository().update(
                    audit_id,
                    {"status": TaskStatus.CANCELLED.value, "error_message": f"Rejected at {approval.approval_type}: {note}"},
                    organization_id=current_org.id,
                )
                rplan = await RepairPlanRepository().get_latest_for_audit(audit_id, current_org.id)
                if rplan:
                    await RepairPlanRepository().update(
                        rplan.id,
                        {"status": "rejected"},
                        organization_id=current_org.id,
                    )
            except Exception:
                pass

    await audit_repo.log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id=approval.task_id,
        actor_type="user",
        actor_id=current_user.id,
        action="APPROVAL_REJECTED",
        resource=f"approval:{approval.id}",
        result="REJECTED",
        details={"approval_type": approval.approval_type, "note": note},
    )

    return {
        "approval": (updated_approval or approval).model_dump(),
        "task_id": approval.task_id,
        "task_status": getattr(task.status, "value", str(task.status)) if task else TaskStatus.CANCELLED.value,
    }
