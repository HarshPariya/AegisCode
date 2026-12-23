"""Stateful Conditional Multi-Agent Workflow Engine for AegisCode."""
from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from agents.coder.agent import CodingAgent
from agents.planner.agent import PlannerAgent
from agents.repair.agent import RepairAgent
from agents.researcher.agent import ResearchAgent
from agents.reviewer.agent import ReviewAgent
from agents.security.agent import SecurityAgent
from agents.supervisor.agent import SupervisorAgent
from agents.tester.agent import TestingAgent
from database.connection import get_database
from database.models.approval import Approval
from database.models.governance import WorkspacePolicy
from database.models.pull_request import PullRequest
from database.models.repository import GitHubInstallation, Repository
from database.models.task import AgentRun, Task, TaskEvent, TaskStep, ToolCall, UsageRecord
from database.repositories.audit_repository import AuditRepository
from database.repositories.base import BaseRepository
from database.repositories.repository_repository import (
    GitHubInstallationRepository,
    RepositoryRepository,
)
from database.repositories.task_repository import TaskRepository
from database.repositories.telemetry_repository import (
    AgentConfigRepository,
    AgentRunRepository,
    MANDATORY_AGENT_ROLES,
    TaskStepRepository,
    ToolCallRepository,
    UsageRecordRepository,
    WorkspacePolicyRepository,
)
from integrations.github.client import GitHubAppClient
from integrations.llm.gateway import (
    LLMUsage,
    ModelGateway,
    SUPPORTED_AGENT_PROVIDERS,
    clear_token_usage,
    estimate_cost_usd,
    resolve_provider_api_key,
)
from orchestration.graph.state import AgentTaskState
from orchestration.policies.risk_matrix import PolicyEngine
from orchestration.state.lifecycle import TaskStateManager
from packages.config.settings import get_settings
from packages.contracts.models import DiffSummary, ResearchResult, ReviewResult, SecurityResult, TaskPlan, TestingResult
from packages.shared.constants import AgentRole, TaskClassification, TaskStatus, TaskType
from packages.shared.errors import GitHubIntegrationError, SecurityBlockError
from packages.shared.logging import get_logger, redact_dict, redact_secrets
from sandbox import get_sandbox_provider
from sandbox.interface.base import SandboxProvider

logger = get_logger("aegiscode.orchestration.workflow")


class AegisWorkflowRunner:
    """Orchestrates conditional multi-agent software engineering workflows."""

    def __init__(
        self,
        task_repo: Optional[TaskRepository] = None,
        audit_repo: Optional[AuditRepository] = None,
        sandbox: Optional[SandboxProvider] = None,
        github: Optional[GitHubAppClient] = None,
        supervisor: Optional[SupervisorAgent] = None,
        researcher: Optional[ResearchAgent] = None,
        planner: Optional[PlannerAgent] = None,
        coder: Optional[CodingAgent] = None,
        tester: Optional[TestingAgent] = None,
        repair_agent: Optional[RepairAgent] = None,
        security: Optional[SecurityAgent] = None,
        reviewer: Optional[ReviewAgent] = None,
    ):
        self.task_repo = task_repo or TaskRepository()
        self.audit_repo = audit_repo or AuditRepository()
        self.gh_install_repo = GitHubInstallationRepository()
        self.repo_repo = RepositoryRepository()
        self.policy_repo = WorkspacePolicyRepository()
        self.agent_config_repo = AgentConfigRepository()
        self.run_repo = AgentRunRepository()
        self.tool_repo = ToolCallRepository()
        self.step_repo = TaskStepRepository()
        self.usage_repo = UsageRecordRepository()
        self.state_mgr = TaskStateManager(self.task_repo, self.audit_repo)
        self.policy_engine = PolicyEngine()
        self._sandbox = sandbox
        self.github = github or GitHubAppClient()
        self.supervisor = supervisor or SupervisorAgent()
        self.researcher = researcher or ResearchAgent()
        self.planner = planner or PlannerAgent()
        self.coder = coder or CodingAgent()
        self.tester = tester or TestingAgent()
        self.repair_agent = repair_agent or RepairAgent(coder=self.coder, tester=self.tester)
        self.security = security or SecurityAgent()
        self.reviewer = reviewer or ReviewAgent()

    def _get_sandbox(self, allow_network: Optional[bool] = None) -> SandboxProvider:
        if self._sandbox is not None:
            return self._sandbox
        self._sandbox = get_sandbox_provider(allow_network_override=allow_network)
        return self._sandbox

    async def _is_cancelled(self, task_id: str, org_id: str) -> bool:
        try:
            fresh = await self.task_repo.get_by_id(task_id, organization_id=org_id)
            if not fresh:
                return True
            status_val = getattr(fresh.status, "value", str(fresh.status))
            return status_val == TaskStatus.CANCELLED.value
        except Exception:
            return False

    async def _set_step_status(
        self,
        state: AgentTaskState,
        agent: AgentRole,
        step_status: str,
        duration_seconds: Optional[float] = None,
    ) -> None:
        try:
            col = await self.step_repo._col()
            now = datetime.now(timezone.utc)
            updates: Dict[str, Any] = {"status": step_status, "updated_at": now}
            if step_status == "running":
                updates["started_at"] = now
            elif step_status in ("completed", "failed", "skipped"):
                updates["completed_at"] = now
                if duration_seconds is not None:
                    updates["duration_seconds"] = round(duration_seconds, 2)
            allowed_from = ["pending", "running", "failed"] if step_status == "completed" else ["pending", "running"]
            target = await col.find_one(
                {
                    "task_id": state.task_id,
                    "organization_id": state.organization_id,
                    "agent": agent.value,
                    "status": {"$in": allowed_from},
                },
                sort=[("step_number", 1)],
            )
            if target:
                await col.update_one({"_id": target["_id"]}, {"$set": updates})
        except Exception as exc:
            logger.debug(f"TaskStep status update skipped for {agent.value}: {exc}")

    def _accepts_kwarg(self, fn: Any, kwarg: str) -> bool:
        try:
            sig = inspect.signature(fn)
            if kwarg in sig.parameters:
                return True
            return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        except Exception:
            return False

    async def _resolve_effective_agent_configs(
        self,
        organization_id: str,
        execution_policy: str,
        workspace_policy: WorkspacePolicy,
    ) -> Dict[str, Dict[str, Any]]:
        """Load, validate, and apply policy guardrails to workspace agent configurations."""
        settings = get_settings()
        configs = await self.agent_config_repo.list_or_seed_for_org(organization_id)
        effective: Dict[str, Dict[str, Any]] = {}
        strict_mode = execution_policy == "strict"

        for cfg in configs:
            role = cfg.role
            raw_enabled = bool(cfg.enabled)
            is_mandatory = role in MANDATORY_AGENT_ROLES or strict_mode
            eff_enabled = True if is_mandatory else raw_enabled

            req_prov = (cfg.model_provider or settings.MODEL_PROVIDER).strip().lower()
            req_model = (cfg.model_name or settings.MODEL_NAME).strip()

            prov_valid = req_prov in SUPPORTED_AGENT_PROVIDERS
            key_available = bool(resolve_provider_api_key(req_prov, settings)) or settings.is_test
            if not prov_valid or not key_available:
                default_prov = (settings.MODEL_PROVIDER or "groq").strip().lower()
                if default_prov == "mock" and not settings.is_test:
                    default_prov = "groq" if settings.MODEL_API_KEY else (settings.MODEL_FALLBACK_PROVIDER or "gemini")
                default_model = (
                    settings.MODEL_NAME.strip()
                    if default_prov == (settings.MODEL_PROVIDER or "").strip().lower()
                    else (settings.MODEL_FALLBACK_NAME or "gemini-3.1-flash-lite-preview")
                )
                eff_prov = default_prov
                eff_model = default_model
                fallback_note = f"Requested '{req_prov}/{req_model}' unavailable; reverted to '{eff_prov}/{eff_model}'."
            else:
                eff_prov = req_prov
                eff_model = req_model or settings.MODEL_NAME.strip()
                fallback_note = None

            default_timeout = (
                settings.CODER_RUNTIME_TIMEOUT
                if role == AgentRole.CODER.value
                else settings.MODEL_TIMEOUT_SECONDS
            )
            eff_temp = max(0.0, min(1.0, float(cfg.temperature if cfg.temperature is not None else settings.MODEL_TEMPERATURE)))
            eff_max_tok = max(256, min(32768, int(cfg.max_tokens or settings.MODEL_MAX_TOKENS)))
            eff_timeout = max(15, min(900, int(cfg.timeout_seconds or default_timeout)))

            is_model_overridden = (
                eff_prov != (settings.MODEL_PROVIDER or "").strip().lower()
                or eff_model != (settings.MODEL_NAME or "").strip()
            )
            if is_mandatory and not raw_enabled:
                source = "policy_enforced"
            elif (
                is_model_overridden
                or not eff_enabled
                or eff_temp != float(settings.MODEL_TEMPERATURE)
                or eff_max_tok != int(settings.MODEL_MAX_TOKENS)
                or eff_timeout != int(default_timeout)
            ):
                source = "workspace_override"
            else:
                source = "default"

            effective[role] = {
                "role": role,
                "enabled": eff_enabled,
                "requested_enabled": raw_enabled,
                "mandatory": is_mandatory,
                "model_provider": eff_prov,
                "model_name": eff_model,
                "is_model_overridden": is_model_overridden,
                "temperature": eff_temp,
                "max_tokens": eff_max_tok,
                "timeout_seconds": eff_timeout,
                "allowed_tools": list(cfg.allowed_tools or []),
                "config_source": source,
                "validation_note": fallback_note,
            }
        return effective

    def _build_agent_gateway(
        self,
        role: AgentRole,
        effective_configs: Dict[str, Dict[str, Any]],
        task_id: str,
        max_tokens_per_task: int,
    ) -> ModelGateway:
        cfg = effective_configs.get(role.value) or {}
        return ModelGateway(
            provider=cfg.get("model_provider"),
            model_name=cfg.get("model_name"),
            task_id=task_id,
            max_tokens_per_task=max_tokens_per_task,
            temperature=cfg.get("temperature"),
            max_tokens=cfg.get("max_tokens"),
            timeout_seconds=cfg.get("timeout_seconds"),
        )

    async def _begin_agent_run(
        self,
        state: AgentTaskState,
        agent: AgentRole,
        task_status: TaskStatus,
        runtime: str = "llm_gateway",
        message: Optional[str] = None,
        agent_cfg: Optional[Dict[str, Any]] = None,
    ) -> AgentRun:
        settings = get_settings()
        cfg = agent_cfg or {}
        non_llm_runtime = runtime in ("sandbox", "none", "policy_scanner")
        run_doc = AgentRun(
            organization_id=state.organization_id,
            task_id=state.task_id,
            agent=agent,
            status="running",
            provider=runtime if non_llm_runtime else (cfg.get("model_provider") or settings.MODEL_PROVIDER),
            model_name="none" if non_llm_runtime else (cfg.get("model_name") or settings.MODEL_NAME),
            runtime=runtime,
            temperature=None if non_llm_runtime else cfg.get("temperature"),
            max_tokens=None if non_llm_runtime else cfg.get("max_tokens"),
            timeout_seconds=cfg.get("timeout_seconds"),
            config_source=cfg.get("config_source", "default"),
            summary=redact_secrets(message or "")[:400] if message else None,
        )
        await self.run_repo.create(run_doc)
        await self._set_step_status(state, agent, "running")
        try:
            await self.task_repo.add_event(
                TaskEvent(
                    organization_id=state.organization_id,
                    task_id=state.task_id,
                    run_id=run_doc.id,
                    type=f"agent.{agent.value}.started",
                    actor=agent.value,
                    status=task_status.value,
                    metadata={"message": message or f"{agent.value.title()} agent running."},
                )
            )
        except Exception as exc:
            logger.debug(f"Agent start event skipped: {exc}")
        return run_doc

    async def _complete_agent_run(
        self,
        state: AgentTaskState,
        run_doc: AgentRun,
        status: str,
        duration_seconds: float,
        task_status: Optional[TaskStatus] = None,
        usage: Optional[LLMUsage] = None,
        in_tokens: int = 0,
        out_tokens: int = 0,
        model_name: str = "",
        provider: str = "",
        runtime: str = "llm_gateway",
        summary: Optional[str] = None,
        error: Optional[str] = None,
    ) -> AgentRun:
        settings = get_settings()
        u_in = (usage.input_tokens if usage else 0) or in_tokens
        u_out = (usage.output_tokens if usage else 0) or out_tokens
        u_tot = u_in + u_out
        if runtime in ("sandbox", "none", "policy_scanner") and not (usage and usage.model):
            eff_model = model_name or "none"
            eff_prov = provider or runtime
        else:
            eff_model = (usage.model if usage and usage.model else model_name) or run_doc.model_name or settings.MODEL_NAME
            eff_prov = (usage.provider if usage and usage.provider else provider) or run_doc.provider or settings.MODEL_PROVIDER
        cost = (usage.cost_usd if usage and usage.cost_usd else 0.0) or estimate_cost_usd(eff_model, u_in, u_out)

        state.input_tokens += u_in
        state.output_tokens += u_out
        state.tokens_consumed = state.input_tokens + state.output_tokens
        state.estimated_cost_usd = round(state.estimated_cost_usd + cost, 6)

        clean_summary = redact_secrets(summary or "")[:800] if summary else None
        clean_error = redact_secrets(error or "")[:800] if error else None
        updates = {
            "status": status,
            "provider": eff_prov,
            "model_name": eff_model,
            "runtime": runtime,
            "input_tokens": u_in,
            "output_tokens": u_out,
            "cost_usd": cost,
            "duration_seconds": round(duration_seconds, 2),
            "summary": clean_summary,
            "error": clean_error,
        }
        updated = await self.run_repo.update(run_doc.id, updates, organization_id=state.organization_id)
        await self._set_step_status(state, run_doc.agent, status, duration_seconds=duration_seconds)

        try:
            await self.task_repo.add_event(
                TaskEvent(
                    organization_id=state.organization_id,
                    task_id=state.task_id,
                    run_id=run_doc.id,
                    type=f"agent.{run_doc.agent.value}.{status}",
                    actor=run_doc.agent.value,
                    status=(task_status.value if task_status else state.status.value),
                    metadata={
                        "message": clean_summary or clean_error or f"{run_doc.agent.value} {status}.",
                        "duration_seconds": round(duration_seconds, 2),
                        "tokens": u_tot,
                    },
                )
            )
        except Exception as exc:
            logger.debug(f"Agent finish event skipped: {exc}")

        if u_tot > 0:
            await self.usage_repo.create(
                UsageRecord(
                    organization_id=state.organization_id,
                    user_id=state.user_id,
                    task_id=state.task_id,
                    agent=run_doc.agent.value,
                    provider=eff_prov,
                    model_name=eff_model,
                    input_tokens=u_in,
                    output_tokens=u_out,
                    total_tokens=u_tot,
                    cost_usd=cost,
                )
            )
        return updated or run_doc

    async def _save_staged_artifacts(self, state: AgentTaskState) -> None:
        """Persist modified/added file contents and deletions in MongoDB for approval resumption."""
        db = await get_database()
        await db["task_artifacts"].update_one(
            {"task_id": state.task_id, "organization_id": state.organization_id},
            {
                "$set": {
                    "task_id": state.task_id,
                    "organization_id": state.organization_id,
                    "staged_files": state.staged_files,
                    "deleted_files": state.deleted_files,
                    "base_branch": state.base_branch,
                    "base_commit": state.base_commit,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
            upsert=True,
        )

    async def _load_staged_artifacts(self, state: AgentTaskState) -> None:
        db = await get_database()
        doc = await db["task_artifacts"].find_one(
            {"task_id": state.task_id, "organization_id": state.organization_id}
        )
        if doc:
            state.staged_files = doc.get("staged_files") or {}
            state.deleted_files = doc.get("deleted_files") or []
            if doc.get("base_commit") and not state.base_commit:
                state.base_commit = doc["base_commit"]
            if doc.get("base_branch"):
                state.base_branch = doc["base_branch"]

    async def _resolve_repo_and_token(
        self, task: Task
    ) -> Tuple[Optional[Repository], Optional[GitHubInstallation], Optional[str]]:
        """Resolve authorized repository and installation/PAT token strictly within task.organization_id."""
        target_repo = await self.repo_repo.get_by_id_or_slug(task.organization_id, task.repository_id)
        if not target_repo:
            return None, None, None

        gh_install: Optional[GitHubInstallation] = None
        if target_repo.github_installation_id:
            gh_install = await self.gh_install_repo.get_by_installation_id(
                target_repo.github_installation_id,
                organization_id=task.organization_id,
            )
        if not gh_install:
            org_insts = await self.gh_install_repo.list_by_org(task.organization_id)
            gh_install = org_insts[0] if org_insts else None

        token: Optional[str] = None
        if gh_install:
            if getattr(gh_install, "auth_type", "app") == "pat" and gh_install.access_token:
                token = gh_install.access_token
            elif self.github.is_configured and gh_install.installation_id:
                token = await self.github.get_installation_token(gh_install.installation_id)
        return target_repo, gh_install, token

    async def _hydrate_sandbox(
        self,
        sandbox: SandboxProvider,
        state: AgentTaskState,
        target_repo: Optional[Repository],
        token: Optional[str],
    ) -> None:
        """Populate isolated sandbox cleanly without exposing GitHub credentials inside it."""
        await sandbox.create_workspace(state.workspace_id)
        if target_repo and token:
            repo_slug = target_repo.full_name or f"{target_repo.owner_login}/{target_repo.name}"
            if hasattr(self.github, "download_archive_with_manifest"):
                base_sha, files, manifest = await self.github.download_archive_with_manifest(
                    repo_slug=repo_slug,
                    branch=state.base_branch,
                    token=token,
                    expected_sha=state.base_commit,
                )
            else:
                base_sha, files = await self.github.download_archive_files(
                    repo_slug=repo_slug,
                    branch=state.base_branch,
                    token=token,
                )
                manifest = [
                    {
                        "file_path": p,
                        "size_bytes": len((c or "").encode("utf-8", errors="replace")),
                        "hydratable": True,
                        "reason": None,
                    }
                    for p, c in files.items()
                ]
            state.base_commit = base_sha
            state.repository_full_name = repo_slug
            state.archive_manifest = manifest
            blocked_sensitive: List[str] = []
            for rel_path, content in files.items():
                try:
                    await sandbox.write_file(state.workspace_id, rel_path, content)
                except SecurityBlockError:
                    blocked_sensitive.append(rel_path)
                    logger.warning(f"Blocked writing tracked sensitive file '{rel_path}' into sandbox.")
            state.blocked_sensitive_files = blocked_sensitive
            logger.info(f"Hydrated {len(files)} files from {repo_slug}@{state.base_branch} ({base_sha[:7]}) into sandbox.")
        elif target_repo and not token:
            raise GitHubIntegrationError(
                f"Repository '{target_repo.full_name}' has no active GitHub App or PAT credentials in this workspace."
            )

        # Initialize credential-free local git snapshot inside sandbox solely for clean diffs
        await sandbox.execute_command(state.workspace_id, "git init")
        await sandbox.execute_command(state.workspace_id, 'git config user.name "AegisCode[bot]"')
        await sandbox.execute_command(state.workspace_id, 'git config user.email "bot@aegiscode.ai"')
        await sandbox.execute_command(state.workspace_id, "git add -A")
        # Baseline snapshot commit inside sandbox is only needed when files exist
        files_in_ws = await sandbox.list_files(state.workspace_id)
        if files_in_ws:
            await sandbox.execute_command(state.workspace_id, 'git commit -m "Base snapshot"')

    async def _capture_staged_changes(self, sandbox: SandboxProvider, state: AgentTaskState) -> None:
        """Read modified/added file contents and deleted paths from sandbox into state."""
        staged: Dict[str, str] = {}
        deleted: List[str] = []
        if state.diff_summary and state.diff_summary.files:
            for fd in state.diff_summary.files:
                if fd.status == "deleted":
                    deleted.append(fd.file_path)
                else:
                    try:
                        staged[fd.file_path] = await sandbox.read_file(state.workspace_id, fd.file_path)
                    except Exception as exc:
                        logger.warning(f"Could not snapshot modified file {fd.file_path}: {exc}")
        state.staged_files = staged
        state.deleted_files = deleted

    async def _persist_task_telemetry(self, state: AgentTaskState, extra: Optional[dict] = None) -> None:
        fields: Dict[str, Any] = {
            "input_tokens": state.input_tokens,
            "output_tokens": state.output_tokens,
            "tokens_consumed": state.tokens_consumed,
            "estimated_cost_usd": state.estimated_cost_usd,
            "retry_count": state.repair_count,
            "base_commit": state.base_commit,
            "working_branch": state.working_branch,
        }
        if state.repository_full_name:
            fields["repository_full_name"] = state.repository_full_name
        if extra:
            fields.update(extra)
        await self.task_repo.update(state.task_id, fields, organization_id=state.organization_id)

    async def execute_task_workflow(self, task: Task) -> AgentTaskState:
        """Execute or resume the stateful conditional multi-agent workflow."""
        workspace_id = f"ws-{task.id}"
        try:
            workspace_policy: WorkspacePolicy = await self.policy_repo.get_or_create_default(task.organization_id)
            effective_configs = await self._resolve_effective_agent_configs(
                task.organization_id,
                task.execution_policy or "standard",
                workspace_policy,
            )
            sandbox = self._get_sandbox(allow_network=workspace_policy.allow_sandbox_network)

            target_repo, _, gh_token = await self._resolve_repo_and_token(task)
        except asyncio.CancelledError:
            if await self._is_cancelled(task.id, task.organization_id):
                fallback_state = AgentTaskState(
                    task_id=task.id,
                    organization_id=task.organization_id,
                    user_id=task.user_id,
                    repository_id=task.repository_id,
                    workspace_id=f"ws-{task.id[:8]}",
                    title=task.title,
                    description=task.description,
                )
                return await self._handle_cancel(task, fallback_state)
            try:
                await self.task_repo.update(
                    task.id,
                    {"locked_by": None, "heartbeat_at": None, "pending_recovery": True},
                    organization_id=task.organization_id,
                )
            except Exception as rel_err:
                logger.warning(f"Failed releasing lease during setup cancel for {task.id}: {rel_err}")
            raise
        base_branch = task.branch or (target_repo.default_branch if target_repo else "main") or "main"

        state = AgentTaskState(
            task_id=task.id,
            organization_id=task.organization_id,
            user_id=task.user_id,
            repository_id=task.repository_id,
            repository_full_name=target_repo.full_name if target_repo else (task.repository_full_name or ""),
            title=task.title,
            description=task.description,
            acceptance_criteria=list(task.acceptance_criteria or []),
            constraints=list(task.constraints or []),
            execution_policy=task.execution_policy,
            task_type=getattr(task, "task_type", None) or TaskType.ENGINEERING_TASK.value,
            audit_mode=getattr(task, "audit_mode", None),
            audit_id=getattr(task, "audit_id", None),
            audit_scope=getattr(task, "audit_scope", None),
            workspace_id=workspace_id,
            base_branch=base_branch,
            base_commit=task.base_commit,
            working_branch=task.working_branch or f"aegiscode/task-{task.id[:8]}",
            commit_sha=task.commit_sha,
            max_repairs=workspace_policy.max_repair_attempts,
            repair_count=task.retry_count or 0,
            input_tokens=task.input_tokens or 0,
            output_tokens=task.output_tokens or 0,
            tokens_consumed=task.tokens_consumed or 0,
            estimated_cost_usd=task.estimated_cost_usd or 0.0,
            status=task.status if isinstance(task.status, TaskStatus) else TaskStatus(str(task.status)),
            pull_request_url=task.pull_request_url,
            pull_request_number=task.pull_request_number,
        )

        # Restore prior checkpoints when resuming from approval
        if isinstance(task.plan, TaskPlan):
            state.plan = task.plan
        elif isinstance(task.plan, dict):
            state.plan = TaskPlan.model_validate(task.plan)
        if isinstance(task.research, ResearchResult):
            state.research = task.research
        elif isinstance(task.research, dict):
            state.research = ResearchResult.model_validate(task.research)
        if isinstance(task.diff, DiffSummary):
            state.diff_summary = task.diff
        elif isinstance(task.diff, dict):
            state.diff_summary = DiffSummary.model_validate(task.diff)
        if isinstance(task.test_results, TestingResult):
            state.testing = task.test_results
        elif isinstance(task.test_results, dict):
            state.testing = TestingResult.model_validate(task.test_results)
        if isinstance(task.security_results, SecurityResult):
            state.security = task.security_results
        elif isinstance(task.security_results, dict):
            state.security = SecurityResult.model_validate(task.security_results)
        if isinstance(task.review_results, ReviewResult):
            state.review = task.review_results
        elif isinstance(task.review_results, dict):
            state.review = ReviewResult.model_validate(task.review_results)

        clear_token_usage(task.id)

        async def cancel_cb() -> bool:
            return await self._is_cancelled(task.id, task.organization_id)

        approval_repo = BaseRepository(Approval, "approvals")
        current_status = state.status

        async def _on_tool_call(tool_name: str, args: dict, result: dict, error: Optional[str], duration: float) -> None:
            await self.tool_repo.create(
                ToolCall(
                    organization_id=state.organization_id,
                    task_id=state.task_id,
                    run_id=task.trace_id or state.task_id,
                    agent=AgentRole.CODER,
                    tool_name=tool_name,
                    arguments=redact_dict(args),
                    result=redact_dict(result),
                    error=redact_secrets(error) if error else None,
                    duration_seconds=duration,
                )
            )

        try:
            # Ensure initial state moves to QUEUED -> REPOSITORY_ANALYSIS when starting fresh
            if current_status == TaskStatus.CREATED:
                task = await self.state_mgr.transition_to(
                    task, TaskStatus.QUEUED, actor="supervisor", reason="Task queued for durable execution."
                )
                current_status = TaskStatus.QUEUED

            if state.task_type == TaskType.FULL_REPOSITORY_HEALTH_AUDIT.value:
                from orchestration.audit.runner import execute_audit_workflow

                return await execute_audit_workflow(
                    runner=self,
                    task=task,
                    state=state,
                    sandbox=sandbox,
                    target_repo=target_repo,
                    gh_token=gh_token,
                    workspace_policy=workspace_policy,
                    effective_configs=effective_configs,
                    cancel_cb=cancel_cb,
                    on_tool_call=_on_tool_call,
                )

            skip_to_github = current_status in (
                TaskStatus.CREATING_BRANCH,
                TaskStatus.COMMITTING,
                TaskStatus.CREATING_PULL_REQUEST,
            )
            resuming_after_plan = current_status == TaskStatus.IMPLEMENTATION and state.plan is not None

            if not skip_to_github:
                await self._hydrate_sandbox(sandbox, state, target_repo, gh_token)
                await self._persist_task_telemetry(state, {"effective_agent_configs": effective_configs})

                if await cancel_cb():
                    return await self._handle_cancel(task, state)

                # --- Stage 1: Supervisor Routing & Repository Research ---
                if not resuming_after_plan:
                    if task.status not in (TaskStatus.QUEUED, TaskStatus.REPOSITORY_ANALYSIS):
                        interrupted_stage = getattr(task.status, "value", str(task.status))
                        task = await self.state_mgr.transition_to(
                            task,
                            TaskStatus.FAILED,
                            actor="supervisor",
                            reason=f"Recovering interrupted worker execution from {interrupted_stage}.",
                        )
                        task = await self.state_mgr.transition_to(
                            task,
                            TaskStatus.QUEUED,
                            actor="supervisor",
                            reason="Re-queued for fresh sandbox execution after worker crash recovery.",
                        )
                    task = await self.state_mgr.transition_to(
                        task,
                        TaskStatus.REPOSITORY_ANALYSIS,
                        actor="supervisor",
                        reason="Supervisor routing task and Researcher inspecting repository.",
                    )
                    sup_cfg = effective_configs.get(AgentRole.SUPERVISOR.value, {})
                    sup_run = await self._begin_agent_run(
                        state,
                        AgentRole.SUPERVISOR,
                        TaskStatus.REPOSITORY_ANALYSIS,
                        message="Supervisor classifying task, assessing feasibility, and assigning agent roster.",
                        agent_cfg=sup_cfg,
                    )
                    t0 = time.perf_counter()
                    try:
                        sup_kwargs: Dict[str, Any] = {
                            "task_id": task.id,
                            "title": state.title,
                            "description": state.description,
                            "constraints": state.constraints,
                            "execution_policy": state.execution_policy,
                            "workspace_policy": workspace_policy,
                            "cancel_check": cancel_cb,
                        }
                        if self._accepts_kwarg(self.supervisor.assess_and_route, "agent_configs"):
                            sup_kwargs["agent_configs"] = effective_configs
                        if self._accepts_kwarg(self.supervisor.assess_and_route, "gateway"):
                            sup_kwargs["gateway"] = self._build_agent_gateway(
                                AgentRole.SUPERVISOR, effective_configs, task.id, workspace_policy.max_tokens_per_task
                            )
                        decision, sup_usage = await self.supervisor.assess_and_route(**sup_kwargs)
                    except Exception as exc:
                        await self._complete_agent_run(
                            state, sup_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
                        )
                        raise
                    state.supervisor_decision = decision
                    await self._complete_agent_run(
                        state,
                        sup_run,
                        "completed",
                        time.perf_counter() - t0,
                        TaskStatus.REPOSITORY_ANALYSIS,
                        usage=sup_usage,
                        summary=f"Classified as {decision.classification.value}; team={[a.value for a in decision.selected_agents]}",
                    )

                    if not decision.feasible:
                        reason = decision.infeasibility_reason or "Task deemed infeasible or unsafe by Supervisor."
                        task = await self.state_mgr.transition_to(task, TaskStatus.BLOCKED, actor="supervisor", reason=reason)
                        state.status = TaskStatus.BLOCKED
                        state.error = reason
                        await self._persist_task_telemetry(state)
                        return state

                    await self._persist_task_telemetry(
                        state,
                        {
                            "task_classification": decision.classification.value,
                            "selected_agents": [a.value for a in decision.selected_agents],
                        },
                    )

                    # Researcher executes in sandbox (honors optional disable override)
                    if AgentRole.RESEARCHER in decision.selected_agents:
                        res_cfg = effective_configs.get(AgentRole.RESEARCHER.value, {})
                        res_run = await self._begin_agent_run(
                            state,
                            AgentRole.RESEARCHER,
                            TaskStatus.REPOSITORY_ANALYSIS,
                            message="Researcher reading repository structure, manifests, and source code in sandbox.",
                            agent_cfg=res_cfg,
                        )
                        t0 = time.perf_counter()
                        try:
                            res_kwargs: Dict[str, Any] = {
                                "task_id": task.id,
                                "task_title": state.title,
                                "task_description": state.description,
                                "sandbox": sandbox,
                                "workspace_id": workspace_id,
                                "cancel_check": cancel_cb,
                            }
                            if self._accepts_kwarg(self.researcher.investigate, "gateway"):
                                res_kwargs["gateway"] = self._build_agent_gateway(
                                    AgentRole.RESEARCHER, effective_configs, task.id, workspace_policy.max_tokens_per_task
                                )
                            state.research, res_usage = await self.researcher.investigate(**res_kwargs)
                        except Exception as exc:
                            await self._complete_agent_run(
                                state, res_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
                            )
                            raise
                        await self._complete_agent_run(
                            state,
                            res_run,
                            "completed",
                            time.perf_counter() - t0,
                            TaskStatus.REPOSITORY_ANALYSIS,
                            usage=res_usage,
                            summary=state.research.summary,
                        )
                        await self._persist_task_telemetry(state, {"research": state.research.model_dump()})
                    else:
                        skip_res = await self._begin_agent_run(
                            state,
                            AgentRole.RESEARCHER,
                            TaskStatus.REPOSITORY_ANALYSIS,
                            runtime="none",
                            message="Researcher disabled by workspace agent configuration.",
                            agent_cfg=effective_configs.get(AgentRole.RESEARCHER.value, {}),
                        )
                        await self._complete_agent_run(
                            state,
                            skip_res,
                            "skipped",
                            0.0,
                            TaskStatus.REPOSITORY_ANALYSIS,
                            runtime="none",
                            summary="Skipped via workspace agent override (researcher.enabled=false).",
                        )

                    if await cancel_cb():
                        return await self._handle_cancel(task, state)

                    # --- Stage 2: Planning (conditional; honors optional disable unless plan approval/policy requires) ---
                    if AgentRole.PLANNER in decision.selected_agents or decision.requires_plan_approval:
                        task = await self.state_mgr.transition_to(
                            task,
                            TaskStatus.PLANNING,
                            actor="planner",
                            reason="Planning agent creating minimal actionable implementation plan.",
                        )
                        plan_cfg = effective_configs.get(AgentRole.PLANNER.value, {})
                        plan_run = await self._begin_agent_run(
                            state,
                            AgentRole.PLANNER,
                            TaskStatus.PLANNING,
                            message="Planner drafting targeted implementation plan and impacted files.",
                            agent_cfg=plan_cfg,
                        )
                        t0 = time.perf_counter()
                        try:
                            plan_kwargs: Dict[str, Any] = {
                                "task_id": task.id,
                                "title": state.title,
                                "description": state.description,
                                "acceptance_criteria": state.acceptance_criteria,
                                "constraints": state.constraints,
                                "research": state.research,
                                "decision": decision,
                                "cancel_check": cancel_cb,
                            }
                            if self._accepts_kwarg(self.planner.create_plan, "gateway"):
                                plan_kwargs["gateway"] = self._build_agent_gateway(
                                    AgentRole.PLANNER, effective_configs, task.id, workspace_policy.max_tokens_per_task
                                )
                            state.plan, plan_usage = await self.planner.create_plan(**plan_kwargs)
                        except Exception as exc:
                            await self._complete_agent_run(
                                state, plan_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
                            )
                            raise
                        await self._complete_agent_run(
                            state,
                            plan_run,
                            "completed",
                            time.perf_counter() - t0,
                            TaskStatus.PLANNING,
                            usage=plan_usage,
                            summary=state.plan.summary,
                        )
                        await self._persist_task_telemetry(state, {"plan": state.plan.model_dump()})

                        # Persist planned TaskSteps
                        for step in state.plan.steps:
                            await self.step_repo.create(
                                TaskStep(
                                    organization_id=state.organization_id,
                                    task_id=state.task_id,
                                    step_number=step.step_number,
                                    name=step.title,
                                    agent=step.assigned_agent,
                                    status="completed" if step.assigned_agent in (AgentRole.RESEARCHER, AgentRole.PLANNER) else "pending",
                                )
                            )

                        # Check human plan approval gate when required
                        approved_plan = await approval_repo.list(
                            query={"task_id": task.id, "approval_type": "plan_approval", "status": "approved"},
                            organization_id=state.organization_id,
                        )
                        if decision.requires_plan_approval and not approved_plan:
                            pending_plan = await approval_repo.list(
                                query={"task_id": task.id, "approval_type": "plan_approval", "status": "pending"},
                                organization_id=state.organization_id,
                            )
                            if not pending_plan:
                                await approval_repo.create(
                                    Approval(
                                        task_id=task.id,
                                        organization_id=task.organization_id,
                                        approval_type="plan_approval",
                                        requested_by=task.user_id,
                                        requested_by_agent="planner",
                                        action="Approve High-Risk Implementation Plan",
                                        risk_level=decision.risk_level.value,
                                        reason=(
                                            f"Task classified as '{decision.classification.value}' ({decision.risk_level.value} risk). "
                                            f"Plan targets: {', '.join(state.plan.impacted_files[:5]) or 'repository files'}."
                                        ),
                                        details={"plan_summary": state.plan.summary, "impacted_files": state.plan.impacted_files},
                                    )
                                )
                            task = await self.state_mgr.transition_to(
                                task,
                                TaskStatus.WAITING_FOR_PLAN_APPROVAL,
                                actor="planner",
                                reason="Waiting for human approval of implementation plan before modifying code.",
                            )
                            state.status = TaskStatus.WAITING_FOR_PLAN_APPROVAL
                            state.requires_approval = True
                            return state
                    else:
                        skip_plan = await self._begin_agent_run(
                            state,
                            AgentRole.PLANNER,
                            TaskStatus.REPOSITORY_ANALYSIS,
                            runtime="none",
                            message="Planner skipped for lightweight task or workspace agent override.",
                            agent_cfg=effective_configs.get(AgentRole.PLANNER.value, {}),
                        )
                        await self._complete_agent_run(
                            state,
                            skip_plan,
                            "skipped",
                            0.0,
                            TaskStatus.REPOSITORY_ANALYSIS,
                            runtime="none",
                            summary="Skipped via task classification or workspace agent override.",
                        )

                # --- Pre-Implementation Security Check for auth/security/infra tasks ---
                selected_roles = (
                    set(state.supervisor_decision.selected_agents)
                    if state.supervisor_decision
                    else {AgentRole(r) for r in (task.selected_agents or [a.value for a in AgentRole])}
                )
                classification = (
                    state.supervisor_decision.classification
                    if state.supervisor_decision
                    else TaskClassification(task.task_classification or TaskClassification.NEW_FEATURE.value)
                )

                # Pre-implementation security review for auth/security/infra tasks
                sec_cfg = effective_configs.get(AgentRole.SECURITY.value, {})
                if classification in (TaskClassification.SECURITY_OR_AUTH, TaskClassification.HIGH_RISK_INFRA):
                    pre_run = await self._begin_agent_run(
                        state,
                        AgentRole.SECURITY,
                        task.status,
                        runtime="policy_scanner",
                        message="Security Agent auditing implementation plan prior to code edits.",
                        agent_cfg=sec_cfg,
                    )
                    t0 = time.perf_counter()
                    pre_sec = await self.security.audit_plan(
                        plan_summary=state.plan.summary if state.plan else state.title,
                        impacted_files=state.plan.impacted_files if state.plan else [],
                        description=state.description,
                    )
                    await self._complete_agent_run(
                        state,
                        pre_run,
                        "completed" if pre_sec.passed else "failed",
                        time.perf_counter() - t0,
                        task.status,
                        runtime="policy_scanner",
                        summary=pre_sec.summary,
                    )
                    if not pre_sec.passed or pre_sec.blocked:
                        task = await self.state_mgr.transition_to(
                            task, TaskStatus.BLOCKED, actor="security", reason=pre_sec.summary
                        )
                        state.status = TaskStatus.BLOCKED
                        state.error = pre_sec.summary
                        await self._persist_task_telemetry(state)
                        return state

                # --- Stage 3: Implementation (Single Controlled Mutation Owner via OpenHands) ---
                if await cancel_cb():
                    return await self._handle_cancel(task, state)

                no_changes_needed = False
                no_change_reason: Optional[str] = None
                coder_cfg = effective_configs.get(AgentRole.CODER.value, {})
                if state.plan and not state.plan.requires_code_changes:
                    no_changes_needed = True
                    no_change_reason = (
                        state.plan.no_change_reason
                        or state.plan.summary
                        or "Planner verified no code changes are required for this task."
                    )
                    skip_run = await self._begin_agent_run(
                        state,
                        AgentRole.CODER,
                        task.status,
                        runtime="none",
                        message=f"Skipping code edits: {no_change_reason}",
                        agent_cfg=coder_cfg,
                    )
                    await self._complete_agent_run(
                        state,
                        skip_run,
                        "skipped",
                        0.0,
                        task.status,
                        runtime="none",
                        model_name="none",
                        provider="none",
                        summary=no_change_reason,
                    )
                    state.diff_summary = DiffSummary()
                    await self._persist_task_telemetry(state, {"diff": state.diff_summary.model_dump()})
                else:
                    task = await self.state_mgr.transition_to(
                        task,
                        TaskStatus.IMPLEMENTATION,
                        actor="coder",
                        reason="Coder Agent implementing approved plan inside isolated sandbox.",
                    )
                    coder_run = await self._begin_agent_run(
                        state,
                        AgentRole.CODER,
                        TaskStatus.IMPLEMENTATION,
                        runtime=get_settings().CODER_RUNTIME,
                        message=f"Coder Agent editing code via {get_settings().CODER_RUNTIME} inside isolated sandbox.",
                        agent_cfg=coder_cfg,
                    )
                    t0 = time.perf_counter()
                    try:
                        coder_kwargs: Dict[str, Any] = {
                            "task_id": task.id,
                            "organization_id": state.organization_id,
                            "run_id": task.trace_id or uuid.uuid4().hex[:12],
                            "task_title": state.title,
                            "task_description": state.description,
                            "workspace_id": workspace_id,
                            "sandbox": sandbox,
                            "research": state.research,
                            "plan": state.plan,
                            "acceptance_criteria": state.acceptance_criteria,
                            "constraints": state.constraints,
                            "timeout_seconds": coder_cfg.get("timeout_seconds") or get_settings().CODER_RUNTIME_TIMEOUT,
                            "on_tool_call": _on_tool_call,
                            "cancel_check": cancel_cb,
                        }
                        if coder_cfg.get("is_model_overridden"):
                            if self._accepts_kwarg(self.coder.execute_code_changes, "model_provider"):
                                coder_kwargs["model_provider"] = coder_cfg.get("model_provider")
                            if self._accepts_kwarg(self.coder.execute_code_changes, "model_name"):
                                coder_kwargs["model_name"] = coder_cfg.get("model_name")
                        if coder_cfg.get("temperature") is not None and self._accepts_kwarg(
                            self.coder.execute_code_changes, "temperature"
                        ):
                            coder_kwargs["temperature"] = coder_cfg.get("temperature")
                        if coder_cfg.get("max_tokens") is not None and self._accepts_kwarg(
                            self.coder.execute_code_changes, "max_tokens"
                        ):
                            coder_kwargs["max_tokens"] = coder_cfg.get("max_tokens")
                        if coder_cfg.get("allowed_tools") and self._accepts_kwarg(
                            self.coder.execute_code_changes, "allowed_tools"
                        ):
                            coder_kwargs["allowed_tools"] = coder_cfg.get("allowed_tools")
                        state.coding = await self.coder.execute_code_changes(**coder_kwargs)
                    except Exception as exc:
                        await self._complete_agent_run(
                            state,
                            coder_run,
                            "failed",
                            time.perf_counter() - t0,
                            TaskStatus.FAILED,
                            runtime=get_settings().CODER_RUNTIME,
                            error=str(exc),
                        )
                        raise
                    state.diff_summary = state.coding.diff_summary
                    await self._complete_agent_run(
                        state,
                        coder_run,
                        "completed",
                        time.perf_counter() - t0,
                        TaskStatus.IMPLEMENTATION,
                        in_tokens=state.coding.input_tokens,
                        out_tokens=state.coding.output_tokens,
                        provider=state.coding.provider_used,
                        model_name=state.coding.model_used,
                        runtime=state.coding.runtime_used,
                        summary=state.coding.summary,
                    )
                    await self._persist_task_telemetry(state, {"diff": state.diff_summary.model_dump()})

                    if not state.diff_summary or state.diff_summary.files_changed == 0:
                        if state.coding and state.coding.no_changes_needed:
                            no_changes_needed = True
                            no_change_reason = (
                                state.coding.summary
                                or "Coding agent inspected the repository cleanly and found no changes needed."
                            )
                        else:
                            detail = f": {state.coding.summary[:400]}" if state.coding and state.coding.summary else "."
                            err = f"Coding agent completed without producing any verifiable repository changes{detail}"
                            task = await self.state_mgr.transition_to(task, TaskStatus.FAILED, actor="coder", reason=err)
                            state.status = TaskStatus.FAILED
                            state.error = err
                            return state

                # --- Stage 4: Testing & Bounded Repair Loop ---
                tester_cfg = effective_configs.get(AgentRole.TESTER.value, {})
                repair_cfg = effective_configs.get(AgentRole.REPAIR.value, {})
                run_tester = (
                    AgentRole.TESTER in selected_roles and (classification != TaskClassification.DOCS_ONLY or no_changes_needed)
                ) or (state.execution_policy == "strict" and classification != TaskClassification.DOCS_ONLY)
                if run_tester:
                    if await cancel_cb():
                        return await self._handle_cancel(task, state)

                    task = await self.state_mgr.transition_to(
                        task,
                        TaskStatus.TESTING,
                        actor="tester",
                        reason="Testing Agent running automated tests, linters, and typechecks in sandbox.",
                    )
                    test_run = await self._begin_agent_run(
                        state,
                        AgentRole.TESTER,
                        TaskStatus.TESTING,
                        runtime="sandbox",
                        message="Testing Agent executing test suite, linter, and type checks in sandbox.",
                        agent_cfg=tester_cfg,
                    )
                    t0 = time.perf_counter()
                    try:
                        state.testing = await self.tester.run_tests(sandbox, workspace_id, research=state.research)
                    except Exception as exc:
                        await self._complete_agent_run(
                            state, test_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, runtime="sandbox", error=str(exc)
                        )
                        raise
                    await self._complete_agent_run(
                        state,
                        test_run,
                        "completed" if state.testing.passed else "failed",
                        time.perf_counter() - t0,
                        TaskStatus.TESTING,
                        runtime="sandbox",
                        summary=f"Passed={state.testing.passed} ({state.testing.passed_tests}/{state.testing.total_tests})",
                    )
                    await self._persist_task_telemetry(state, {"test_results": state.testing.model_dump()})

                    while not state.testing.passed and state.repair_count < state.max_repairs:
                        if await cancel_cb():
                            return await self._handle_cancel(task, state)
                        if not repair_cfg.get("enabled", True) and state.execution_policy != "strict":
                            skip_rep = await self._begin_agent_run(
                                state,
                                AgentRole.REPAIR,
                                task.status,
                                runtime="none",
                                message="Repair Agent disabled by workspace agent configuration.",
                                agent_cfg=repair_cfg,
                            )
                            await self._complete_agent_run(
                                state,
                                skip_rep,
                                "skipped",
                                0.0,
                                task.status,
                                runtime="none",
                                summary="Skipped via workspace agent override (repair.enabled=false).",
                            )
                            break
                        state.repair_count += 1
                        task = await self.state_mgr.transition_to(
                            task,
                            TaskStatus.REPAIRING,
                            actor="repair",
                            reason=f"Repair Agent diagnosing failure (attempt {state.repair_count}/{state.max_repairs}).",
                            metadata={"attempt": state.repair_count},
                        )
                        rep_run = await self._begin_agent_run(
                            state,
                            AgentRole.REPAIR,
                            TaskStatus.REPAIRING,
                            message=f"Repair Agent fixing failing tests (attempt {state.repair_count}/{state.max_repairs}).",
                            agent_cfg=repair_cfg,
                        )
                        t0 = time.perf_counter()
                        try:
                            rep_kwargs: Dict[str, Any] = {
                                "task_id": task.id,
                                "organization_id": state.organization_id,
                                "run_id": task.trace_id or uuid.uuid4().hex[:8],
                                "attempt_number": state.repair_count,
                                "max_attempts": state.max_repairs,
                                "task_title": state.title,
                                "task_description": state.description,
                                "failing_test": state.testing,
                                "sandbox": sandbox,
                                "workspace_id": workspace_id,
                                "research": state.research,
                                "plan": state.plan,
                                "on_tool_call": _on_tool_call,
                                "cancel_check": cancel_cb,
                            }
                            if self._accepts_kwarg(self.repair_agent.diagnose_and_repair, "gateway"):
                                rep_kwargs["gateway"] = self._build_agent_gateway(
                                    AgentRole.REPAIR, effective_configs, task.id, workspace_policy.max_tokens_per_task
                                )
                            if self._accepts_kwarg(self.repair_agent.diagnose_and_repair, "coder_overrides"):
                                rep_kwargs["coder_overrides"] = {
                                    "model_provider": coder_cfg.get("model_provider") if coder_cfg.get("is_model_overridden") else None,
                                    "model_name": coder_cfg.get("model_name") if coder_cfg.get("is_model_overridden") else None,
                                    "temperature": coder_cfg.get("temperature"),
                                    "max_tokens": coder_cfg.get("max_tokens"),
                                    "timeout_seconds": coder_cfg.get("timeout_seconds"),
                                    "allowed_tools": coder_cfg.get("allowed_tools"),
                                }
                            repair_res, rep_usage = await self.repair_agent.diagnose_and_repair(**rep_kwargs)
                        except Exception as exc:
                            await self._complete_agent_run(
                                state, rep_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
                            )
                            raise
                        await self._complete_agent_run(
                            state,
                            rep_run,
                            "completed" if repair_res.fixed else "failed",
                            time.perf_counter() - t0,
                            TaskStatus.REPAIRING,
                            usage=rep_usage,
                            summary=repair_res.root_cause,
                        )
                        state.diff_summary = await sandbox.collect_diff(workspace_id)
                        if repair_res.testing_result:
                            state.testing = repair_res.testing_result
                        await self._persist_task_telemetry(
                            state,
                            {"diff": state.diff_summary.model_dump(), "test_results": state.testing.model_dump()},
                        )
                        if repair_res.escalated:
                            break
                        if state.testing.passed:
                            if state.coding and repair_res.root_cause:
                                state.coding.summary = f"Repaired after test failure: {repair_res.root_cause}"
                            task = await self.state_mgr.transition_to(
                                task,
                                TaskStatus.TESTING,
                                actor="tester",
                                reason="Retest verification passed after repair.",
                            )
                            retest_run = await self._begin_agent_run(
                                state,
                                AgentRole.TESTER,
                                TaskStatus.TESTING,
                                runtime="sandbox",
                                message="Re-verifying test suite after repair.",
                                agent_cfg=tester_cfg,
                            )
                            await self._complete_agent_run(
                                state,
                                retest_run,
                                "completed",
                                0.1,
                                TaskStatus.TESTING,
                                runtime="sandbox",
                                summary=f"Retest passed ({state.testing.passed_tests}/{state.testing.total_tests})",
                            )
                            break

                    if state.diff_summary and state.diff_summary.files_changed > 0:
                        no_changes_needed = False

                    if not state.testing.passed:
                        err = f"Automated verification failed after {state.repair_count} repair attempt(s)."
                        task = await self.state_mgr.transition_to(task, TaskStatus.FAILED, actor="repair", reason=err)
                        state.status = TaskStatus.FAILED
                        state.error = err
                        return state
                elif not tester_cfg.get("enabled", True):
                    skip_test = await self._begin_agent_run(
                        state,
                        AgentRole.TESTER,
                        task.status,
                        runtime="none",
                        message="Testing Agent disabled by workspace agent configuration.",
                        agent_cfg=tester_cfg,
                    )
                    await self._complete_agent_run(
                        state,
                        skip_test,
                        "skipped",
                        0.0,
                        task.status,
                        runtime="none",
                        summary="Skipped via workspace agent override (tester.enabled=false).",
                    )

                diff_text = "\n".join(f.patch for f in state.diff_summary.files if f.patch)

                # --- Stage 5: Security Review ---
                if (
                    AgentRole.SECURITY in selected_roles
                    or classification != TaskClassification.DOCS_ONLY
                    or no_changes_needed
                    or state.execution_policy == "strict"
                ):
                    if await cancel_cb():
                        return await self._handle_cancel(task, state)
                    task = await self.state_mgr.transition_to(
                        task,
                        TaskStatus.SECURITY_REVIEW,
                        actor="security",
                        reason="Security Agent scanning diff for secrets, injections, SSRF, and unsafe patterns.",
                    )
                    sec_run = await self._begin_agent_run(
                        state,
                        AgentRole.SECURITY,
                        TaskStatus.SECURITY_REVIEW,
                        message="Security Agent inspecting repository diff for secrets, injections, and policy compliance.",
                        agent_cfg=sec_cfg,
                    )
                    t0 = time.perf_counter()
                    try:
                        sec_kwargs: Dict[str, Any] = {
                            "diff_text": diff_text,
                            "description": state.description,
                            "task_id": task.id,
                            "cancel_check": cancel_cb,
                            "no_changes_needed": no_changes_needed,
                            "research_warnings": (state.research.prompt_injection_warnings if state.research else None),
                        }
                        if self._accepts_kwarg(self.security.audit_diff, "gateway"):
                            sec_kwargs["gateway"] = self._build_agent_gateway(
                                AgentRole.SECURITY, effective_configs, task.id, workspace_policy.max_tokens_per_task
                            )
                        state.security, sec_usage = await self.security.audit_diff(**sec_kwargs)
                    except Exception as exc:
                        await self._complete_agent_run(
                            state, sec_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
                        )
                        raise
                    await self._complete_agent_run(
                        state,
                        sec_run,
                        "completed" if state.security.passed else "failed",
                        time.perf_counter() - t0,
                        TaskStatus.SECURITY_REVIEW,
                        usage=sec_usage,
                        summary=state.security.summary,
                    )
                    await self._persist_task_telemetry(state, {"security_results": state.security.model_dump()})

                    if not state.security.passed or state.security.blocked:
                        task = await self.state_mgr.transition_to(
                            task,
                            TaskStatus.BLOCKED,
                            actor="security",
                            reason=state.security.summary,
                        )
                        state.status = TaskStatus.BLOCKED
                        state.error = state.security.summary
                        await self._persist_task_telemetry(state)
                        return state

                # --- Stage 6: Independent Code Review ---
                if await cancel_cb():
                    return await self._handle_cancel(task, state)
                rev_cfg = effective_configs.get(AgentRole.REVIEWER.value, {})
                task = await self.state_mgr.transition_to(
                    task,
                    TaskStatus.CODE_REVIEW,
                    actor="reviewer",
                    reason="Code Reviewer independently evaluating diff, acceptance criteria, and evidence.",
                )
                rev_run = await self._begin_agent_run(
                    state,
                    AgentRole.REVIEWER,
                    TaskStatus.CODE_REVIEW,
                    message="Code Reviewer inspecting diff against acceptance criteria and test outputs.",
                    agent_cfg=rev_cfg,
                )
                t0 = time.perf_counter()
                try:
                    rev_kwargs: Dict[str, Any] = {
                        "task_title": state.title,
                        "task_description": state.description,
                        "diff_text": diff_text,
                        "acceptance_criteria": state.acceptance_criteria or (state.plan.acceptance_criteria if state.plan else []),
                        "testing": state.testing,
                        "security": state.security,
                        "task_id": task.id,
                        "cancel_check": cancel_cb,
                        "no_changes_needed": no_changes_needed,
                        "no_change_reason": no_change_reason,
                    }
                    if self._accepts_kwarg(self.reviewer.review_changes, "gateway"):
                        rev_kwargs["gateway"] = self._build_agent_gateway(
                            AgentRole.REVIEWER, effective_configs, task.id, workspace_policy.max_tokens_per_task
                        )
                    state.review, rev_usage = await self.reviewer.review_changes(**rev_kwargs)
                except Exception as exc:
                    await self._complete_agent_run(
                        state, rev_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
                    )
                    raise
                await self._complete_agent_run(
                    state,
                    rev_run,
                    "completed" if state.review.status == "approved" else "failed",
                    time.perf_counter() - t0,
                    TaskStatus.CODE_REVIEW,
                    usage=rev_usage,
                    summary=state.review.summary,
                )
                await self._persist_task_telemetry(state, {"review_results": state.review.model_dump()})

                if state.diff_summary and state.diff_summary.files_changed > 0:
                    ok, verify_msg = self.supervisor.verify_completion(
                        diff=state.diff_summary,
                        testing=state.testing,
                        security=state.security,
                        review=state.review,
                        classification=classification,
                    )
                elif no_changes_needed:
                    if classification != TaskClassification.DOCS_ONLY and state.testing and not state.testing.passed:
                        ok, verify_msg = False, f"Tests failed ({state.testing.failed_tests} failing) and could not be repaired."
                    elif state.security and (not state.security.passed or state.security.blocked):
                        ok, verify_msg = False, f"Security review blocked task: {state.security.summary}"
                    elif state.review and state.review.status == "blocked":
                        ok, verify_msg = False, f"Code review blocked task: {state.review.summary}"
                    elif state.review and state.review.status == "changes_requested":
                        ok, verify_msg = False, f"Code review requested changes: {state.review.summary}"
                    else:
                        ok, verify_msg = True, "Repository verified clean without code changes."
                else:
                    ok, verify_msg = False, "Coding agent produced zero repository changes; refusing to open an empty Pull Request."

                if not ok:
                    target_fail = TaskStatus.BLOCKED if state.review.status == "blocked" else TaskStatus.FAILED
                    task = await self.state_mgr.transition_to(task, target_fail, actor="reviewer", reason=verify_msg)
                    state.status = target_fail
                    state.error = verify_msg
                    await self._persist_task_telemetry(state)
                    return state

                if not state.diff_summary or state.diff_summary.files_changed == 0:
                    skip_note = (
                        no_change_reason
                        or state.review.summary
                        or "Repository verified cleanly with no code modifications; Pull Request skipped."
                    )
                    try:
                        await self.task_repo.add_event(
                            TaskEvent(
                                organization_id=state.organization_id,
                                task_id=state.task_id,
                                run_id=task.trace_id or state.task_id,
                                type="github.pr.skipped",
                                actor="github",
                                status=TaskStatus.COMPLETED.value,
                                metadata={"message": f"Skipped branch, commit, and Pull Request: {skip_note}"},
                            )
                        )
                    except Exception as exc:
                        logger.debug(f"PR skipped event skipped: {exc}")
                    await self._persist_task_telemetry(state, {"pr_status": "skipped"})
                    task = await self.state_mgr.transition_to(
                        task,
                        TaskStatus.COMPLETED,
                        actor="supervisor",
                        reason=f"Verified complete with zero changes; Pull Request skipped. {skip_note}",
                    )
                    state.status = TaskStatus.COMPLETED
                    return state

                # Capture verified file contents before pausing or publishing
                await self._capture_staged_changes(sandbox, state)
                await self._save_staged_artifacts(state)

                # --- Stage 7: Human Execution Approval Gate ---
                changed_paths = [f.file_path for f in state.diff_summary.files]
                needs_approval, risk_lvl, approval_reason = self.policy_engine.evaluate_execution(
                    action="create_pull_request",
                    execution_policy=state.execution_policy,
                    workspace_policy=workspace_policy,
                    changed_files=changed_paths,
                )
                approved_exec = await approval_repo.list(
                    query={"task_id": task.id, "approval_type": "execution_approval", "status": "approved"},
                    organization_id=state.organization_id,
                )
                if needs_approval and not approved_exec:
                    pending_exec = await approval_repo.list(
                        query={"task_id": task.id, "approval_type": "execution_approval", "status": "pending"},
                        organization_id=state.organization_id,
                    )
                    if not pending_exec:
                        await approval_repo.create(
                            Approval(
                                task_id=task.id,
                                organization_id=task.organization_id,
                                approval_type="execution_approval",
                                requested_by=task.user_id,
                                requested_by_agent="reviewer",
                                action="Authorize Branch, Commit & GitHub Pull Request",
                                risk_level=risk_lvl.value,
                                reason=approval_reason,
                                details={
                                    "files_changed": state.diff_summary.files_changed,
                                    "working_branch": state.working_branch,
                                    "base_branch": state.base_branch,
                                },
                                diff=diff_text[:20000],
                            )
                        )
                    task = await self.state_mgr.transition_to(
                        task,
                        TaskStatus.WAITING_FOR_APPROVAL,
                        actor="reviewer",
                        reason=approval_reason,
                        metadata={"files_changed": state.diff_summary.files_changed},
                    )
                    state.status = TaskStatus.WAITING_FOR_APPROVAL
                    state.requires_approval = True
                    state.approval_reason = approval_reason
                    return state

            else:
                # Resuming from CREATING_BRANCH after human approval
                await self._load_staged_artifacts(state)

            # --- Stage 8: Real GitHub Branch, Commit & Pull Request ---
            task, state = await self._publish_github_pr(
                task=task,
                state=state,
                target_repo=target_repo,
                gh_token=gh_token,
            )
            return state

        except asyncio.CancelledError:
            if await self._is_cancelled(task.id, task.organization_id):
                return await self._handle_cancel(task, state)
            logger.warning(f"Task {task.id} interrupted by worker shutdown or lease loss; marking pending_recovery=True.")
            try:
                await self.task_repo.update(
                    task.id,
                    {"locked_by": None, "heartbeat_at": None, "pending_recovery": True},
                    organization_id=task.organization_id,
                )
            except Exception as rel_err:
                logger.warning(f"Failed releasing lease on interrupted task {task.id}: {rel_err}")
            raise
        except SecurityBlockError as sec_exc:
            msg = redact_secrets(sec_exc.message)
            state.status = TaskStatus.BLOCKED
            state.error = msg
            try:
                await self.state_mgr.transition_to(task, TaskStatus.BLOCKED, actor="security", reason=msg)
                await self._persist_task_telemetry(state)
            except Exception:
                await self.task_repo.update(task.id, {"status": TaskStatus.BLOCKED.value, "error_message": msg})
            await self._sync_audit_terminal_state(state, TaskStatus.BLOCKED.value, msg)
            return state
        except Exception as exc:
            msg = redact_secrets(str(exc))
            logger.error(f"Task {task.id} workflow failed: {msg}", exc_info=True)
            state.status = TaskStatus.FAILED
            state.error = msg
            try:
                await self.state_mgr.transition_to(task, TaskStatus.FAILED, actor="supervisor", reason=msg)
                await self._persist_task_telemetry(state)
            except Exception:
                await self.task_repo.update(task.id, {"status": TaskStatus.FAILED.value, "error_message": msg})
            await self._sync_audit_terminal_state(state, TaskStatus.FAILED.value, msg)
            return state
        finally:
            clear_token_usage(task.id)
            try:
                await sandbox.destroy_workspace(workspace_id)
            except Exception as clean_err:
                logger.warning(f"Sandbox cleanup warning for {workspace_id}: {clean_err}")

    async def _publish_github_pr(
        self,
        *,
        task: Task,
        state: AgentTaskState,
        target_repo: Optional[Repository],
        gh_token: Optional[str],
        custom_pr_body: Optional[str] = None,
    ) -> Tuple[Task, AgentTaskState]:
        """Idempotently create branch, commit, and Pull Request on GitHub."""
        if not target_repo or not gh_token:
            err = (
                "Cannot create Pull Request: no authorized GitHub repository or token connected to this workspace."
            )
            task = await self.state_mgr.transition_to(task, TaskStatus.FAILED, actor="github", reason=err)
            state.status = TaskStatus.FAILED
            state.error = err
            return task, state

        if not state.staged_files and not state.deleted_files:
            err = "Cannot create Pull Request: no staged file changes available to commit."
            task = await self.state_mgr.transition_to(task, TaskStatus.FAILED, actor="github", reason=err)
            state.status = TaskStatus.FAILED
            state.error = err
            return task, state

        if task.status not in (
            TaskStatus.CREATING_BRANCH,
            TaskStatus.COMMITTING,
            TaskStatus.CREATING_PULL_REQUEST,
        ):
            task = await self.state_mgr.transition_to(
                task,
                TaskStatus.CREATING_BRANCH,
                actor="github",
                reason=f"Preparing task branch {state.working_branch} from {state.base_branch}.",
            )

        if task.status == TaskStatus.CREATING_BRANCH:
            task = await self.state_mgr.transition_to(
                task,
                TaskStatus.COMMITTING,
                actor="github",
                reason=f"Committing {len(state.staged_files)} modified and {len(state.deleted_files)} deleted file(s).",
            )

        repo_slug = target_repo.full_name or f"{target_repo.owner_login}/{target_repo.name}"
        if not state.commit_sha:
            commit_sha = await self.github.commit_and_push_branch(
                repo_slug=repo_slug,
                token=gh_token,
                branch_name=state.working_branch,
                base_branch=state.base_branch,
                expected_base_sha=state.base_commit,
                commit_message=f"[AegisCode] {state.title}",
                modified_or_added_files=state.staged_files,
                deleted_files=state.deleted_files,
            )
            state.commit_sha = commit_sha
            await self._persist_task_telemetry(state, {"commit_sha": commit_sha})
        else:
            commit_sha = state.commit_sha

        if task.status == TaskStatus.COMMITTING:
            task = await self.state_mgr.transition_to(
                task,
                TaskStatus.CREATING_PULL_REQUEST,
                actor="github",
                reason=f"Creating Pull Request on {repo_slug} ({state.working_branch} -> {state.base_branch}).",
            )

        pr_body = custom_pr_body or (
            f"## AegisCode Automated Pull Request\n\n"
            f"### Task: {state.title}\n"
            f"{state.description}\n\n"
            f"### Implementation Summary\n"
            f"{state.coding.summary if state.coding else (state.plan.summary if state.plan else 'Verified changes applied.')}\n\n"
            f"### Verification Evidence\n"
            f"- Commit SHA: `{commit_sha}`\n"
            f"- Tests: {'PASSED (' + str(state.testing.passed_tests) + '/' + str(state.testing.total_tests) + ')' if state.testing and state.testing.passed else ('SKIPPED (docs-only)' if not state.testing else 'FAILED')}\n"
            f"- Security Audit: {'PASSED' if state.security and state.security.passed else 'N/A'}\n"
            f"- Peer Review: {state.review.status.upper() if state.review else 'N/A'}\n"
        )
        pr_repo = BaseRepository(PullRequest, "pull_requests")
        existing_prs = await pr_repo.list(
            query={"task_id": task.id, "organization_id": state.organization_id},
            limit=5,
        )
        if state.pull_request_url and state.pull_request_number:
            pass
        elif existing_prs and existing_prs[0].html_url and (existing_prs[0].pr_number or existing_prs[0].github_pr_number):
            state.pull_request_url = existing_prs[0].html_url
            state.pull_request_number = existing_prs[0].pr_number or existing_prs[0].github_pr_number
        else:
            pr_result = await self.github.create_pull_request_with_token(
                repo_slug=repo_slug,
                token=gh_token,
                title=f"[AegisCode] {state.title}",
                body=pr_body,
                head_branch=state.working_branch,
                base_branch=state.base_branch,
            )
            state.pull_request_url = pr_result["html_url"]
            state.pull_request_number = pr_result["number"]
            await self._persist_task_telemetry(
                state,
                {
                    "pull_request_url": state.pull_request_url,
                    "pull_request_number": state.pull_request_number,
                    "pr_status": "open",
                    "commit_sha": commit_sha,
                },
            )

        if not existing_prs:
            await pr_repo.create(
                PullRequest(
                    organization_id=state.organization_id,
                    task_id=task.id,
                    repository_id=target_repo.id,
                    repository_full_name=repo_slug,
                    head_branch=state.working_branch,
                    branch=state.working_branch,
                    base_branch=state.base_branch,
                    commit_sha=commit_sha,
                    pr_number=state.pull_request_number,
                    github_pr_number=state.pull_request_number,
                    title=f"[AegisCode] {state.title}",
                    body=pr_body,
                    html_url=state.pull_request_url,
                    github_pr_url=state.pull_request_url,
                    state="open",
                    status="open",
                    files_changed=[f.file_path for f in (state.diff_summary.files if state.diff_summary else [])],
                )
            )

        await self._persist_task_telemetry(
            state,
            {
                "pull_request_url": state.pull_request_url,
                "pull_request_number": state.pull_request_number,
                "pr_status": "open",
                "commit_sha": commit_sha,
            },
        )

        task = await self.state_mgr.transition_to(
            task,
            TaskStatus.COMPLETED,
            actor="supervisor",
            reason=f"Pull Request #{state.pull_request_number} verified and opened.",
            metadata={"pr_url": state.pull_request_url, "commit_sha": commit_sha},
        )
        state.status = TaskStatus.COMPLETED
        return task, state

    async def _sync_audit_terminal_state(self, state: AgentTaskState, status_val: str, message: Optional[str] = None) -> None:
        if not state.audit_id:
            return
        try:
            from database.repositories.repo_audit_repository import RepositoryAuditRepository

            updates: Dict[str, Any] = {"status": status_val}
            if message:
                updates["error_message"] = redact_secrets(message)[:800]
            await RepositoryAuditRepository().update(
                state.audit_id,
                updates,
                organization_id=state.organization_id,
            )
        except Exception as exc:
            logger.debug(f"Audit terminal state sync skipped: {exc}")

    async def _handle_cancel(self, task: Task, state: AgentTaskState) -> AgentTaskState:
        state.status = TaskStatus.CANCELLED
        try:
            await self.state_mgr.cancel_task(task, reason="Cancelled by developer")
        except Exception:
            pass
        await self._sync_audit_terminal_state(state, TaskStatus.CANCELLED.value, "Cancelled by developer")
        return state
