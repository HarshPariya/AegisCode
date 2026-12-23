"""Constants and enum definitions for AegisCode."""
from enum import Enum


class TaskStatus(str, Enum):
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    REPOSITORY_ANALYSIS = "REPOSITORY_ANALYSIS"
    PLANNING = "PLANNING"
    WAITING_FOR_PLAN_APPROVAL = "WAITING_FOR_PLAN_APPROVAL"
    IMPLEMENTATION = "IMPLEMENTATION"
    TESTING = "TESTING"
    REPAIRING = "REPAIRING"
    SECURITY_REVIEW = "SECURITY_REVIEW"
    CODE_REVIEW = "CODE_REVIEW"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    CREATING_BRANCH = "CREATING_BRANCH"
    COMMITTING = "COMMITTING"
    CREATING_PULL_REQUEST = "CREATING_PULL_REQUEST"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"


TERMINAL_TASK_STATUSES = {
    TaskStatus.COMPLETED,
    TaskStatus.FAILED,
    TaskStatus.BLOCKED,
    TaskStatus.CANCELLED,
}

ACTIVE_INFLIGHT_STATUSES = {
    TaskStatus.QUEUED,
    TaskStatus.REPOSITORY_ANALYSIS,
    TaskStatus.PLANNING,
    TaskStatus.IMPLEMENTATION,
    TaskStatus.TESTING,
    TaskStatus.REPAIRING,
    TaskStatus.SECURITY_REVIEW,
    TaskStatus.CODE_REVIEW,
    TaskStatus.CREATING_BRANCH,
    TaskStatus.COMMITTING,
    TaskStatus.CREATING_PULL_REQUEST,
}


class AgentRole(str, Enum):
    SUPERVISOR = "supervisor"
    RESEARCHER = "researcher"
    PLANNER = "planner"
    CODER = "coder"
    TESTER = "tester"
    REPAIR = "repair"
    SECURITY = "security"
    REVIEWER = "reviewer"


class TaskType(str, Enum):
    ENGINEERING_TASK = "engineering_task"
    FULL_REPOSITORY_HEALTH_AUDIT = "full_repository_health_audit"


class AuditMode(str, Enum):
    AUDIT_ONLY = "audit_only"
    AUDIT_AND_FIX = "audit_and_fix"


class TaskClassification(str, Enum):
    DOCS_ONLY = "docs_only"
    SMALL_BUG_FIX = "small_bug_fix"
    NEW_FEATURE = "new_feature"
    SECURITY_OR_AUTH = "security_or_auth"
    HIGH_RISK_INFRA = "high_risk_infra"
    REPO_AUDIT_ONLY = "repo_audit_only"
    REPO_AUDIT_AND_FIX = "repo_audit_and_fix"


class AuditSeverity(str, Enum):
    CRITICAL = "Critical"
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"
    INFORMATIONAL = "Informational"


class AuditFindingNature(str, Enum):
    CONFIRMED_DEFECT = "confirmed_defect"
    POTENTIAL_RISK = "potential_risk"
    CODE_QUALITY_RECOMMENDATION = "code_quality_recommendation"
    UNVERIFIED_SUSPICION = "unverified_suspicion"


class CheckStatus(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    NOT_TESTED = "NOT_TESTED"


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class OrganizationRole(str, Enum):
    OWNER = "OWNER"
    ADMIN = "ADMIN"
    MEMBER = "MEMBER"
    VIEWER = "VIEWER"


class EventType(str, Enum):
    TASK_CREATED = "task.created"
    TASK_QUEUED = "task.queued"
    TASK_STARTED = "task.started"
    PLAN_CREATED = "task.plan.created"
    AGENT_STARTED = "agent.started"
    AGENT_COMPLETED = "agent.completed"
    TOOL_STARTED = "tool.started"
    TOOL_COMPLETED = "tool.completed"
    TEST_STARTED = "test.started"
    TEST_COMPLETED = "test.completed"
    REPAIR_STARTED = "repair.started"
    REPAIR_COMPLETED = "repair.completed"
    SECURITY_COMPLETED = "security.completed"
    REVIEW_COMPLETED = "review.completed"
    APPROVAL_REQUIRED = "approval.required"
    APPROVAL_COMPLETED = "approval.completed"
    PR_CREATED = "pr.created"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    TASK_BLOCKED = "task.blocked"
    TASK_CANCELLED = "task.cancelled"
