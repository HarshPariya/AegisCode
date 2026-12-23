"""Authenticated API routes for Full Repository Health Audit & Root-Cause Repair."""
from __future__ import annotations

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import PlainTextResponse

from database.models.approval import Approval
from database.models.audit import RepositoryAudit
from database.models.repository import Repository
from database.models.task import Task
from database.models.user import Organization, User
from database.repositories.audit_repository import AuditRepository
from database.repositories.base import BaseRepository
from database.repositories.repo_audit_repository import (
    AuditFindingRepository,
    AuditSummaryRepository,
    RepairExecutionRepository,
    RepairPlanRepository,
    RepositoryAuditFileRepository,
    RepositoryAuditRepository,
    RootCauseRepository,
    VerificationResultRepository,
)
from database.repositories.repository_repository import RepositoryRepository
from database.repositories.task_repository import TaskRepository
from orchestration.state.lifecycle import TaskStateManager
from packages.contracts.models import AuditCreateRequest
from packages.shared.constants import OrganizationRole, TaskStatus, TaskType
from packages.shared.logging import get_logger, redact_dict, redact_secrets
from services.api.dependencies import get_current_organization, get_current_user, require_org_role
from services.api.rate_limit import rate_limit_sensitive
from services.api.routes.tasks import map_task_to_response

logger = get_logger("aegiscode.routes.audits")
router = APIRouter(prefix="/api/audits", tags=["Repository Audits"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_repository_audit(
    req: AuditCreateRequest,
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
    _: None = Depends(rate_limit_sensitive),
):
    """Launch a tenant-scoped Full Repository Health Audit (audit_only or audit_and_fix)."""
    repo: Optional[Repository] = await RepositoryRepository().get_by_id_or_slug(
        current_org.id,
        req.repository_id,
    )
    if not repo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Authorized repository not found in your workspace.",
        )

    task_repo = TaskRepository()
    audit_repo = RepositoryAuditRepository()
    idem_key = (req.idempotency_key or idempotency_key_header or "").strip() or None
    if idem_key:
        existing_tasks = await task_repo.list(
            query={"organization_id": current_org.id, "idempotency_key": idem_key},
            limit=1,
        )
        if existing_tasks and existing_tasks[0].audit_id:
            existing_audit = await audit_repo.get_by_id_or_task(existing_tasks[0].audit_id, current_org.id)
            if existing_audit:
                return {
                    "audit": existing_audit.model_dump(),
                    "task": map_task_to_response(existing_tasks[0]),
                }

    base_branch = (req.branch or repo.default_branch or "main").strip()
    audit_scope = (req.audit_scope or "full_repository").strip()
    title = (req.title or f"Full Repository Health Audit ({req.audit_mode.replace('_', ' ')}): {repo.full_name}").strip()
    description = (
        req.description
        or f"Perform a {req.audit_mode.replace('_', ' ')} Full Repository Health Audit on {repo.full_name}@{base_branch} "
        f"(scope: {audit_scope}). Inventory tracked files, run ecosystem checks, trace root causes, and produce a verified report."
    ).strip()

    task_id = str(uuid.uuid4())
    audit_id = str(uuid.uuid4())

    new_task = Task(
        id=task_id,
        organization_id=current_org.id,
        user_id=current_user.id,
        repository_id=repo.id,
        repository_full_name=repo.full_name,
        title=title,
        description=description,
        status=TaskStatus.CREATED,
        branch=base_branch,
        target_branch=base_branch,
        working_branch=f"aegiscode/audit-{task_id[:8]}",
        acceptance_criteria=[c.strip() for c in req.acceptance_criteria if c.strip()],
        constraints=[c.strip() for c in req.constraints if c.strip()],
        execution_policy=req.execution_policy or "standard",
        task_type=TaskType.FULL_REPOSITORY_HEALTH_AUDIT.value,
        audit_mode=req.audit_mode,
        audit_id=audit_id,
        audit_scope=audit_scope,
        idempotency_key=idem_key,
        trace_id=str(uuid.uuid4()),
    )

    sys_audit_repo = AuditRepository()
    state_mgr = TaskStateManager(task_repo, sys_audit_repo)
    created = await task_repo.create(new_task)
    queued = await state_mgr.transition_to(
        created,
        TaskStatus.QUEUED,
        actor="user",
        reason=f"Queued Full Repository Health Audit ({req.audit_mode}) for DurableWorker.",
        metadata={"repository": repo.full_name, "base_branch": base_branch, "audit_mode": req.audit_mode, "audit_id": audit_id},
    )

    audit_doc = await audit_repo.create(
        RepositoryAudit(
            id=audit_id,
            organization_id=current_org.id,
            workspace_id=f"ws-{task_id}",
            user_id=current_user.id,
            task_id=queued.id,
            repository_id=repo.id,
            repository_full_name=repo.full_name,
            branch=base_branch,
            audit_mode=req.audit_mode,
            scope=audit_scope,
            status=TaskStatus.QUEUED.value,
        )
    )

    await sys_audit_repo.log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id=queued.id,
        actor_type="user",
        actor_id=current_user.id,
        action="AUDIT_CREATED",
        resource=f"audit:{audit_doc.id}",
        result="SUCCESS",
        details={"repository": repo.full_name, "branch": base_branch, "audit_mode": req.audit_mode},
    )

    return {
        "audit": audit_doc.model_dump(),
        "task": map_task_to_response(queued),
    }


@router.get("")
async def list_audits(
    repository_id: Optional[str] = Query(default=None),
    audit_mode: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_org: Organization = Depends(get_current_organization),
):
    """List repository health audits strictly scoped to the active organization."""
    audits = await RepositoryAuditRepository().list_by_org(
        current_org.id,
        repository_id=repository_id,
        audit_mode=audit_mode,
        status=status_filter,
        skip=skip,
        limit=limit,
    )
    return [a.model_dump() for a in audits]


@router.get("/{audit_id}")
async def get_audit_detail(
    audit_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    """Return full audit dashboard payload (audit, summary, root causes, repair plan, verifications, approvals)."""
    audit_repo = RepositoryAuditRepository()
    audit = await audit_repo.get_by_id_or_task(audit_id, current_org.id)
    if not audit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository audit not found.")

    summary = await AuditSummaryRepository().get_for_audit(audit.id, current_org.id)
    root_causes = await RootCauseRepository().list_for_audit(audit.id, current_org.id)
    findings, total_findings = await AuditFindingRepository().list_for_audit(
        audit.id, current_org.id, limit=200
    )
    repair_plan = await RepairPlanRepository().get_latest_for_audit(audit.id, current_org.id)
    repair_executions = await RepairExecutionRepository().list_for_audit(audit.id, current_org.id)
    verifications = await VerificationResultRepository().list_for_audit(audit.id, current_org.id)
    task = await TaskRepository().get_by_id(audit.task_id, organization_id=current_org.id)
    approvals = await BaseRepository(Approval, "approvals").list(
        query={"task_id": audit.task_id, "organization_id": current_org.id},
        limit=20,
    )

    return redact_dict({
        "audit": audit.model_dump(),
        "summary": summary.model_dump() if summary else None,
        "root_causes": [rc.model_dump() for rc in root_causes],
        "findings": [f.model_dump() for f in findings],
        "total_findings": total_findings,
        "repair_plan": repair_plan.model_dump() if repair_plan else None,
        "repair_executions": [r.model_dump() for r in repair_executions],
        "verifications": [v.model_dump() for v in verifications],
        "approvals": [a.model_dump() for a in approvals],
        "task": map_task_to_response(task) if task else None,
    })


@router.get("/{audit_id}/files")
async def list_audit_files(
    audit_id: str,
    category: Optional[str] = Query(default=None),
    inspection_status: Optional[str] = Query(default=None),
    ecosystem: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_org: Organization = Depends(get_current_organization),
):
    """Paginated repository file inventory strictly scoped to the owning organization."""
    audit = await RepositoryAuditRepository().get_by_id_or_task(audit_id, current_org.id)
    if not audit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository audit not found.")

    items, total = await RepositoryAuditFileRepository().list_paginated(
        audit.id,
        current_org.id,
        category=category,
        inspection_status=inspection_status,
        ecosystem=ecosystem,
        search=search,
        skip=skip,
        limit=limit,
    )
    return {
        "audit_id": audit.id,
        "total": total,
        "skip": skip,
        "limit": limit,
        "items": [item.model_dump() for item in items],
    }


@router.get("/{audit_id}/findings")
async def list_audit_findings(
    audit_id: str,
    severity: Optional[str] = Query(default=None),
    nature: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    root_cause_id: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_org: Organization = Depends(get_current_organization),
):
    """Paginated audit findings strictly scoped to the owning organization."""
    audit = await RepositoryAuditRepository().get_by_id_or_task(audit_id, current_org.id)
    if not audit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository audit not found.")

    items, total = await AuditFindingRepository().list_for_audit(
        audit.id,
        current_org.id,
        severity=severity,
        nature=nature,
        category=category,
        root_cause_id=root_cause_id,
        skip=skip,
        limit=limit,
    )
    return {
        "audit_id": audit.id,
        "total": total,
        "skip": skip,
        "limit": limit,
        "items": [item.model_dump() for item in items],
    }


@router.get("/{audit_id}/report")
async def get_audit_report(
    audit_id: str,
    format: str = Query(default="json"),
    current_org: Organization = Depends(get_current_organization),
):
    """Export final audit report in JSON or downloadable Markdown format (secrets redacted)."""
    audit = await RepositoryAuditRepository().get_by_id_or_task(audit_id, current_org.id)
    if not audit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository audit not found.")

    summary = await AuditSummaryRepository().get_for_audit(audit.id, current_org.id)
    if not summary:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Audit report has not been finalized yet.",
        )

    safe_md = redact_secrets(summary.markdown_report or "")
    if format.lower() in ("md", "markdown"):
        safe_slug = (audit.repository_full_name or "repo").replace("/", "-")
        return PlainTextResponse(
            content=safe_md,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="aegiscode-audit-{safe_slug}-{audit.id[:8]}.md"'
            },
        )
    return redact_dict({
        "audit_id": audit.id,
        "task_id": audit.task_id,
        "headline": summary.headline,
        "clean_within_scope": summary.clean_within_scope,
        "markdown_report": safe_md,
        "summary": summary.model_dump(),
    })


@router.post("/{audit_id}/cancel")
async def cancel_audit(
    audit_id: str,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_org: Organization = Depends(get_current_organization),
):
    """Cancel an active or waiting repository audit cleanly."""
    audit_repo = RepositoryAuditRepository()
    audit = await audit_repo.get_by_id_or_task(audit_id, current_org.id)
    if not audit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository audit not found.")

    task_repo = TaskRepository()
    task = await task_repo.get_by_id(audit.task_id, organization_id=current_org.id)
    if task:
        updated = await TaskStateManager(task_repo).cancel_task(task, reason="Audit cancelled by user")
        await task_repo.update(task.id, {"locked_by": None, "heartbeat_at": None}, organization_id=current_org.id)
        status_str = getattr(updated.status, "value", str(updated.status))
    else:
        status_str = TaskStatus.CANCELLED.value

    await audit_repo.update(
        audit.id,
        {"status": TaskStatus.CANCELLED.value, "error_message": "Audit cancelled by user"},
        organization_id=current_org.id,
    )
    return {"audit_id": audit.id, "task_id": audit.task_id, "status": status_str}
