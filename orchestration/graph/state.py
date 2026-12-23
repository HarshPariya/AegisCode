"""Typed workflow state model for AegisCode agent orchestration."""
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from packages.contracts.models import (
    CodingResult,
    DiffSummary,
    ResearchResult,
    ReviewResult,
    SecurityResult,
    SupervisorDecision,
    TaskPlan,
    TestingResult,
)
from packages.shared.constants import TaskStatus


class AgentTaskState(BaseModel):
    task_id: str
    organization_id: str
    user_id: str
    repository_id: str
    repository_full_name: str = ""
    title: str
    description: str
    acceptance_criteria: List[str] = Field(default_factory=list)
    constraints: List[str] = Field(default_factory=list)
    execution_policy: str = "standard"
    task_type: str = "engineering_task"
    audit_mode: Optional[str] = None
    audit_id: Optional[str] = None
    audit_scope: Optional[str] = None
    archive_manifest: List[Dict[str, Any]] = Field(default_factory=list)
    blocked_sensitive_files: List[str] = Field(default_factory=list)

    # Workspace & Git
    workspace_id: str = ""
    base_branch: str = "main"
    base_commit: Optional[str] = None
    working_branch: str = "aegiscode/task"
    commit_sha: Optional[str] = None

    # Staged file snapshot for resume after human approval
    staged_files: Dict[str, str] = Field(default_factory=dict)
    deleted_files: List[str] = Field(default_factory=list)

    # Step Checkpoints & Results
    supervisor_decision: Optional[SupervisorDecision] = None
    plan: Optional[TaskPlan] = None
    research: Optional[ResearchResult] = None
    coding: Optional[CodingResult] = None
    testing: Optional[TestingResult] = None
    security: Optional[SecurityResult] = None
    review: Optional[ReviewResult] = None
    diff_summary: Optional[DiffSummary] = None

    # Bounded Repair & Real Token Telemetry
    repair_count: int = 0
    max_repairs: int = 3
    repair_context: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    tokens_consumed: int = 0
    estimated_cost_usd: float = 0.0

    # Status & PR output
    status: TaskStatus = TaskStatus.CREATED
    requires_approval: bool = False
    approval_reason: Optional[str] = None
    pull_request_url: Optional[str] = None
    pull_request_number: Optional[int] = None
    error: Optional[str] = None
