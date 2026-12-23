"""Task, TaskStep, TaskEvent, AgentRun, ToolCall, and UsageRecord models."""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import Field
from database.models.base import MongoBaseModel
from packages.contracts.models import (
    DiffSummary,
    ResearchResult,
    ReviewResult,
    SecurityResult,
    TaskPlan,
    TestingResult,
)
from packages.shared.constants import AgentRole, TaskStatus


class Task(MongoBaseModel):
    organization_id: str
    user_id: str
    repository_id: str
    repository_full_name: Optional[str] = None
    title: str
    description: str
    status: TaskStatus = TaskStatus.CREATED
    branch: Optional[str] = None
    target_branch: str = "main"
    acceptance_criteria: List[str] = Field(default_factory=list)
    constraints: List[str] = Field(default_factory=list)
    execution_policy: str = "standard"
    task_type: str = "engineering_task"
    audit_mode: Optional[str] = None
    audit_id: Optional[str] = None
    audit_scope: Optional[str] = None
    task_classification: Optional[str] = None
    selected_agents: List[str] = Field(default_factory=list)
    plan: Optional[TaskPlan] = None
    research: Optional[ResearchResult] = None
    diff: Optional[DiffSummary] = None
    test_results: Optional[TestingResult] = None
    security_results: Optional[SecurityResult] = None
    review_results: Optional[ReviewResult] = None
    pull_request_url: Optional[str] = None
    pull_request_number: Optional[int] = None
    pr_status: Optional[str] = None
    merged_at: Optional[datetime] = None
    working_branch: Optional[str] = None
    base_commit: Optional[str] = None
    commit_sha: Optional[str] = None
    trace_id: Optional[str] = None
    error_message: Optional[str] = None
    failure_reason: Optional[str] = None
    retry_count: int = 0
    recovery_count: int = 0
    pending_recovery: bool = False
    effective_agent_configs: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    tokens_consumed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    locked_by: Optional[str] = None
    locked_at: Optional[datetime] = None
    heartbeat_at: Optional[datetime] = None
    idempotency_key: Optional[str] = None


class TaskStep(MongoBaseModel):
    organization_id: str
    task_id: str
    step_number: int
    name: str
    agent: AgentRole
    status: str = "pending"
    input_data: Dict[str, Any] = Field(default_factory=dict)
    output_data: Dict[str, Any] = Field(default_factory=dict)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    duration_seconds: Optional[float] = None


class TaskEvent(MongoBaseModel):
    organization_id: Optional[str] = None
    task_id: str
    run_id: str
    type: str
    actor: str
    status: str
    metadata: Dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AgentRun(MongoBaseModel):
    organization_id: str
    task_id: str
    agent: AgentRole
    status: str  # running | completed | failed | skipped
    prompt_version: str = "v2"
    provider: str = ""
    model_name: str = ""
    runtime: str = ""
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    timeout_seconds: Optional[int] = None
    config_source: str = "default"
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    duration_seconds: float = 0.0
    summary: Optional[str] = None
    error: Optional[str] = None


class ToolCall(MongoBaseModel):
    organization_id: str
    task_id: str
    run_id: str
    agent: AgentRole
    tool_name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    duration_seconds: float = 0.0
    risk_level: str = "LOW"


class UsageRecord(MongoBaseModel):
    organization_id: str
    user_id: str
    task_id: str
    agent: str
    provider: str
    model_name: str
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
