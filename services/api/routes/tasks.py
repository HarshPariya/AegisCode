"""Engineering Task lifecycle, telemetry sub-resources, and execution history routes."""
from __future__ import annotations

import re
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from database.models.audit import RepositoryAudit
from database.models.pull_request import PullRequest
from database.models.repository import Repository
from database.models.task import Task
from database.models.user import Organization, User
from database.repositories.audit_repository import AuditRepository
from database.repositories.base import BaseRepository
from database.repositories.repo_audit_repository import RepositoryAuditRepository
from database.repositories.repository_repository import (
    GitHubInstallationRepository,
    RepositoryRepository,
)
from database.repositories.task_repository import TaskRepository
from database.repositories.telemetry_repository import (
    AgentRunRepository,
    TaskStepRepository,
    ToolCallRepository,
)
from integrations.github.client import GitHubAppClient
from orchestration.state.lifecycle import TaskStateManager
from packages.contracts.models import TaskCreateRequest, TaskResponse
from packages.shared.constants import AuditMode, OrganizationRole, TaskStatus, TaskType
from packages.shared.errors import WorkflowTransitionError
from packages.shared.logging import get_logger
from services.api.dependencies import get_current_organization, get_current_user, require_org_role
from services.api.rate_limit import rate_limit_sensitive

logger = get_logger("aegiscode.routes.tasks")
router = APIRouter(prefix="/api/tasks", tags=["Tasks"])
history_router = APIRouter(prefix="/api/history", tags=["History"])


class CancelTaskRequest(BaseModel):
    reason: Optional[str] = "Cancelled by user"


def map_task_to_response(task: Task) -> dict:
    """Serialize Task into TaskResponse contract cleanly."""
    status_val = task.status if isinstance(task.status, TaskStatus) else TaskStatus(str(task.status))
    resp = TaskResponse(
        id=task.id,
        organization_id=task.organization_id,
        repository_id=task.repository_id,
        repository_full_name=task.repository_full_name,
        title=task.title,
        description=task.description,
        status=status_val,
        branch=task.branch or task.target_branch,
        target_branch=task.target_branch,
        working_branch=task.working_branch,
        base_commit=task.base_commit,
        commit_sha=task.commit_sha,
        acceptance_criteria=task.acceptance_criteria,
        constraints=task.constraints,
        execution_policy=task.execution_policy,
        task_type=getattr(task, "task_type", None) or TaskType.ENGINEERING_TASK.value,
        audit_mode=getattr(task, "audit_mode", None),
        audit_id=getattr(task, "audit_id", None),
        audit_scope=getattr(task, "audit_scope", None),
        task_classification=task.task_classification,
        selected_agents=task.selected_agents,
        plan=task.plan,
        research=task.research,
        diff=task.diff,
        test_results=task.test_results,
        security_results=task.security_results,
        review_results=task.review_results,
        pull_request_url=task.pull_request_url,
        pull_request_number=task.pull_request_number,
        pr_status=task.pr_status,
        merged_at=task.merged_at,
        error_message=task.error_message,
        failure_reason=task.failure_reason,
        retry_count=task.retry_count,
        recovery_count=task.recovery_count,
        effective_agent_configs=task.effective_agent_configs,
        tokens_consumed=task.tokens_consumed,
        estimated_cost_usd=task.estimated_cost_usd,
        user_id=task.user_id,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )
    return resp.model_dump()


async def _refresh_live_pr_status(task: Task, organization_id: str) -> Task:
    """Best-effort live sync of Pull Request status strictly within the owning organization."""
    if not task.pull_request_number:
        return task
    try:
        repo = await RepositoryRepository().get_by_id_or_slug(organization_id, task.repository_id)
        if not repo or not repo.full_name:
            return task
        inst_repo = GitHubInstallationRepository()
        inst_id = repo.github_installation_id if repo.github_installation_id is not None else repo.installation_id
        inst = await inst_repo.get_by_installation_id(inst_id, organization_id) if inst_id is not None else None
        if not inst:
            insts = await inst_repo.list_by_org(organization_id)
            inst = insts[0] if insts else None
        if not inst:
            return task
        gh_client = GitHubAppClient()
        token = inst.access_token if inst.auth_type == "pat" else await gh_client.get_installation_token(inst.installation_id)
        if not token:
            return task
        pr_data = await gh_client.get_pull_request(repo.full_name, task.pull_request_number, token)
        is_merged = bool(pr_data.get("merged", False))
        pr_state = "merged" if is_merged else pr_data.get("state", task.pr_status or "open")
        merged_at = pr_data.get("merged_at")
        if pr_state != task.pr_status or (merged_at and not task.merged_at):
            updates: dict = {"pr_status": pr_state}
            if merged_at:
                updates["merged_at"] = merged_at
            updated = await TaskRepository().update(task.id, updates, organization_id=organization_id)
            pr_repo = BaseRepository(PullRequest, "pull_requests")
            pr_docs = await pr_repo.list({"task_id": task.id, "organization_id": organization_id}, limit=5)
            for pr_doc in pr_docs:
                pr_updates: dict = {"state": pr_state, "status": pr_state}
                if merged_at:
                    pr_updates["merged_at"] = merged_at
                await pr_repo.update(pr_doc.id, pr_updates, organization_id=organization_id)
            return updated or task
    except Exception:
        pass
    return task


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_task(
    req: TaskCreateRequest,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
    _: None = Depends(rate_limit_sensitive),
):
    """Create and queue a new autonomous software engineering task scoped to the workspace."""
    if not req.title.strip() or not req.description.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Task title and engineering description are required.",
        )

    repo: Optional[Repository] = await RepositoryRepository().get_by_id_or_slug(
        current_org.id,
        req.repository_id,
    )
    if not repo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Authorized repository not found in your workspace.",
        )

    base_branch = (req.branch or repo.default_branch or "main").strip()
    task_repo = TaskRepository()
    idem_key = (req.idempotency_key or "").strip() or None
    if idem_key:
        existing_tasks = await task_repo.list(
            query={"organization_id": current_org.id, "idempotency_key": idem_key},
            limit=1,
        )
        if existing_tasks:
            return map_task_to_response(existing_tasks[0])

    is_audit = req.task_type == TaskType.FULL_REPOSITORY_HEALTH_AUDIT.value
    audit_mode = (req.audit_mode or AuditMode.AUDIT_ONLY.value) if is_audit else None
    audit_scope = (req.audit_scope or "full_repository").strip() if is_audit else None

    task_id = str(uuid.uuid4())
    audit_id = str(uuid.uuid4()) if is_audit else None
    new_task = Task(
        id=task_id,
        organization_id=current_org.id,
        user_id=current_user.id,
        repository_id=repo.id,
        repository_full_name=repo.full_name,
        title=req.title.strip(),
        description=req.description.strip(),
        status=TaskStatus.CREATED,
        branch=base_branch,
        target_branch=base_branch,
        working_branch=f"aegiscode/{'audit' if is_audit else 'task'}-{task_id[:8]}",
        acceptance_criteria=[c.strip() for c in req.acceptance_criteria if c.strip()],
        constraints=[c.strip() for c in req.constraints if c.strip()],
        execution_policy=req.execution_policy or "standard",
        task_type=req.task_type,
        audit_mode=audit_mode,
        audit_id=audit_id,
        audit_scope=audit_scope,
        idempotency_key=idem_key,
        trace_id=str(uuid.uuid4()),
    )

    audit_repo = AuditRepository()
    state_mgr = TaskStateManager(task_repo, audit_repo)

    created = await task_repo.create(new_task)
    queued = await state_mgr.transition_to(
        created,
        TaskStatus.QUEUED,
        actor="user",
        reason="Queued by user for DurableWorker execution.",
        metadata={"repository": repo.full_name, "base_branch": base_branch, "task_type": req.task_type, "audit_mode": audit_mode},
    )

    if is_audit and audit_id:
        await RepositoryAuditRepository().create(
            RepositoryAudit(
                id=audit_id,
                organization_id=current_org.id,
                workspace_id=f"ws-{task_id}",
                user_id=current_user.id,
                task_id=queued.id,
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                branch=base_branch,
                audit_mode=audit_mode or AuditMode.AUDIT_ONLY.value,  # type: ignore[arg-type]
                scope=audit_scope or "full_repository",
                status=TaskStatus.QUEUED.value,
            )
        )

    await audit_repo.log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id=queued.id,
        actor_type="user",
        actor_id=current_user.id,
        action="AUDIT_CREATED" if is_audit else "TASK_CREATED",
        resource=f"task:{queued.id}",
        result="SUCCESS",
        details={"repository": repo.full_name, "branch": base_branch, "task_type": req.task_type, "audit_mode": audit_mode},
    )
    return map_task_to_response(queued)


@router.get("")
async def list_tasks(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    search: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_org: Organization = Depends(get_current_organization),
):
    """List engineering tasks scoped strictly to the active organization."""
    query: dict = {"organization_id": current_org.id}
    if status_filter:
        query["status"] = status_filter.upper()
    if search:
        safe_q = re.escape(search.strip()[:120])
        if safe_q:
            query["$or"] = [
                {"title": {"$regex": safe_q, "$options": "i"}},
                {"repository_full_name": {"$regex": safe_q, "$options": "i"}},
            ]
    tasks = await TaskRepository().list(query=query, skip=skip, limit=limit, sort_field="created_at", sort_direction=-1)
    return [map_task_to_response(t) for t in tasks]


@router.get("/{task_id}")
async def get_task(
    task_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    task = await TaskRepository().get_by_id(task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    task = await _refresh_live_pr_status(task, current_org.id)
    return map_task_to_response(task)


@router.post("/{task_id}/execute")
async def enqueue_task_execution(
    task_id: str,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Queue or re-queue a CREATED/FAILED/BLOCKED/CANCELLED task for the DurableWorker."""
    task_repo = TaskRepository()
    task = await task_repo.get_by_id(task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")

    cur = task.status if isinstance(task.status, TaskStatus) else TaskStatus(str(task.status))
    reset_fields = {
        "locked_by": None,
        "heartbeat_at": None,
        "pending_recovery": False,
        "recovery_count": 0,
        "failure_reason": None,
    }
    if cur == TaskStatus.QUEUED:
        await task_repo.update(task.id, reset_fields, organization_id=current_org.id)
        return map_task_to_response(task)

    try:
        updated = await TaskStateManager(task_repo).transition_to(
            task,
            TaskStatus.QUEUED,
            actor="user",
            reason="Queued for worker execution.",
        )
    except WorkflowTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message)

    await task_repo.update(task.id, reset_fields, organization_id=current_org.id)
    updated_refreshed = await task_repo.get_by_id(task.id, organization_id=current_org.id) or updated
    return map_task_to_response(updated_refreshed)


@router.post("/{task_id}/retry")
async def retry_task(
    task_id: str,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Safely re-queue a failed, blocked, or cancelled task."""
    return await enqueue_task_execution(
        task_id=task_id,
        membership=membership,
        current_user=current_user,
        current_org=current_org,
    )


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    req: Optional[CancelTaskRequest] = None,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Cancel an in-flight or waiting task cleanly."""
    task_repo = TaskRepository()
    task = await task_repo.get_by_id(task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")

    reason = (req.reason if req and req.reason else "Cancelled by user").strip()
    updated = await TaskStateManager(task_repo).cancel_task(task, reason=reason)
    await task_repo.update(task.id, {"locked_by": None, "heartbeat_at": None}, organization_id=current_org.id)
    audit_id = getattr(task, "audit_id", None)
    if audit_id:
        try:
            await RepositoryAuditRepository().update(
                audit_id,
                {"status": TaskStatus.CANCELLED.value, "error_message": reason},
                organization_id=current_org.id,
            )
        except Exception:
            pass
    return map_task_to_response(updated)


@router.delete("/{task_id}")
async def delete_task(
    task_id: str,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Delete a finished or cancelled task record (OWNER/ADMIN only)."""
    task_repo = TaskRepository()
    task = await task_repo.get_by_id(task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    await task_repo.delete(task.id)
    await AuditRepository().log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id=task.id,
        actor_type="user",
        actor_id=current_user.id,
        action="TASK_DELETED",
        resource=f"task:{task.id}",
        result="SUCCESS",
    )
    return {"status": "deleted", "task_id": task_id}


@router.get("/{task_id}/events")
async def list_task_events(
    task_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    task = await TaskRepository().get_by_id(task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    events = await TaskRepository().list_events(task_id, organization_id=current_org.id)
    return [e.model_dump() for e in events]


@router.get("/{task_id}/runs")
async def list_task_runs(
    task_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    task = await TaskRepository().get_by_id(task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    runs = await AgentRunRepository().list_by_task(task_id, organization_id=current_org.id)
    return [r.model_dump() for r in runs]


@router.get("/{task_id}/tools")
async def list_task_tool_calls(
    task_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    task = await TaskRepository().get_by_id(task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    calls = await ToolCallRepository().list_by_task(task_id, organization_id=current_org.id)
    return [c.model_dump() for c in calls]


@router.get("/{task_id}/steps")
async def list_task_steps(
    task_id: str,
    current_org: Organization = Depends(get_current_organization),
):
    task = await TaskRepository().get_by_id(task_id, organization_id=current_org.id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    steps = await TaskStepRepository().list_by_task(task_id, organization_id=current_org.id)
    return [s.model_dump() for s in steps]


@history_router.get("")
async def get_workspace_history(
    search: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_org: Organization = Depends(get_current_organization),
):
    """Return strictly tenant-scoped engineering task & security audit history."""
    task_query: dict = {"organization_id": current_org.id}
    if search:
        safe_q = re.escape(search.strip()[:120])
        if safe_q:
            task_query["$or"] = [
                {"title": {"$regex": safe_q, "$options": "i"}},
                {"repository_full_name": {"$regex": safe_q, "$options": "i"}},
            ]
    tasks = await TaskRepository().list(
        query=task_query,
        skip=skip,
        limit=limit,
        sort_field="created_at",
        sort_direction=-1,
    )
    audits = await AuditRepository().list(
        query={"organization_id": current_org.id},
        limit=100,
        sort_field="created_at",
        sort_direction=-1,
    )
    return {
        "tasks": [map_task_to_response(t) for t in tasks],
        "audit_logs": [a.model_dump() for a in audits],
    }
