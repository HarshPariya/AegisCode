"""Governance policies, real agent telemetry & configs, usage, and tenant metrics routes."""
from collections import defaultdict
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Query, status

from database.models.approval import Approval
from database.models.pull_request import PullRequest
from database.models.user import Organization, User
from database.repositories.audit_repository import AuditRepository
from database.repositories.base import BaseRepository
from database.repositories.repository_repository import RepositoryRepository
from database.repositories.task_repository import TaskRepository
from database.repositories.telemetry_repository import (
    MANDATORY_AGENT_ROLES,
    AgentConfigRepository,
    AgentRunRepository,
    UsageRecordRepository,
    WorkspacePolicyRepository,
)
from integrations.llm.gateway import (
    PERMITTED_MODELS_BY_PROVIDER,
    SUPPORTED_AGENT_PROVIDERS,
    ModelGateway,
    resolve_provider_api_key,
)
from packages.config.settings import get_settings
from packages.contracts.models import AgentConfigUpdateModel, WorkspacePolicyModel
from packages.shared.constants import AgentRole, OrganizationRole, TaskStatus
from services.api.dependencies import get_current_organization, get_current_user, require_org_role

router = APIRouter(prefix="/api", tags=["Governance & Telemetry"])


@router.get("/settings/policies")
async def get_workspace_policies(
    current_org: Organization = Depends(get_current_organization),
):
    """Return persisted workspace execution and approval policies."""
    policy = await WorkspacePolicyRepository().get_or_create_default(current_org.id)
    return policy.model_dump()


@router.put("/settings/policies")
async def update_workspace_policies(
    req: WorkspacePolicyModel,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Update workspace governance policies (OWNER/ADMIN only)."""
    updated = await WorkspacePolicyRepository().update_policy(
        current_org.id,
        req.model_dump(),
    )
    await AuditRepository().log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id="system",
        actor_type="user",
        actor_id=current_user.id,
        action="WORKSPACE_POLICY_UPDATED",
        resource=f"organization:{current_org.id}",
        result="SUCCESS",
        details=req.model_dump(),
    )
    return updated.model_dump()


_AGENT_DESCRIPTIONS = {
    AgentRole.SUPERVISOR.value: "Classifies complexity/risk, assigns minimal agent roster, enforces budgets & completion gates.",
    AgentRole.RESEARCHER.value: "Read-only repository inspector that maps frameworks, dependencies, test commands, and code paths.",
    AgentRole.PLANNER.value: "Produces minimal, file-scoped implementation plans, compatibility risk checks, and test criteria.",
    AgentRole.CODER.value: "Primary execution owner operating inside isolated sandboxes via OpenHands SDK runtime.",
    AgentRole.TESTER.value: "Discovers and runs test suites, linters, and typecheckers inside sandbox, capturing real exit codes.",
    AgentRole.REPAIR.value: "Analyzes real stderr/test failures with bounded retry budget and repairs failing code.",
    AgentRole.SECURITY.value: "Scans code, diffs, and dependencies for secrets, injection vectors, SSRF, and path traversal.",
    AgentRole.REVIEWER.value: "Independently audits final unified diff against acceptance criteria and verifies clean scope.",
}


@router.get("/agents")
async def list_agents_and_telemetry(
    current_org: Organization = Depends(get_current_organization),
):
    """Return all configured AI engineering agents with real MongoDB execution telemetry."""
    settings = get_settings()
    configs = await AgentConfigRepository().list_or_seed_for_org(current_org.id)
    runs = await AgentRunRepository().list_by_org(current_org.id, limit=500)

    stats_by_role: dict[str, dict] = defaultdict(
        lambda: {
            "total_runs": 0,
            "completed_runs": 0,
            "failed_runs": 0,
            "running_now": 0,
            "total_tokens": 0,
            "total_cost_usd": 0.0,
            "total_duration": 0.0,
            "last_run_at": None,
        }
    )

    for run in runs:
        role_key = getattr(run.agent, "value", str(run.agent))
        st = stats_by_role[role_key]
        st["total_runs"] += 1
        if run.status == "completed":
            st["completed_runs"] += 1
        elif run.status == "failed":
            st["failed_runs"] += 1
        elif run.status == "running":
            st["running_now"] += 1
        st["total_tokens"] += (run.input_tokens or 0) + (run.output_tokens or 0)
        st["total_cost_usd"] += float(run.cost_usd or 0.0)
        st["total_duration"] += float(run.duration_seconds or 0.0)
        if run.created_at and (st["last_run_at"] is None or run.created_at > st["last_run_at"]):
            st["last_run_at"] = run.created_at

    items = []
    for cfg in configs:
        st = stats_by_role[cfg.role]
        avg_dur = round(st["total_duration"] / st["total_runs"], 2) if st["total_runs"] > 0 else 0.0
        items.append({
            "role": cfg.role,
            "description": _AGENT_DESCRIPTIONS.get(cfg.role, ""),
            "enabled": True if cfg.role in MANDATORY_AGENT_ROLES else cfg.enabled,
            "mandatory": cfg.role in MANDATORY_AGENT_ROLES,
            "model_provider": cfg.model_provider or settings.MODEL_PROVIDER,
            "model_name": cfg.model_name or settings.MODEL_NAME,
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
            "timeout_seconds": cfg.timeout_seconds,
            "allowed_tools": cfg.allowed_tools,
            "telemetry": {
                "total_runs": st["total_runs"],
                "completed_runs": st["completed_runs"],
                "failed_runs": st["failed_runs"],
                "running_now": st["running_now"],
                "total_tokens": st["total_tokens"],
                "total_cost_usd": round(st["total_cost_usd"], 6),
                "avg_duration_seconds": avg_dur,
                "last_run_at": st["last_run_at"].isoformat() if st["last_run_at"] else None,
            },
        })

    gw_health = ModelGateway().check_provider_health()
    return {
        "coder_runtime": settings.CODER_RUNTIME,
        "sandbox_provider": settings.SANDBOX_PROVIDER,
        "model_health": gw_health,
        "supported_providers": sorted(SUPPORTED_AGENT_PROVIDERS),
        "permitted_models": PERMITTED_MODELS_BY_PROVIDER,
        "mandatory_roles": sorted(MANDATORY_AGENT_ROLES),
        "agents": items,
        "recent_runs": [
            {
                "id": r.id,
                "task_id": r.task_id,
                "agent": getattr(r.agent, "value", str(r.agent)),
                "status": r.status,
                "provider": r.provider,
                "model_name": r.model_name,
                "runtime": r.runtime,
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "cost_usd": r.cost_usd,
                "duration_seconds": r.duration_seconds,
                "summary": r.summary,
                "error": r.error,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in runs[:25]
        ],
    }


@router.put("/agents/{role}")
async def update_agent_config(
    role: str,
    req: AgentConfigUpdateModel,
    membership=Depends(require_org_role(OrganizationRole.OWNER, OrganizationRole.ADMIN)),
    current_user: User = Depends(get_current_user),
    current_org: Organization = Depends(get_current_organization),
):
    """Update per-agent configuration overrides (OWNER/ADMIN only)."""
    try:
        AgentRole(role)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown agent role '{role}'.")

    if role in MANDATORY_AGENT_ROLES and req.enabled is False:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Mandatory policy gate agent '{role}' cannot be disabled.",
        )

    updates = req.model_dump(exclude_none=True)
    settings = get_settings()
    if "model_provider" in updates:
        prov = str(updates["model_provider"]).strip().lower()
        if prov not in SUPPORTED_AGENT_PROVIDERS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported model provider '{prov}'. Supported: {sorted(SUPPORTED_AGENT_PROVIDERS)}.",
            )
        if prov != "mock" and not settings.is_test and not resolve_provider_api_key(prov, settings):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Model provider '{prov}' has no API key configured on the server.",
            )
        updates["model_provider"] = prov

    if "model_name" in updates:
        clean_model = str(updates["model_name"]).strip()
        if not clean_model:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="model_name must not be empty.")
        updates["model_name"] = clean_model

    updated = await AgentConfigRepository().update_agent_config(
        current_org.id,
        role,
        updates,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent configuration not found.")

    await AuditRepository().log_action(
        organization_id=current_org.id,
        user_id=current_user.id,
        task_id="system",
        actor_type="user",
        actor_id=current_user.id,
        action="AGENT_CONFIG_UPDATED",
        resource=f"agent:{role}",
        result="SUCCESS",
        details=updates,
    )
    return {**updated.model_dump(), "mandatory": role in MANDATORY_AGENT_ROLES}


@router.get("/usage")
async def get_usage_summary(
    limit: int = Query(default=200, ge=1, le=500),
    current_org: Organization = Depends(get_current_organization),
):
    """Return real token and cost consumption aggregated from persisted usage_records."""
    records = await UsageRecordRepository().list_by_org(current_org.id, limit=limit)
    policy = await WorkspacePolicyRepository().get_or_create_default(current_org.id)

    total_input = sum(r.input_tokens for r in records)
    total_output = sum(r.output_tokens for r in records)
    total_tokens = sum(r.total_tokens for r in records)
    total_cost = round(sum(float(r.cost_usd or 0.0) for r in records), 6)

    by_agent: dict[str, dict] = defaultdict(lambda: {"tokens": 0, "cost_usd": 0.0, "calls": 0})
    by_provider: dict[str, dict] = defaultdict(lambda: {"tokens": 0, "cost_usd": 0.0, "calls": 0})
    for r in records:
        by_agent[r.agent]["tokens"] += r.total_tokens
        by_agent[r.agent]["cost_usd"] = round(by_agent[r.agent]["cost_usd"] + float(r.cost_usd or 0.0), 6)
        by_agent[r.agent]["calls"] += 1

        if r.model_name and r.model_name.startswith(f"{r.provider}/"):
            prov_key = r.model_name
        else:
            prov_key = f"{r.provider}/{r.model_name}" if r.model_name else r.provider
        by_provider[prov_key]["tokens"] += r.total_tokens
        by_provider[prov_key]["cost_usd"] = round(by_provider[prov_key]["cost_usd"] + float(r.cost_usd or 0.0), 6)
        by_provider[prov_key]["calls"] += 1

    return {
        "total_input_tokens": total_input,
        "total_output_tokens": total_output,
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
        "max_tokens_per_task": policy.max_tokens_per_task,
        "by_agent": dict(by_agent),
        "by_model": dict(by_provider),
        "records": [r.model_dump() for r in records[:100]],
    }


@router.get("/metrics")
async def get_workspace_metrics(
    current_org: Organization = Depends(get_current_organization),
):
    """Return strictly tenant-scoped real platform operational metrics."""
    task_repo = TaskRepository()
    repo_repo = RepositoryRepository()
    pr_repo = BaseRepository(PullRequest, "pull_requests")
    approval_repo = BaseRepository(Approval, "approvals")

    tasks = await task_repo.list(organization_id=current_org.id, limit=1000)
    repos = await repo_repo.list_by_org(current_org.id, limit=500)
    prs = await pr_repo.list({"organization_id": current_org.id}, limit=500)
    pending_approvals = await approval_repo.count({"organization_id": current_org.id, "status": "pending"})

    total_tasks = len(tasks)
    terminal = {
        TaskStatus.COMPLETED.value,
        TaskStatus.FAILED.value,
        TaskStatus.CANCELLED.value,
        TaskStatus.BLOCKED.value,
    }
    completed_tasks = sum(1 for t in tasks if getattr(t.status, "value", t.status) == TaskStatus.COMPLETED.value)
    failed_tasks = sum(1 for t in tasks if getattr(t.status, "value", t.status) == TaskStatus.FAILED.value)
    blocked_tasks = sum(1 for t in tasks if getattr(t.status, "value", t.status) == TaskStatus.BLOCKED.value)
    active_tasks = sum(1 for t in tasks if getattr(t.status, "value", t.status) not in terminal)

    finished_count = completed_tasks + failed_tasks
    success_rate = round((completed_tasks / finished_count) * 100, 1) if finished_count > 0 else 0.0

    tokens_consumed = sum(int(t.tokens_consumed or 0) for t in tasks)
    estimated_cost = round(sum(float(t.estimated_cost_usd or 0.0) for t in tasks), 6)

    open_prs = sum(1 for p in prs if (p.state or p.status) == "open")
    merged_prs = sum(1 for p in prs if (p.state or p.status) == "merged")

    return {
        "organization_id": current_org.id,
        "total_tasks": total_tasks,
        "active_tasks": active_tasks,
        "completed_tasks": completed_tasks,
        "failed_tasks": failed_tasks,
        "blocked_tasks": blocked_tasks,
        "pending_approvals": pending_approvals,
        "connected_repos": len(repos),
        "total_prs": len(prs),
        "open_prs": open_prs,
        "merged_prs": merged_prs,
        "tokens_consumed": tokens_consumed,
        "estimated_cost_usd": estimated_cost,
        "success_rate": success_rate,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
