"""Code Reviewer Agent: Independent diff evaluation against acceptance criteria & test evidence."""
from typing import List, Optional, Tuple
from integrations.llm.gateway import LLMUsage, ModelGateway, get_model_gateway
from packages.contracts.models import ReviewFinding, ReviewResult, SecurityResult, TestingResult
from packages.shared.logging import get_logger
from sandbox.policy import frame_untrusted_context

logger = get_logger("aegiscode.agents.reviewer")

_SYSTEM_PROMPT = """You are the Principal Code Reviewer Agent for AegisCode.
Independently verify the proposed unified diff against the task description, acceptance criteria, test evidence, and security audit.
Rules:
1. Never blindly rubber-stamp changes. Check that the diff actually implements the requested task.
2. Flag unrelated changes, dead code, broken error handling, or missing edge cases.
3. If tests failed or security failed, you MUST set status to 'changes_requested' or 'blocked'.
4. Set acceptance_criteria_met=false if requirements remain unimplemented.
5. Unified diffs use `@@ -line,count +line,count @@ <header>` context headers and omit unmodified lines above or below each hunk. NEVER claim an unmodified function named in the `@@ ... @@` hunk header or partially shown at a hunk boundary is missing its body or has a syntax error, especially when automated tests passed."""


class ReviewAgent:
    """Independent automated code reviewer."""

    def __init__(self, gateway: Optional[ModelGateway] = None):
        self.gateway = gateway

    def _get_gateway(self, task_id: Optional[str] = None, gateway: Optional[ModelGateway] = None) -> ModelGateway:
        return self.gateway or gateway or get_model_gateway(task_id=task_id)

    async def review_changes(
        self,
        task_title: str,
        task_description: str,
        diff_text: str,
        acceptance_criteria: Optional[List[str]] = None,
        testing: Optional[TestingResult] = None,
        security: Optional[SecurityResult] = None,
        task_id: Optional[str] = None,
        gateway: Optional[ModelGateway] = None,
        cancel_check=None,
        no_changes_needed: bool = False,
        no_change_reason: Optional[str] = None,
        allow_not_tested: bool = False,
    ) -> Tuple[ReviewResult, LLMUsage]:
        logger.info("ReviewAgent: independently evaluating final diff and verification evidence")
        usage = LLMUsage()

        if security and (not security.passed or security.blocked):
            return (
                ReviewResult(
                    status="blocked",
                    summary=f"Review blocked due to security findings: {security.summary}",
                    findings=[
                        ReviewFinding(
                            severity="blocker",
                            category="Security",
                            comment=f.description,
                            file_path=f.location,
                        )
                        for f in security.findings[:10]
                    ],
                    acceptance_criteria_met=False,
                ),
                usage,
            )

        testing_blocking_failure = bool(
            testing
            and not testing.passed
            and not (allow_not_tested and getattr(testing, "overall_status", "") == "NOT_TESTED" and testing.failed_tests == 0)
        )
        if testing is not None and testing_blocking_failure:
            return (
                ReviewResult(
                    status="changes_requested",
                    summary="Review rejected because automated verification tests failed.",
                    findings=[
                        ReviewFinding(
                            severity="blocker",
                            category="Verification",
                            comment=testing.repair_analysis or "Test suite failed.",
                        )
                    ],
                    acceptance_criteria_met=False,
                ),
                usage,
            )

        if not diff_text or not diff_text.strip():
            if no_changes_needed:
                note = no_change_reason or "Verified repository cleanly with zero code changes needed; Pull Request skipped."
                return (
                    ReviewResult(
                        status="approved",
                        summary=note,
                        findings=[
                            ReviewFinding(
                                severity="info",
                                category="Verification",
                                comment="Automated verification passed without modifying files; branch and Pull Request were intentionally skipped.",
                            )
                        ],
                        acceptance_criteria_met=True,
                        unrelated_changes_detected=False,
                    ),
                    usage,
                )
            return (
                ReviewResult(
                    status="changes_requested",
                    summary="No code diff was produced to satisfy the task.",
                    findings=[
                        ReviewFinding(
                            severity="blocker",
                            category="Completeness",
                            comment="Workspace diff is empty; expected actual code or documentation changes.",
                        )
                    ],
                    acceptance_criteria_met=False,
                ),
                usage,
            )

        gw = self._get_gateway(task_id, gateway=gateway)
        test_summary = (
            f"Passed={testing.passed}, Total={testing.total_tests}, Passed={testing.passed_tests}, "
            f"Failed={testing.failed_tests}, Skipped={testing.skipped_tests}, Commands={testing.commands_run}"
            if testing
            else "No test execution required for this task classification."
        )
        sec_summary = (
            f"Passed={security.passed}, Risk={security.risk_level.value}, Findings={len(security.findings)}"
            if security
            else "Security scan not triggered."
        )

        prompt = (
            f"Task Title: {task_title}\n"
            f"Task Description: {task_description}\n"
            f"Acceptance Criteria: {acceptance_criteria or ['Fulfill task safely and cleanly']}\n"
            f"Test Evidence: {test_summary}\n"
            f"Security Evidence: {sec_summary}\n\n"
            f"Unified Diff:\n{frame_untrusted_context('git_diff', diff_text[:12000])}\n\n"
            "Provide an independent ReviewResult."
        )
        review, usage = await gw.generate_structured_with_usage(
            prompt=prompt,
            system_prompt=_SYSTEM_PROMPT,
            response_schema=ReviewResult,
            cancel_check=cancel_check,
        )

        # Deterministic final gate: never approve if tests/security failed
        if testing_blocking_failure and review.status == "approved":
            review.status = "changes_requested"
        if security and not security.passed and review.status == "approved":
            review.status = "blocked"

        return review, usage
