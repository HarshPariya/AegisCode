"""Repositories for agent runs, tool calls, steps, usage records, policies, configs, and security tokens."""
from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional
from database.models.base import utc_now
from database.models.governance import (
    AgentConfig,
    RevokedToken,
    WebhookDelivery,
    WorkspacePolicy,
)
from database.models.task import AgentRun, TaskStep, ToolCall, UsageRecord
from database.repositories.base import BaseRepository
from packages.config.settings import get_settings
from packages.shared.constants import AgentRole
from packages.shared.errors import ValidationError

MANDATORY_AGENT_ROLES = frozenset({
    AgentRole.SUPERVISOR.value,
    AgentRole.CODER.value,
    AgentRole.SECURITY.value,
    AgentRole.REVIEWER.value,
})


class AgentRunRepository(BaseRepository[AgentRun]):
    def __init__(self):
        super().__init__(AgentRun, "agent_runs")

    async def list_by_task(self, task_id: str, organization_id: str, limit: int = 100) -> list[AgentRun]:
        return await self.list(
            query={"task_id": task_id, "organization_id": organization_id},
            sort_field="created_at",
            sort_direction=1,
            limit=limit,
        )

    async def list_by_org(self, organization_id: str, limit: int = 200) -> list[AgentRun]:
        return await self.list(
            query={"organization_id": organization_id},
            sort_field="created_at",
            sort_direction=-1,
            limit=limit,
        )


class ToolCallRepository(BaseRepository[ToolCall]):
    def __init__(self):
        super().__init__(ToolCall, "tool_calls")

    async def list_by_task(self, task_id: str, organization_id: str, limit: int = 200) -> list[ToolCall]:
        return await self.list(
            query={"task_id": task_id, "organization_id": organization_id},
            sort_field="created_at",
            sort_direction=1,
            limit=limit,
        )


class TaskStepRepository(BaseRepository[TaskStep]):
    def __init__(self):
        super().__init__(TaskStep, "task_steps")

    async def list_by_task(self, task_id: str, organization_id: str, limit: int = 100) -> list[TaskStep]:
        return await self.list(
            query={"task_id": task_id, "organization_id": organization_id},
            sort_field="step_number",
            sort_direction=1,
            limit=limit,
        )


class UsageRecordRepository(BaseRepository[UsageRecord]):
    def __init__(self):
        super().__init__(UsageRecord, "usage_records")

    async def list_by_org(self, organization_id: str, limit: int = 500) -> list[UsageRecord]:
        return await self.list(
            query={"organization_id": organization_id},
            sort_field="created_at",
            sort_direction=-1,
            limit=limit,
        )


class WorkspacePolicyRepository(BaseRepository[WorkspacePolicy]):
    def __init__(self):
        super().__init__(WorkspacePolicy, "workspace_policies")

    async def get_or_create_default(self, organization_id: str) -> WorkspacePolicy:
        col = await self._col()
        doc = await col.find_one({"organization_id": organization_id})
        if doc:
            return self._to_model(doc)

        settings = get_settings()
        policy = WorkspacePolicy(
            organization_id=organization_id,
            require_plan_approval_for_high_risk=True,
            require_approval_for_commits=settings.REQUIRE_APPROVAL_FOR_COMMITS,
            require_approval_for_pull_requests=settings.REQUIRE_APPROVAL_FOR_PULL_REQUESTS,
            require_approval_for_commands=settings.REQUIRE_APPROVAL_FOR_COMMANDS,
            require_approval_for_auth_or_security=True,
            require_approval_for_schema_or_infra=True,
            max_repair_attempts=settings.MAX_REPAIR_ATTEMPTS,
            max_tokens_per_task=settings.MODEL_MAX_TOKENS_PER_TASK,
            enforce_sandbox_isolation=True,
            allow_sandbox_network=settings.SANDBOX_ALLOW_NETWORK,
        )
        return await self.create(policy)

    async def update_policy(self, organization_id: str, updates: dict) -> WorkspacePolicy:
        existing = await self.get_or_create_default(organization_id)
        col = await self._col()
        clean = {k: v for k, v in updates.items() if v is not None}
        # Never allow turning off sandbox isolation via API
        clean["enforce_sandbox_isolation"] = True
        clean["updated_at"] = utc_now()
        await col.update_one({"organization_id": organization_id}, {"$set": clean})
        doc = await col.find_one({"organization_id": organization_id})
        return self._to_model(doc) if doc else existing


class AgentConfigRepository(BaseRepository[AgentConfig]):
    def __init__(self):
        super().__init__(AgentConfig, "agent_configs")

    async def list_or_seed_for_org(self, organization_id: str) -> list[AgentConfig]:
        existing = await self.list(
            query={"organization_id": organization_id},
            sort_field="created_at",
            sort_direction=1,
            limit=50,
        )
        existing_roles = {cfg.role for cfg in existing}
        settings = get_settings()
        default_tools = {
            AgentRole.SUPERVISOR.value: ["classify_task", "allocate_budget", "route_agents", "verify_completion"],
            AgentRole.RESEARCHER.value: ["workspace.list_files", "workspace.read_file", "workspace.search"],
            AgentRole.PLANNER.value: ["workspace.read_file", "workspace.list_files", "generate_plan"],
            AgentRole.CODER.value: ["workspace.read_file", "workspace.write_file", "workspace.list_files", "workspace.search"],
            AgentRole.TESTER.value: ["terminal.run_tests", "workspace.read_file", "workspace.write_file"],
            AgentRole.REPAIR.value: ["workspace.read_file", "workspace.write_file", "terminal.run_tests"],
            AgentRole.SECURITY.value: ["scan_secrets", "scan_prompt_injection", "audit_diff", "ssrf_check"],
            AgentRole.REVIEWER.value: ["inspect_diff", "verify_acceptance_criteria", "sign_off"],
        }
        created_any = False
        for role in AgentRole:
            if role.value not in existing_roles:
                default_timeout = (
                    settings.CODER_RUNTIME_TIMEOUT
                    if role == AgentRole.CODER
                    else settings.MODEL_TIMEOUT_SECONDS
                )
                cfg = AgentConfig(
                    organization_id=organization_id,
                    role=role.value,
                    enabled=True,
                    model_provider=settings.MODEL_PROVIDER,
                    model_name=settings.MODEL_NAME,
                    temperature=settings.MODEL_TEMPERATURE,
                    max_tokens=settings.MODEL_MAX_TOKENS,
                    timeout_seconds=default_timeout,
                    allowed_tools=default_tools.get(role.value, []),
                )
                await self.create(cfg)
                created_any = True
        if created_any:
            existing = await self.list(
                query={"organization_id": organization_id},
                sort_field="created_at",
                sort_direction=1,
                limit=50,
            )
        return existing

    async def update_agent_config(self, organization_id: str, role: str, updates: dict) -> Optional[AgentConfig]:
        await self.list_or_seed_for_org(organization_id)
        col = await self._col()
        clean = {k: v for k, v in updates.items() if v is not None}
        if role in MANDATORY_AGENT_ROLES and clean.get("enabled") is False:
            raise ValidationError(
                f"Agent '{role}' is a mandatory safety/verification policy gate and cannot be disabled."
            )
        clean["updated_at"] = utc_now()
        await col.update_one({"organization_id": organization_id, "role": role}, {"$set": clean})
        doc = await col.find_one({"organization_id": organization_id, "role": role})
        return self._to_model(doc) if doc else None


class RevokedTokenRepository(BaseRepository[RevokedToken]):
    def __init__(self):
        super().__init__(RevokedToken, "revoked_tokens")

    async def revoke(self, jti: str, user_id: str, expires_at: datetime) -> None:
        col = await self._col()
        doc = RevokedToken(jti=jti, user_id=user_id, expires_at=expires_at).model_dump()
        doc["_id"] = doc["id"]
        await col.update_one({"jti": jti}, {"$setOnInsert": doc}, upsert=True)

    async def is_revoked(self, jti: str) -> bool:
        if not jti:
            return False
        col = await self._col()
        doc = await col.find_one({"jti": jti})
        return doc is not None


class WebhookDeliveryRepository(BaseRepository[WebhookDelivery]):
    def __init__(self):
        super().__init__(WebhookDelivery, "webhook_deliveries")

    async def record_if_new(self, delivery_id: str, event_type: str) -> bool:
        """Atomically record a GitHub delivery ID; returns False on replay."""
        if not delivery_id:
            return True
        col = await self._col()
        existing = await col.find_one({"delivery_id": delivery_id})
        if existing:
            return False
        doc = WebhookDelivery(
            delivery_id=delivery_id,
            event_type=event_type,
            received_at=datetime.now(timezone.utc),
        ).model_dump()
        doc["_id"] = doc["id"]
        try:
            await col.insert_one(doc)
            return True
        except Exception:
            return False
