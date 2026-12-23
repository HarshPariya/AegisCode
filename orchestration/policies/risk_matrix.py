"""Risk matrix & server-side workspace policy engine governing human approvals."""
import re
from typing import List, Optional, Tuple
from database.models.governance import WorkspacePolicy
from packages.shared.constants import RiskLevel
from packages.shared.errors import SecurityBlockError

ACTION_RISK_MAP = {
    "read_file": RiskLevel.LOW,
    "search_code": RiskLevel.LOW,
    "run_unit_tests": RiskLevel.LOW,
    "run_linter": RiskLevel.LOW,
    "create_branch": RiskLevel.MEDIUM,
    "modify_source": RiskLevel.MEDIUM,
    "create_commit": RiskLevel.MEDIUM,
    "create_pull_request": RiskLevel.MEDIUM,
    "modify_auth_or_security": RiskLevel.HIGH,
    "modify_infra_or_schema": RiskLevel.HIGH,
    "merge_pull_request": RiskLevel.HIGH,
    "deploy_production": RiskLevel.CRITICAL,
    "delete_production_data": RiskLevel.CRITICAL,
    "change_production_secrets": RiskLevel.CRITICAL,
}

SENSITIVE_PATH_PATTERNS = [
    (re.compile(r"(^|/)(auth|oauth|jwt|rbac|security|permissions?|crypto)(/|\.|$)", re.IGNORECASE), "Authentication/Authorization file"),
    (re.compile(r"(^|/)(\.github/workflows|terraform|k8s|helm|deploy|dockerfile)", re.IGNORECASE), "CI/CD or Infrastructure configuration"),
    (re.compile(r"(^|/)(migrations?|alembic|schema\.sql)", re.IGNORECASE), "Database schema/migration"),
    (re.compile(r"(^|/)\.env", re.IGNORECASE), "Environment or secret configuration"),
]


def evaluate_action_risk(action: str) -> RiskLevel:
    return ACTION_RISK_MAP.get(action.lower(), RiskLevel.HIGH)


def detect_sensitive_paths(file_paths: List[str]) -> List[str]:
    reasons: List[str] = []
    for path in file_paths or []:
        for pat, label in SENSITIVE_PATH_PATTERNS:
            if pat.search(path):
                reasons.append(f"{label}: {path}")
                break
    return reasons


class PolicyEngine:
    def __init__(self, allow_production_deploy: bool = False):
        self.allow_production_deploy = allow_production_deploy

    def evaluate_execution(
        self,
        action: str,
        execution_policy: str = "standard",
        workspace_policy: Optional[WorkspacePolicy] = None,
        changed_files: Optional[List[str]] = None,
    ) -> Tuple[bool, RiskLevel, str]:
        """Evaluate risk and whether explicit backend human approval is required."""
        risk = evaluate_action_risk(action)
        sensitive_hits = detect_sensitive_paths(changed_files or [])
        if sensitive_hits and risk in (RiskLevel.LOW, RiskLevel.MEDIUM):
            risk = RiskLevel.HIGH

        if risk == RiskLevel.CRITICAL and not self.allow_production_deploy:
            raise SecurityBlockError(f"Action '{action}' is classified as CRITICAL and is blocked by policy.")

        if sensitive_hits:
            if not workspace_policy or workspace_policy.require_approval_for_auth_or_security or workspace_policy.require_approval_for_schema_or_infra:
                return (
                    True,
                    RiskLevel.HIGH,
                    f"Sensitive files modified ({', '.join(sensitive_hits[:3])}). Human authorization required.",
                )

        if execution_policy == "strict":
            if risk in (RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL):
                return True, risk, f"Strict execution policy requires human approval for '{action}'."
            return False, risk, "Auto-approved under strict policy"

        if workspace_policy:
            if action in ("create_commit", "create_branch"):
                if workspace_policy.require_approval_for_commits:
                    return True, risk, "Workspace policy requires approval for repository commits."
                if execution_policy == "standard" and risk == RiskLevel.MEDIUM:
                    return False, risk, "Authorized automatically under workspace commit policy."
            if action == "create_pull_request":
                if workspace_policy.require_approval_for_pull_requests:
                    return True, risk, "Workspace policy requires approval before opening Pull Requests."
                if execution_policy == "standard" and risk == RiskLevel.MEDIUM:
                    return False, risk, "Authorized automatically under workspace Pull Request policy."

        if execution_policy == "auto_approve_low_risk":
            if risk in (RiskLevel.HIGH, RiskLevel.CRITICAL):
                return True, risk, f"High-risk operation '{action}' requires human approval."
            return False, risk, "Auto-approved low/medium risk task under auto_approve_low_risk policy."

        # Standard policy: require approval for MEDIUM+ actions
        if risk in (RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL):
            return True, risk, f"Standard policy requires developer sign-off for '{action}' ({risk.value} risk)."

        return False, risk, "Auto-approved"
