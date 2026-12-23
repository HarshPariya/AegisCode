"""Governance, agent configuration, token revocation, and webhook replay protection models."""
from datetime import datetime, timezone
from typing import List, Optional
from pydantic import Field
from database.models.base import MongoBaseModel


class WorkspacePolicy(MongoBaseModel):
    organization_id: str
    require_plan_approval_for_high_risk: bool = True
    require_approval_for_commits: bool = True
    require_approval_for_pull_requests: bool = True
    require_approval_for_commands: bool = True
    require_approval_for_auth_or_security: bool = True
    require_approval_for_schema_or_infra: bool = True
    max_repair_attempts: int = 3
    max_tokens_per_task: int = 100000
    enforce_sandbox_isolation: bool = True
    allow_sandbox_network: bool = False


class AgentConfig(MongoBaseModel):
    organization_id: str
    role: str
    enabled: bool = True
    model_provider: Optional[str] = None
    model_name: Optional[str] = None
    temperature: float = 0.0
    max_tokens: int = 4096
    timeout_seconds: int = 120
    allowed_tools: List[str] = Field(default_factory=list)


class RevokedToken(MongoBaseModel):
    jti: str
    user_id: str
    expires_at: datetime
    revoked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class WebhookDelivery(MongoBaseModel):
    delivery_id: str
    event_type: str
    received_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
