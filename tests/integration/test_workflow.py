"""Workflow integration tests verifying conditional routing, repair loop, approvals, injection blocks, and failure paths."""
from dataclasses import dataclass
from typing import Dict, List, Optional
import uuid
import pytest

from database.connection import get_database
from database.models.approval import Approval
from database.models.repository import GitHubInstallation, Repository
from database.models.task import Task
from database.repositories.base import BaseRepository
from database.repositories.repository_repository import GitHubInstallationRepository, RepositoryRepository
from database.repositories.task_repository import TaskRepository
from database.repositories.telemetry_repository import WorkspacePolicyRepository
from integrations.llm.gateway import LLMUsage
from orchestration.graph.workflow import AegisWorkflowRunner
from orchestration.state.lifecycle import TaskStateManager
from packages.contracts.models import (
    CodingResult,
    PlanStep,
    RepairResult,
    ResearchResult,
    ReviewFinding,
    ReviewResult,
    SecurityFinding,
    SecurityResult,
    SupervisorDecision,
    TaskPlan,
    TestingResult as TestingReport,
)
from packages.shared.constants import AgentRole, RiskLevel, TaskClassification, TaskStatus
from packages.shared.errors import GitHubIntegrationError, ModelExecutionError
from sandbox.local.process_sandbox import LocalProcessSandbox


@dataclass
class FakeGitHubClient:
    files: Dict[str, str]
    fail_pr: bool = False
    commit_count: int = 0
    pr_count: int = 0

    async def get_installation_token(self, installation_id: int) -> str:
        return "ghs_test_installation_token"

    async def download_archive_files(self, repo_slug: str, branch: str, token: str):
        return "base_sha_1234567", dict(self.files)

    async def commit_and_push_branch(
        self,
        repo_slug: str,
        token: str,
        branch_name: str,
        base_branch: str,
        expected_base_sha: Optional[str],
        commit_message: str,
        modified_or_added_files: Dict[str, str],
        deleted_files: Optional[List[str]] = None,
    ) -> str:
        if self.fail_pr:
            raise GitHubIntegrationError("GitHub permission denied (403)")
        self.commit_count += 1
        return "commit_sha_abcdef1"

    async def create_pull_request_with_token(
        self,
        repo_slug: str,
        token: str,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str,
    ):
        self.pr_count += 1
        return {
            "number": 42,
            "html_url": f"https://github.com/{repo_slug}/pull/42",
            "state": "open",
        }


class FakeSupervisor:
    def __init__(self, decision: Optional[SupervisorDecision] = None, fail: bool = False):
        self.fail = fail
        self.decision = decision or SupervisorDecision(
            feasible=True,
            classification=TaskClassification.SMALL_BUG_FIX,
            complexity="low",
            risk_level=RiskLevel.LOW,
            selected_agents=[
                AgentRole.RESEARCHER,
                AgentRole.PLANNER,
                AgentRole.CODER,
                AgentRole.TESTER,
                AgentRole.SECURITY,
                AgentRole.REVIEWER,
            ],
            requires_plan_approval=False,
            requires_execution_approval=False,
            rationale="Unit bug fix routing",
        )

    async def assess_and_route(self, **kwargs):
        if self.fail:
            raise ModelExecutionError("All LLM providers unavailable.")
        return self.decision, LLMUsage(provider="groq", model="test", input_tokens=20, output_tokens=30, total_tokens=50, cost_usd=0.0001)

    def verify_completion(self, diff, testing, security, review, classification):
        from agents.supervisor.agent import SupervisorAgent
        return SupervisorAgent().verify_completion(diff, testing, security, review, classification)


class FakeResearcher:
    async def investigate(self, **kwargs):
        return (
            ResearchResult(
                summary="Analyzed Python project with pytest suite.",
                languages=["Python"],
                frameworks=["pytest"],
                discovered_test_commands=["pytest -q"],
                relevant_files=["app.py", "test_app.py"],
                confidence=0.95,
            ),
            LLMUsage(provider="groq", model="test", input_tokens=30, output_tokens=40, total_tokens=70, cost_usd=0.0001),
        )


class FakePlanner:
    async def create_plan(self, **kwargs):
        return (
            TaskPlan(
                goal="Fix add bug",
                summary="Fix off-by-one in app.py",
                steps=[
                    PlanStep(
                        step_number=1,
                        title="Update app.py",
                        description="Return a + b instead of a + b + 1",
                        assigned_agent=AgentRole.CODER,
                        target_files=["app.py"],
                    )
                ],
                impacted_files=["app.py"],
                required_tests=["pytest -q"],
            ),
            LLMUsage(provider="groq", model="test", input_tokens=25, output_tokens=35, total_tokens=60, cost_usd=0.0001),
        )


class FakeCoder:
    def __init__(self, write_broken_first: bool = False, write_secret: bool = False, docs_only: bool = False):
        self.write_broken_first = write_broken_first
        self.write_secret = write_secret
        self.docs_only = docs_only

    async def execute_code_changes(self, sandbox, workspace_id, **kwargs):
        if self.docs_only:
            await sandbox.write_file(workspace_id, "README.md", "# AegisCode Demo\nUpdated documentation.\n")
        elif self.write_secret:
            await sandbox.write_file(workspace_id, "app.py", 'API_KEY = "ghp_1234567890abcdefghijklmnopqrstuv"\n')
        elif self.write_broken_first:
            await sandbox.write_file(workspace_id, "app.py", "def add(a, b):\n    return a + b + 99\n")
        else:
            await sandbox.write_file(workspace_id, "app.py", "def add(a, b):\n    return a + b\n")
        diff = await sandbox.collect_diff(workspace_id)
        return CodingResult(
            summary="Applied fix inside sandbox.",
            modified_files=[f.file_path for f in diff.files],
            diff_summary=diff,
            runtime_used="openhands",
            input_tokens=40,
            output_tokens=50,
        )


class FakeRepairAgent:
    async def diagnose_and_repair(self, sandbox, workspace_id, attempt_number=1, **kwargs):
        await sandbox.write_file(workspace_id, "app.py", "def add(a, b):\n    return a + b\n")
        diff = await sandbox.collect_diff(workspace_id)
        return (
            RepairResult(
                fixed=True,
                attempt_number=attempt_number,
                root_cause="Fixed off-by-99 bug in app.py",
                modified_files=["app.py"],
                diff_summary=diff,
                testing_result=TestingReport(
                    passed=True,
                    total_tests=1,
                    passed_tests=1,
                    failed_tests=0,
                    commands_run=["pytest -q"],
                    raw_output="1 passed in 0.05s",
                ),
            ),
            LLMUsage(provider="groq", model="test", input_tokens=20, output_tokens=20, total_tokens=40, cost_usd=0.0001),
        )


class FakeSecurityAgent:
    async def audit_plan(self, **kwargs):
        return SecurityResult(passed=True, risk_level=RiskLevel.LOW, summary="Plan safe.")

    async def audit_diff(self, diff_text, **kwargs):
        if "ghp_" in (diff_text or ""):
            return (
                SecurityResult(
                    passed=False,
                    risk_level=RiskLevel.CRITICAL,
                    secrets_detected=True,
                    blocked=True,
                    summary="Hardcoded GitHub token detected.",
                    findings=[SecurityFinding(severity=RiskLevel.CRITICAL, category="secret", description="PAT leaked")],
                ),
                LLMUsage(),
            )
        return (
            SecurityResult(
                passed=True,
                risk_level=RiskLevel.LOW,
                summary="Security audit clean.",
            ),
            LLMUsage(),
        )


class FakeReviewer:
    async def review_changes(self, **kwargs):
        return (
            ReviewResult(
                status="approved",
                summary="All acceptance criteria verified with real passing tests.",
                findings=[ReviewFinding(severity="info", category="verification", comment="Looks clean.")],
                acceptance_criteria_met=True,
                unrelated_changes_detected=False,
            ),
            LLMUsage(provider="groq", model="test", input_tokens=15, output_tokens=15, total_tokens=30, cost_usd=0.0001),
        )


async def _seed_test_workspace(org_id: str, require_pr_approval: bool = False):
    await WorkspacePolicyRepository().update_policy(
        org_id,
        {
            "require_plan_approval_for_high_risk": False,
            "require_approval_for_commits": False,
            "require_approval_for_pull_requests": require_pr_approval,
            "require_approval_for_commands": False,
            "require_approval_for_auth_or_security": False,
            "require_approval_for_schema_or_infra": False,
            "max_repair_attempts": 2,
            "max_tokens_per_task": 50000,
        },
    )
    inst = await GitHubInstallationRepository().upsert(
        GitHubInstallation(
            organization_id=org_id,
            installation_id=-abs(hash(org_id) % 1000000),
            account_login="test-org",
            auth_type="pat",
            access_token="ghp_test_workflow_token_1234567890",
        )
    )
    repo = await RepositoryRepository().create(
        Repository(
            organization_id=org_id,
            full_name="test-org/sample-py",
            name="sample-py",
            owner_login="test-org",
            default_branch="main",
            github_installation_id=inst.installation_id,
        )
    )
    return inst, repo


async def _cleanup_org(org_id: str):
    db = await get_database()
    for col_name in (
        "tasks",
        "task_events",
        "task_steps",
        "agent_runs",
        "tool_calls",
        "usage_records",
        "approvals",
        "pull_requests",
        "audit_logs",
        "repositories",
        "github_installations",
        "workspace_policies",
        "task_artifacts",
    ):
        await db[col_name].delete_many({"organization_id": org_id})


@pytest.mark.asyncio
async def test_workflow_bug_fix_with_repair_and_real_sandbox_tests():
    org_id = f"org-wf-{uuid.uuid4().hex[:8]}"
    task_repo = TaskRepository()
    _, repo = await _seed_test_workspace(org_id, require_pr_approval=False)

    gh = FakeGitHubClient(
        files={
            "app.py": "def add(a, b):\n    return a + b + 1\n",
            "test_app.py": "from app import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        }
    )

    from agents.tester.agent import TestingAgent

    task = await task_repo.create(
        Task(
            organization_id=org_id,
            user_id="usr-wf",
            repository_id=repo.id,
            repository_full_name=repo.full_name,
            title="Fix add(a, b) arithmetic bug",
            description="Ensure add(2, 3) returns 5 and pytest passes.",
            status=TaskStatus.QUEUED,
            execution_policy="auto_approve_low_risk",
        )
    )

    try:
        runner = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=gh,
            supervisor=FakeSupervisor(),
            researcher=FakeResearcher(),
            planner=FakePlanner(),
            coder=FakeCoder(write_broken_first=True),
            tester=TestingAgent(),
            repair_agent=FakeRepairAgent(),
            security=FakeSecurityAgent(),
            reviewer=FakeReviewer(),
        )
        state = await runner.execute_task_workflow(task)
        assert state.status == TaskStatus.COMPLETED, f"Unexpected failure: {state.error}"
        assert state.repair_count == 1
        assert state.pull_request_number == 42
        assert state.pull_request_url == "https://github.com/test-org/sample-py/pull/42"
        assert gh.commit_count == 1
        assert gh.pr_count == 1
        assert state.tokens_consumed > 0

        persisted = await task_repo.get_by_id(task.id, organization_id=org_id)
        assert persisted.status == TaskStatus.COMPLETED
        assert persisted.commit_sha == "commit_sha_abcdef1"

        events = await task_repo.list_events(task.id)
        event_types = [e.type for e in events]
        for expected_ev in (
            "agent.supervisor.started",
            "agent.researcher.started",
            "agent.planner.started",
            "agent.coder.started",
            "agent.tester.started",
            "agent.repair.started",
            "agent.security.started",
            "agent.reviewer.started",
        ):
            assert expected_ev in event_types

        steps = await runner.step_repo.list_by_task(task.id, org_id)
        assert any(s.agent.value == "coder" and s.status == "completed" for s in steps)

        runs = await runner.run_repo.list_by_task(task.id, org_id)
        assert any(r.agent == AgentRole.TESTER and r.status == "completed" for r in runs)
        assert any(r.agent == AgentRole.REVIEWER and r.status == "completed" for r in runs)
    finally:
        await _cleanup_org(org_id)

@pytest.mark.asyncio
async def test_workflow_llm_failure_and_secret_block_and_github_failure():
    org_id = f"org-wffail-{uuid.uuid4().hex[:8]}"
    task_repo = TaskRepository()
    _, repo = await _seed_test_workspace(org_id, require_pr_approval=False)

    try:
        # 1. LLM failure path
        t1 = await task_repo.create(
            Task(
                organization_id=org_id,
                user_id="usr-1",
                repository_id=repo.id,
                title="LLM failure case",
                description="Trigger LLM error",
                status=TaskStatus.QUEUED,
                execution_policy="auto_approve_low_risk",
            )
        )
        r1 = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=FakeGitHubClient(files={"app.py": "x = 1\n"}),
            supervisor=FakeSupervisor(fail=True),
        )
        s1 = await r1.execute_task_workflow(t1)
        assert s1.status == TaskStatus.FAILED
        assert s1.pull_request_url is None

        # 2. Hardcoded secret in diff -> BLOCKED
        t2 = await task_repo.create(
            Task(
                organization_id=org_id,
                user_id="usr-1",
                repository_id=repo.id,
                title="Secret leak test",
                description="Write file with ghp token",
                status=TaskStatus.QUEUED,
                execution_policy="auto_approve_low_risk",
            )
        )
        r2 = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=FakeGitHubClient(files={"app.py": "x = 1\n"}),
            supervisor=FakeSupervisor(
                decision=SupervisorDecision(
                    classification=TaskClassification.DOCS_ONLY,
                    selected_agents=[AgentRole.RESEARCHER, AgentRole.CODER, AgentRole.SECURITY, AgentRole.REVIEWER],
                    requires_execution_approval=False,
                )
            ),
            researcher=FakeResearcher(),
            planner=FakePlanner(),
            coder=FakeCoder(write_secret=True),
            security=FakeSecurityAgent(),
            reviewer=FakeReviewer(),
        )
        s2 = await r2.execute_task_workflow(t2)
        assert s2.status == TaskStatus.BLOCKED
        assert s2.pull_request_url is None

        # 3. GitHub permission error -> FAILED without fake PR
        t3 = await task_repo.create(
            Task(
                organization_id=org_id,
                user_id="usr-1",
                repository_id=repo.id,
                title="GitHub permission denied test",
                description="Docs update with GitHub 403",
                status=TaskStatus.QUEUED,
                execution_policy="auto_approve_low_risk",
            )
        )
        gh_fail = FakeGitHubClient(files={"README.md": "# Old\n"}, fail_pr=True)
        r3 = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=gh_fail,
            supervisor=FakeSupervisor(
                decision=SupervisorDecision(
                    classification=TaskClassification.DOCS_ONLY,
                    selected_agents=[AgentRole.RESEARCHER, AgentRole.CODER, AgentRole.REVIEWER],
                    requires_execution_approval=False,
                )
            ),
            researcher=FakeResearcher(),
            planner=FakePlanner(),
            coder=FakeCoder(docs_only=True),
            security=FakeSecurityAgent(),
            reviewer=FakeReviewer(),
        )
        s3 = await r3.execute_task_workflow(t3)
        assert s3.status == TaskStatus.FAILED
        assert s3.pull_request_url is None
        assert gh_fail.pr_count == 0
    finally:
        await _cleanup_org(org_id)

@pytest.mark.asyncio
async def test_workflow_human_approval_pause_and_resume():
    org_id = f"org-wfapp-{uuid.uuid4().hex[:8]}"
    task_repo = TaskRepository()
    _, repo = await _seed_test_workspace(org_id, require_pr_approval=True)
    gh = FakeGitHubClient(files={"README.md": "# Before\n"})

    task = await task_repo.create(
        Task(
            organization_id=org_id,
            user_id="usr-app",
            repository_id=repo.id,
            repository_full_name=repo.full_name,
            title="Update README with approval gate",
            description="Requires human approval before branch & PR.",
            status=TaskStatus.QUEUED,
            execution_policy="standard",
        )
    )

    try:
        runner = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=gh,
            supervisor=FakeSupervisor(
                decision=SupervisorDecision(
                    classification=TaskClassification.DOCS_ONLY,
                    selected_agents=[AgentRole.RESEARCHER, AgentRole.CODER, AgentRole.REVIEWER],
                    requires_execution_approval=True,
                )
            ),
            researcher=FakeResearcher(),
            planner=FakePlanner(),
            coder=FakeCoder(docs_only=True),
            security=FakeSecurityAgent(),
            reviewer=FakeReviewer(),
        )
        paused = await runner.execute_task_workflow(task)
        assert paused.status == TaskStatus.WAITING_FOR_APPROVAL, f"Unexpected failure: {paused.error}"
        assert gh.pr_count == 0

        app_repo = BaseRepository(Approval, "approvals")
        apps = await app_repo.list(query={"task_id": task.id, "organization_id": org_id})
        assert len(apps) == 1
        assert apps[0].status == "pending"
        await app_repo.update(apps[0].id, {"status": "approved", "decision": "approve"})

        refreshed_task = await task_repo.get_by_id(task.id, organization_id=org_id)
        resumed_task = await TaskStateManager(task_repo).resume_task(refreshed_task, approved_stage=True)
        assert resumed_task.status == TaskStatus.CREATING_BRANCH

        final_state = await runner.execute_task_workflow(resumed_task)
        assert final_state.status == TaskStatus.COMPLETED
        assert final_state.pull_request_number == 42
        assert gh.pr_count == 1
    finally:
        await _cleanup_org(org_id)

@pytest.mark.asyncio
async def test_workflow_plan_approval_rejection_and_user_cancellation():
    org_id = f"org-wfcancel-{uuid.uuid4().hex[:8]}"
    task_repo = TaskRepository()
    _, repo = await _seed_test_workspace(org_id, require_pr_approval=True)
    gh = FakeGitHubClient(files={"app.py": "def x():\n    return 1\n"})

    try:
        # 1. Plan approval required -> pause at WAITING_FOR_PLAN_APPROVAL -> reject -> CANCELLED
        t_plan = await task_repo.create(
            Task(
                organization_id=org_id,
                user_id="usr-plan",
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                title="High risk infra plan gate",
                description="Modify Terraform and IAM roles.",
                status=TaskStatus.QUEUED,
                execution_policy="strict",
            )
        )
        runner = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=gh,
            supervisor=FakeSupervisor(
                decision=SupervisorDecision(
                    classification=TaskClassification.HIGH_RISK_INFRA,
                    risk_level=RiskLevel.HIGH,
                    selected_agents=[AgentRole.RESEARCHER, AgentRole.PLANNER, AgentRole.SECURITY, AgentRole.CODER, AgentRole.REVIEWER],
                    requires_plan_approval=True,
                    requires_execution_approval=True,
                )
            ),
            researcher=FakeResearcher(),
            planner=FakePlanner(),
            coder=FakeCoder(),
            security=FakeSecurityAgent(),
            reviewer=FakeReviewer(),
        )
        paused_plan = await runner.execute_task_workflow(t_plan)
        assert paused_plan.status == TaskStatus.WAITING_FOR_PLAN_APPROVAL
        assert gh.pr_count == 0

        rejected = await TaskStateManager(task_repo).cancel_task(
            await task_repo.get_by_id(t_plan.id, organization_id=org_id),
            reason="Plan rejected by human reviewer",
        )
        assert rejected.status == TaskStatus.CANCELLED
        assert gh.commit_count == 0

        # 2. User cancels pre-cancelled task before execution stages complete
        t_cancel = await task_repo.create(
            Task(
                organization_id=org_id,
                user_id="usr-plan",
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                title="Cancel during execution test",
                description="Should cancel cleanly.",
                status=TaskStatus.QUEUED,
            )
        )
        await task_repo.update(t_cancel.id, {"status": TaskStatus.CANCELLED.value}, organization_id=org_id)

        class CancellingSupervisor(FakeSupervisor):
            async def assess_and_route(self, **kwargs):
                return self.decision, LLMUsage()

        runner2 = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=gh,
            supervisor=CancellingSupervisor(),
            researcher=FakeResearcher(),
        )
        # Re-read cancelled DB state when cancel_check executes
        t_cancel.status = TaskStatus.QUEUED
        s_cancel = await runner2.execute_task_workflow(t_cancel)
        assert s_cancel.status == TaskStatus.CANCELLED

        # 3. Worker crash recovery mid-stage (e.g., interrupted during PLANNING) recovers cleanly
        t_recover = await task_repo.create(
            Task(
                organization_id=org_id,
                user_id="usr-plan",
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                title="Crash recovery mid-planning test",
                description="Simulate survivor worker picking up interrupted PLANNING task.",
                status=TaskStatus.PLANNING,
                execution_policy="auto_approve_low_risk",
            )
        )
        runner3 = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=FakeGitHubClient(files={"README.md": "# Old\n"}),
            supervisor=FakeSupervisor(
                decision=SupervisorDecision(
                    classification=TaskClassification.DOCS_ONLY,
                    selected_agents=[AgentRole.RESEARCHER, AgentRole.CODER, AgentRole.REVIEWER],
                    requires_execution_approval=False,
                )
            ),
            researcher=FakeResearcher(),
            planner=FakePlanner(),
            coder=FakeCoder(docs_only=True),
            security=FakeSecurityAgent(),
            reviewer=FakeReviewer(),
        )
        s_rec = await runner3.execute_task_workflow(t_recover)
        # Crash recovery transitions cleanly back through pipeline & obeys workspace PR approval policy
        assert s_rec.status == TaskStatus.WAITING_FOR_APPROVAL, f"Crash recovery failed: {s_rec.error}"
    finally:
        await _cleanup_org(org_id)

@pytest.mark.asyncio
async def test_workflow_no_changes_needed_completes_without_pr_and_repairs_real_error():
    from agents.reviewer.agent import ReviewAgent
    from agents.security.agent import SecurityAgent
    from agents.tester.agent import TestingAgent

    org_id = f"org-wfnochange-{uuid.uuid4().hex[:8]}"
    task_repo = TaskRepository()
    _, repo = await _seed_test_workspace(org_id, require_pr_approval=False)

    class InspectionNoOpPlanner:
        async def create_plan(self, **kwargs):
            return (
                TaskPlan(
                    goal="Verify existing repository code without unnecessary modifications",
                    summary="Verify tests and code safety; skip code edits unless Tester uncovers errors.",
                    requires_code_changes=False,
                    no_change_reason="No code defects detected during inspection.",
                    steps=[
                        PlanStep(
                            step_number=1,
                            title="Run verification checks",
                            description="Run test suite and syntax checks in sandbox",
                            assigned_agent=AgentRole.TESTER,
                        ),
                        PlanStep(
                            step_number=2,
                            title="Complete verification review",
                            description="Confirm checks pass and skip PR creation",
                            assigned_agent=AgentRole.REVIEWER,
                        ),
                    ],
                    required_tests=["pytest -q"],
                ),
                LLMUsage(provider="groq", model="test", input_tokens=20, output_tokens=20, total_tokens=40, cost_usd=0.0001),
            )

    try:
        # 1. Clean codebase -> Steps 5 (Tester), 6 (Security + Reviewer) run cleanly, PR is skipped -> COMPLETED
        gh_clean = FakeGitHubClient(
            files={
                "app.py": "def add(a, b):\n    return a + b\n",
                "test_app.py": "from app import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
            }
        )
        t_clean = await task_repo.create(
            Task(
                organization_id=org_id,
                user_id="usr-check",
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                title="check all code files is okay ?",
                description="Verify repository has no errors; do not open PR if nothing changes.",
                status=TaskStatus.QUEUED,
                execution_policy="standard",
            )
        )
        runner_clean = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=gh_clean,
            supervisor=FakeSupervisor(),
            researcher=FakeResearcher(),
            planner=InspectionNoOpPlanner(),
            tester=TestingAgent(),
            security=SecurityAgent(),
            reviewer=ReviewAgent(),
        )
        s_clean = await runner_clean.execute_task_workflow(t_clean)
        assert s_clean.status == TaskStatus.COMPLETED, f"Expected clean no-change completion, got {s_clean.error}"
        assert s_clean.pull_request_url is None
        assert gh_clean.commit_count == 0
        assert gh_clean.pr_count == 0
        assert s_clean.testing is not None and s_clean.testing.passed is True
        assert s_clean.security is not None and s_clean.security.passed is True
        assert s_clean.review is not None and s_clean.review.status == "approved"

        runs_clean = await runner_clean.run_repo.list_by_task(t_clean.id, org_id)
        assert any(r.agent == AgentRole.CODER and r.status == "skipped" for r in runs_clean)
        assert any(r.agent == AgentRole.TESTER and r.status == "completed" for r in runs_clean)
        assert any(r.agent == AgentRole.SECURITY and r.status == "completed" for r in runs_clean)
        assert any(r.agent == AgentRole.REVIEWER and r.status == "completed" for r in runs_clean)

        events_clean = await task_repo.list_events(t_clean.id)
        assert any(e.type == "github.pr.skipped" for e in events_clean)

        # 2. Inspection discovers a REAL failing test -> Repair fixes code -> Creates branch, commit, and PR!
        gh_bug = FakeGitHubClient(
            files={
                "app.py": "def add(a, b):\n    return a + b + 99\n",
                "test_app.py": "from app import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
            }
        )
        t_bug = await task_repo.create(
            Task(
                organization_id=org_id,
                user_id="usr-check",
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                title="check all code files is okay ? (bug present)",
                description="Inspect repo; if real failing tests exist, fix them and open PR.",
                status=TaskStatus.QUEUED,
                execution_policy="auto_approve_low_risk",
            )
        )
        runner_bug = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=gh_bug,
            supervisor=FakeSupervisor(),
            researcher=FakeResearcher(),
            planner=InspectionNoOpPlanner(),
            tester=TestingAgent(),
            repair_agent=FakeRepairAgent(),
            security=SecurityAgent(),
            reviewer=FakeReviewer(),
        )
        s_bug = await runner_bug.execute_task_workflow(t_bug)
        assert s_bug.status == TaskStatus.COMPLETED, f"Expected discovered bug repair & PR, got {s_bug.error}"
        assert s_bug.repair_count == 1
        assert s_bug.pull_request_number == 42
        assert gh_bug.commit_count == 1
        assert gh_bug.pr_count == 1
    finally:
        await _cleanup_org(org_id)
