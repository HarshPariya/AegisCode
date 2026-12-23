"""Durable MongoDB models for Full Repository Health Audit & Autonomous Root-Cause Repair."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import Field

from database.models.base import MongoBaseModel, utc_now
from packages.contracts.models import (
    AuditCheckRecord,
    AuditInventorySummary,
    DiffSummary,
    PlanStep,
)


class RepositoryAudit(MongoBaseModel):
    organization_id: str
    workspace_id: str
    user_id: str
    task_id: str
    repository_id: str
    repository_full_name: str = ""
    branch: str = "main"
    base_commit: Optional[str] = None
    audit_mode: Literal["audit_only", "audit_and_fix"] = "audit_only"
    scope: str = "full_repository"
    status: str = "QUEUED"
    inventory: Optional[AuditInventorySummary] = None
    checks: List[AuditCheckRecord] = Field(default_factory=list)
    selected_agents: List[str] = Field(default_factory=list)
    agent_runs_count: int = 0
    tool_calls_count: int = 0
    final_diff: Optional[DiffSummary] = None
    approval_ids: List[str] = Field(default_factory=list)
    pull_request_url: Optional[str] = None
    pull_request_number: Optional[int] = None
    commit_sha: Optional[str] = None
    error_message: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class RepositoryAuditFile(MongoBaseModel):
    organization_id: str
    audit_id: str
    task_id: str
    repository_id: str
    file_path: str
    category: str = "source"
    ecosystem: str = "general"
    size_bytes: int = 0
    line_count: Optional[int] = None
    inspection_status: Literal["inspected", "static_only", "excluded", "unreadable"] = "inspected"
    exclusion_reason: Optional[str] = None
    unreadable_reason: Optional[str] = None
    priority_score: int = 0
    imports: List[str] = Field(default_factory=list)
    imported_by_count: int = 0
    contains_sensitive_warning: bool = False


class AuditFinding(MongoBaseModel):
    organization_id: str
    audit_id: str
    task_id: str
    finding_id: str
    root_cause_id: Optional[str] = None
    severity: Literal["Critical", "High", "Medium", "Low", "Informational"] = "Medium"
    nature: Literal[
        "confirmed_defect",
        "potential_risk",
        "code_quality_recommendation",
        "unverified_suspicion",
    ] = "confirmed_defect"
    category: str = "bug"
    title: str
    affected_file: str
    line_or_symbol: Optional[str] = None
    observed_behavior: str
    expected_behavior: str
    reproduction_evidence: str = ""
    root_cause: str = ""
    related_dependencies_or_call_sites: List[str] = Field(default_factory=list)
    user_impact: str = ""
    confidence_level: float = 0.85
    recommended_fix: str = ""
    tests_needed: List[str] = Field(default_factory=list)
    status: str = "open"
    source: str = "deterministic_check"


class RootCause(MongoBaseModel):
    organization_id: str
    audit_id: str
    task_id: str
    root_cause_id: str
    title: str
    severity: Literal["Critical", "High", "Medium", "Low", "Informational"] = "Medium"
    root_cause_explanation: str
    primary_file: str
    primary_symbol_or_line: Optional[str] = None
    affected_files: List[str] = Field(default_factory=list)
    call_sites: List[str] = Field(default_factory=list)
    finding_ids: List[str] = Field(default_factory=list)
    symptom_count: int = 1
    recommended_fix: str = ""
    regression_tests_needed: List[str] = Field(default_factory=list)
    requires_human_approval: bool = False
    priority_rank: int = 1
    status: str = "identified"


class RepairPlan(MongoBaseModel):
    organization_id: str
    audit_id: str
    task_id: str
    goal: str
    summary: str
    prioritized_root_cause_ids: List[str] = Field(default_factory=list)
    steps: List[PlanStep] = Field(default_factory=list)
    impacted_files: List[str] = Field(default_factory=list)
    regression_tests: List[str] = Field(default_factory=list)
    requires_human_approval: bool = False
    approval_reasons: List[str] = Field(default_factory=list)
    requires_code_changes: bool = False
    no_change_reason: Optional[str] = None
    approved_by: Optional[str] = None
    approved_at: Optional[datetime] = None
    status: str = "draft"


class RepairExecution(MongoBaseModel):
    organization_id: str
    audit_id: str
    task_id: str
    root_cause_ids: List[str] = Field(default_factory=list)
    attempt_number: int = 1
    agent: str = "coder"
    runtime_used: str = ""
    provider_used: str = ""
    model_used: str = ""
    modified_files: List[str] = Field(default_factory=list)
    diff_summary: Optional[DiffSummary] = None
    commands_executed: List[str] = Field(default_factory=list)
    pre_repair_failure_evidence: str = ""
    post_repair_output: str = ""
    status: str = "succeeded"
    summary: str = ""
    error: Optional[str] = None
    executed_at: datetime = Field(default_factory=utc_now)


class VerificationResult(MongoBaseModel):
    organization_id: str
    audit_id: str
    task_id: str
    phase: Literal["baseline_audit", "targeted_repair", "final_regression"] = "baseline_audit"
    repair_execution_id: Optional[str] = None
    overall_status: Literal["PASSED", "FAILED", "BLOCKED", "NOT_TESTED"] = "PASSED"
    passed: bool = False
    total_tests: int = 0
    passed_tests: int = 0
    failed_tests: int = 0
    skipped_tests: int = 0
    lint_passed: Optional[bool] = None
    typecheck_passed: Optional[bool] = None
    checks: List[AuditCheckRecord] = Field(default_factory=list)
    language_results: Dict[str, Any] = Field(default_factory=dict)
    commands_run: List[str] = Field(default_factory=list)
    raw_output: str = ""
    diff_inspected: bool = False
    remaining_failures: List[str] = Field(default_factory=list)


class AuditSummary(MongoBaseModel):
    organization_id: str
    audit_id: str
    task_id: str
    repository_id: str
    repository_full_name: str = ""
    branch: str = "main"
    base_commit: Optional[str] = None
    audit_mode: Literal["audit_only", "audit_and_fix"] = "audit_only"
    scope: str = "full_repository"
    headline: str = ""
    clean_within_scope: bool = False
    scope_and_limitations: List[str] = Field(default_factory=list)
    total_findings: int = 0
    confirmed_defects_count: int = 0
    findings_by_severity: Dict[str, int] = Field(default_factory=dict)
    root_causes_count: int = 0
    inventory_summary: Optional[AuditInventorySummary] = None
    checks_executed_count: int = 0
    checks_passed_count: int = 0
    checks_failed_count: int = 0
    checks_blocked_count: int = 0
    checks_not_tested_count: int = 0
    security_findings_count: int = 0
    dependency_findings_count: int = 0
    configuration_findings_count: int = 0
    repairs_attempted: int = 0
    repairs_succeeded: int = 0
    remaining_failures_count: int = 0
    pull_request_url: Optional[str] = None
    commit_sha: Optional[str] = None
    markdown_report: str = ""
