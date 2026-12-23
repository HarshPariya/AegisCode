"""Strongly typed Pydantic contracts for API and Agent boundaries."""
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator
from packages.shared.constants import (
    AgentRole,
    RiskLevel,
    TaskClassification,
    TaskStatus,
)


class SupervisorDecision(BaseModel):
    feasible: bool = True
    infeasibility_reason: Optional[str] = None
    classification: TaskClassification = TaskClassification.NEW_FEATURE
    complexity: str = "medium"  # low | medium | high
    risk_level: RiskLevel = RiskLevel.MEDIUM
    selected_agents: List[AgentRole] = Field(
        default_factory=lambda: [
            AgentRole.RESEARCHER,
            AgentRole.PLANNER,
            AgentRole.CODER,
            AgentRole.TESTER,
            AgentRole.SECURITY,
            AgentRole.REVIEWER,
        ]
    )
    requires_plan_approval: bool = False
    requires_execution_approval: bool = True
    token_budget: int = 100000
    timeout_seconds: int = 1200
    rationale: str = ""


class PlanStep(BaseModel):
    step_number: int
    title: str
    description: str
    assigned_agent: AgentRole
    target_files: List[str] = Field(default_factory=list)
    status: str = "pending"  # pending | running | completed | failed | skipped


class TaskPlan(BaseModel):
    goal: str
    summary: str
    steps: List[PlanStep] = Field(default_factory=list)
    impacted_files: List[str] = Field(default_factory=list)
    acceptance_criteria: List[str] = Field(default_factory=list)
    required_tests: List[str] = Field(default_factory=list)
    compatibility_risks: List[str] = Field(default_factory=list)
    estimated_complexity: str = "medium"  # low | medium | high
    task_classification: str = TaskClassification.NEW_FEATURE.value
    selected_agents: List[str] = Field(default_factory=list)
    requires_plan_approval: bool = False
    requires_code_changes: bool = True
    no_change_reason: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TaskCreateRequest(BaseModel):
    repository_id: str
    title: str
    description: str
    branch: Optional[str] = None
    acceptance_criteria: List[str] = Field(default_factory=list)
    constraints: List[str] = Field(default_factory=list)
    execution_policy: Literal["standard", "strict", "auto_approve_low_risk"] = "standard"
    task_type: Literal["engineering_task", "full_repository_health_audit"] = "engineering_task"
    audit_mode: Optional[Literal["audit_only", "audit_and_fix"]] = None
    audit_scope: Optional[str] = None
    idempotency_key: Optional[str] = None


class AuditCheckRecord(BaseModel):
    check_id: str
    category: str
    ecosystem: str = "general"
    command: Optional[str] = None
    status: Literal["PASSED", "FAILED", "BLOCKED", "NOT_TESTED"]
    exit_code: Optional[int] = None
    duration_seconds: float = 0.0
    passed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    summary: str = ""
    reason: Optional[str] = None
    stdout_excerpt: str = ""
    stderr_excerpt: str = ""


class EcosystemInventory(BaseModel):
    ecosystem: str
    files_count: int = 0
    inspected_files_count: int = 0
    manifests: List[str] = Field(default_factory=list)
    lockfiles: List[str] = Field(default_factory=list)
    test_files: List[str] = Field(default_factory=list)
    discovered_test_commands: List[str] = Field(default_factory=list)
    discovered_lint_commands: List[str] = Field(default_factory=list)
    discovered_typecheck_commands: List[str] = Field(default_factory=list)
    discovered_build_commands: List[str] = Field(default_factory=list)
    checks_executed: List[str] = Field(default_factory=list)
    checks_passed: List[str] = Field(default_factory=list)
    checks_failed: List[str] = Field(default_factory=list)
    checks_blocked: List[str] = Field(default_factory=list)
    checks_not_tested: List[str] = Field(default_factory=list)


class AuditInventorySummary(BaseModel):
    total_tracked_files: int = 0
    source_files_discovered: int = 0
    config_files_discovered: int = 0
    test_files_discovered: int = 0
    inspectable_files_count: int = 0
    files_actually_inspected: int = 0
    files_excluded: int = 0
    files_unreadable: int = 0
    exclusion_reasons: Dict[str, int] = Field(default_factory=dict)
    content_analysis_coverage_pct: float = 0.0
    tracked_file_coverage_pct: float = 0.0
    languages: List[str] = Field(default_factory=list)
    frameworks: List[str] = Field(default_factory=list)
    runtimes: List[str] = Field(default_factory=list)
    dependency_managers: List[str] = Field(default_factory=list)
    test_frameworks: List[str] = Field(default_factory=list)
    build_commands: List[str] = Field(default_factory=list)
    lint_commands: List[str] = Field(default_factory=list)
    typecheck_commands: List[str] = Field(default_factory=list)
    test_commands: List[str] = Field(default_factory=list)
    ci_commands: List[str] = Field(default_factory=list)
    database_technologies: List[str] = Field(default_factory=list)
    external_integrations: List[str] = Field(default_factory=list)
    ecosystems: Dict[str, EcosystemInventory] = Field(default_factory=dict)
    category_counts: Dict[str, int] = Field(default_factory=dict)
    bounded_context_truncated: bool = False
    inspection_notes: List[str] = Field(default_factory=list)


class AuditFindingItem(BaseModel):
    finding_id: str
    root_cause_id: Optional[str] = None
    severity: Literal["Critical", "High", "Medium", "Low", "Informational"]
    nature: Literal[
        "confirmed_defect",
        "potential_risk",
        "code_quality_recommendation",
        "unverified_suspicion",
    ]
    category: str
    title: str
    affected_file: str
    line_or_symbol: Optional[str] = None
    observed_behavior: str
    expected_behavior: str
    reproduction_evidence: str
    root_cause: str
    related_dependencies_or_call_sites: List[str] = Field(default_factory=list)
    user_impact: str
    confidence_level: float = 0.85
    recommended_fix: str
    tests_needed: List[str] = Field(default_factory=list)
    status: str = "open"
    source: str = "deterministic_check"


class RootCauseGroup(BaseModel):
    root_cause_id: str
    title: str
    severity: Literal["Critical", "High", "Medium", "Low", "Informational"]
    root_cause_explanation: str
    primary_file: str
    primary_symbol_or_line: Optional[str] = None
    affected_files: List[str] = Field(default_factory=list)
    call_sites: List[str] = Field(default_factory=list)
    finding_ids: List[str] = Field(default_factory=list)
    symptom_count: int = 1
    recommended_fix: str
    regression_tests_needed: List[str] = Field(default_factory=list)
    requires_human_approval: bool = False
    priority_rank: int = 1
    status: str = "identified"


class AuditCreateRequest(BaseModel):
    repository_id: str
    branch: Optional[str] = None
    audit_mode: Literal["audit_only", "audit_and_fix"] = "audit_only"
    audit_scope: Optional[str] = "full_repository"
    title: Optional[str] = None
    description: Optional[str] = None
    acceptance_criteria: List[str] = Field(default_factory=list)
    constraints: List[str] = Field(default_factory=list)
    execution_policy: Literal["standard", "strict", "auto_approve_low_risk"] = "standard"
    idempotency_key: Optional[str] = None


class FileDiff(BaseModel):
    file_path: str
    status: str  # modified | added | deleted
    additions: int = 0
    deletions: int = 0
    patch: str = ""


class DiffSummary(BaseModel):
    files_changed: int = 0
    total_additions: int = 0
    total_deletions: int = 0
    files: List[FileDiff] = Field(default_factory=list)


class ResearchResult(BaseModel):
    summary: str
    suspected_root_cause: str = ""
    languages: List[str] = Field(default_factory=list)
    frameworks: List[str] = Field(default_factory=list)
    dependencies: List[str] = Field(default_factory=list)
    discovered_test_commands: List[str] = Field(default_factory=list)
    relevant_files: List[str] = Field(default_factory=list)
    related_tests: List[str] = Field(default_factory=list)
    code_paths: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    prompt_injection_warnings: List[str] = Field(default_factory=list)
    confidence: float = 0.8


class CodingResult(BaseModel):
    summary: str = "Code modifications completed."
    modified_files: List[str] = Field(default_factory=list)
    diff_summary: DiffSummary = Field(default_factory=DiffSummary)
    commands_executed: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    no_changes_needed: bool = False
    runtime_used: str = "openhands"
    provider_used: str = ""
    model_used: str = ""
    input_tokens: int = 0
    output_tokens: int = 0

    @field_validator("diff_summary", mode="before")
    @classmethod
    def validate_diff_summary(cls, v):
        if v is None:
            return DiffSummary()
        return v

    @field_validator("modified_files", "warnings", "commands_executed", mode="before")
    @classmethod
    def validate_lists(cls, v):
        if v is None:
            return []
        return v


class RevisedCodeFile(BaseModel):
    file_path: str
    content: str
    summary: str


class TestCaseResult(BaseModel):
    __test__ = False
    name: str
    status: str  # passed | failed | error | skipped
    duration_seconds: float = 0.0
    failure_message: Optional[str] = None


class TestingResult(BaseModel):
    __test__ = False
    passed: bool
    overall_status: str = "PASSED"  # PASSED | FAILED | BLOCKED | NOT_TESTED
    total_tests: int = 0
    passed_tests: int = 0
    failed_tests: int = 0
    skipped_tests: int = 0
    commands_run: List[str] = Field(default_factory=list)
    discovered_test_files: List[str] = Field(default_factory=list)
    lint_passed: Optional[bool] = None
    typecheck_passed: Optional[bool] = None
    tests_added: List[str] = Field(default_factory=list)
    test_cases: List[TestCaseResult] = Field(default_factory=list)
    checks: List[AuditCheckRecord] = Field(default_factory=list)
    language_results: Dict[str, Any] = Field(default_factory=dict)
    raw_output: str = ""
    repair_needed: bool = False
    repair_analysis: Optional[str] = None


class RepairResult(BaseModel):
    fixed: bool = False
    attempt_number: int = 1
    root_cause: str = ""
    modified_files: List[str] = Field(default_factory=list)
    diff_summary: DiffSummary = Field(default_factory=DiffSummary)
    testing_result: Optional[TestingResult] = None
    escalated: bool = False
    escalation_reason: Optional[str] = None


class SecurityFinding(BaseModel):
    severity: RiskLevel
    category: str
    description: str
    location: Optional[str] = None
    remediation: Optional[str] = None


class SecurityResult(BaseModel):
    passed: bool
    risk_level: RiskLevel
    findings: List[SecurityFinding] = Field(default_factory=list)
    summary: str
    secrets_detected: bool = False
    prompt_injection_detected: bool = False
    blocked: bool = False


class ReviewFinding(BaseModel):
    severity: str  # info | warning | blocker
    category: str
    comment: str
    file_path: Optional[str] = None
    line: Optional[int] = None


class ReviewResult(BaseModel):
    status: str  # approved | changes_requested | blocked
    summary: str
    findings: List[ReviewFinding] = Field(default_factory=list)
    acceptance_criteria_met: bool = True
    unrelated_changes_detected: bool = False


class ApprovalRequestModel(BaseModel):
    approval_id: str
    task_id: str
    approval_type: str = "execution_approval"  # plan_approval | execution_approval
    action: str
    reason: str
    risk_level: RiskLevel
    details: Dict[str, Any] = Field(default_factory=dict)
    status: str = "pending"  # pending | approved | rejected
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ApprovalDecisionModel(BaseModel):
    decision: str  # approve | reject
    reviewer_notes: Optional[str] = None


class TaskEventPayload(BaseModel):
    event_id: str
    organization_id: Optional[str] = None
    task_id: str
    run_id: str
    type: str
    actor: str
    status: str
    metadata: Dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AgentRunResponse(BaseModel):
    id: str
    task_id: str
    agent: str
    status: str
    model_name: str
    provider: str = ""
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
    created_at: datetime


class TaskResponse(BaseModel):
    id: str
    organization_id: str
    repository_id: str
    repository_full_name: Optional[str] = None
    title: str
    description: str
    status: TaskStatus
    branch: Optional[str] = None
    target_branch: str = "main"
    working_branch: Optional[str] = None
    base_commit: Optional[str] = None
    commit_sha: Optional[str] = None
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
    error_message: Optional[str] = None
    failure_reason: Optional[str] = None
    retry_count: int = 0
    recovery_count: int = 0
    effective_agent_configs: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    tokens_consumed: int = 0
    estimated_cost_usd: float = 0.0
    user_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class WorkspacePolicyModel(BaseModel):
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


class AgentConfigUpdateModel(BaseModel):
    enabled: Optional[bool] = None
    model_provider: Optional[str] = None
    model_name: Optional[str] = None
    temperature: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    max_tokens: Optional[int] = Field(default=None, ge=256, le=32768)
    timeout_seconds: Optional[int] = Field(default=None, ge=15, le=900)
