"""Regression tests for REM-01 through REM-08 and post-v2.0.0 engineering fixes."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import List

import httpx
import pytest
from cryptography.fernet import Fernet

from agents.repair.agent import RepairResult
from agents.reviewer.agent import ReviewResult
from agents.security.agent import SecurityResult
from agents.supervisor.agent import SupervisorAgent, SupervisorDecision
from agents.tester.agent import TestingAgent
from database.connection import get_database
from database.models.repository import GitHubInstallation
from database.models.task import Task
from database.repositories.repository_repository import GitHubInstallationRepository, RepositoryRepository
from database.repositories.task_repository import TaskRepository
from database.repositories.telemetry_repository import AgentConfigRepository, WorkspacePolicyRepository
from integrations.github.client import GitHubAppClient
from integrations.llm.gateway import LLMUsage
from orchestration.graph.workflow import AegisWorkflowRunner
from packages.config.settings import Settings, _DEV_DEFAULT_SECRET, get_app_version, get_deployed_git_sha
from packages.contracts.models import (
    DiffSummary,
    FileDiff,
    PlanStep,
    ResearchResult,
    TaskPlan,
    TestingResult,
)
from packages.shared.constants import AgentRole, RiskLevel, TaskClassification, TaskStatus
from packages.shared.crypto import decrypt_secret, encrypt_secret, needs_reencryption
from packages.shared.errors import GitHubIntegrationError, ValidationError
from packages.shared.logging import redact_secrets
from sandbox.local.process_sandbox import LocalProcessSandbox
from scripts.migrate_db import run_migrations
from services.worker.main import DurableWorker


def test_rem01_version_and_git_sha(monkeypatch):
    assert get_app_version() == "2.0.0"
    monkeypatch.setenv("RENDER_GIT_COMMIT", "deadbeef1234567890")
    assert get_deployed_git_sha() == "deadbeef1234567890"


def test_rem03_encryption_rotation_fallback_and_config_validation(monkeypatch):
    old_key = Fernet.generate_key().decode("utf-8")
    new_key = Fernet.generate_key().decode("utf-8")
    from packages.config.settings import get_settings

    monkeypatch.setenv("ENCRYPTION_KEY", old_key)
    monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", "")
    get_settings.cache_clear()
    try:
        token_under_old = encrypt_secret("ghp_1234567890abcdef")
        assert token_under_old.startswith("enc:v1:")
        assert decrypt_secret(token_under_old) == "ghp_1234567890abcdef"
    finally:
        get_settings.cache_clear()

    # With new key primary and old key fallback configured via env
    s = Settings(
        ENVIRONMENT="production",
        SECRET_KEY="prod-super-strong-secret-key-at-least-32-chars-ok",
        JWT_SECRET_KEY="prod-jwt-super-strong-secret-key-at-least-32-chars",
        ENCRYPTION_KEY=new_key,
        ENCRYPTION_KEY_PREVIOUS=old_key,
        FRONTEND_URL="https://aegis-code-tau.vercel.app",
        ALLOWED_ORIGINS='["https://aegis-code-tau.vercel.app/", "https://preview.example.com"]',
    )
    assert s.cors_origins == ["https://aegis-code-tau.vercel.app", "https://preview.example.com"]
    assert s.check_production_config()["healthy"] is True

    # Wildcard CORS in production must fail
    bad_cors = Settings(
        ENVIRONMENT="production",
        SECRET_KEY="prod-super-strong-secret-key-at-least-32-chars-ok",
        FRONTEND_URL="https://aegis-code-tau.vercel.app",
        ALLOWED_ORIGINS="*",
    )
    with pytest.raises(ValueError, match="Wildcard CORS"):
        _ = bad_cors.cors_origins

    # Default dev secret in production must fail
    with pytest.raises(ValueError, match="non-default SECRET_KEY"):
        Settings(ENVIRONMENT="production", SECRET_KEY=_DEV_DEFAULT_SECRET)

    # Redaction covers token header and prefixes without printing secrets
    redacted = redact_secrets("Authorization: token ghp_secret1234567890abcdef and gsk_abcd1234567890xyz")
    assert "ghp_secret1234567890abcdef" not in redacted
    assert "gsk_abcd1234567890xyz" not in redacted


def test_rem03_key_rotation_helpers(monkeypatch):
    old_key = Fernet.generate_key().decode("utf-8")
    new_key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv("ENCRYPTION_KEY", old_key)
    monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", "")
    from packages.config.settings import get_settings

    get_settings.cache_clear()
    try:
        legacy_ct = encrypt_secret("github_pat_TestTokenValue123456")
        assert not needs_reencryption(legacy_ct)

        monkeypatch.setenv("ENCRYPTION_KEY", new_key)
        monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", old_key)
        get_settings.cache_clear()

        assert needs_reencryption(legacy_ct) is True
        assert decrypt_secret(legacy_ct) == "github_pat_TestTokenValue123456"
        rotated_ct = encrypt_secret(decrypt_secret(legacy_ct))
        assert not needs_reencryption(rotated_ct)
        assert decrypt_secret(rotated_ct) == "github_pat_TestTokenValue123456"
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_rem08_rem06_additive_migrations_and_reencrypt(monkeypatch):
    db = await get_database()
    uid = uuid.uuid4().hex[:8]
    org_id = f"org-mig-{uid}"
    t_id = f"t-legacy-{uid}"
    ev_id = f"ev-legacy-{uid}"
    gh_id = f"gh-legacy-{uid}"
    old_key = Fernet.generate_key().decode("utf-8")
    new_key = Fernet.generate_key().decode("utf-8")
    from packages.config.settings import get_settings

    monkeypatch.setenv("ENCRYPTION_KEY", old_key)
    monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", "")
    get_settings.cache_clear()
    legacy_ct = encrypt_secret("ghp_legacyPat9876543210")

    await db["tasks"].insert_one(
        {
            "_id": t_id,
            "id": t_id,
            "organization_id": org_id,
            "repository_id": "repo-1",
            "title": "Legacy Task",
            "description": "Legacy task missing recovery_count",
            "status": "COMPLETED",
            "created_at": datetime.now(timezone.utc),
        }
    )
    await db["task_events"].insert_one(
        {
            "_id": ev_id,
            "id": ev_id,
            "task_id": t_id,
            "run_id": "r1",
            "type": "task.completed",
            "actor": "supervisor",
            "status": "COMPLETED",
            "metadata": {},
            "timestamp": datetime.now(timezone.utc),
        }
    )
    await db["github_installations"].insert_one(
        {
            "_id": gh_id,
            "id": gh_id,
            "organization_id": org_id,
            "installation_id": -99,
            "account_login": "tester",
            "auth_type": "pat",
            "access_token": legacy_ct,
        }
    )

    monkeypatch.setenv("ENCRYPTION_KEY", new_key)
    monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", old_key)
    get_settings.cache_clear()
    try:
        summary = await run_migrations(db, reencrypt_tokens=True)
        assert summary["tasks_recovery_backfilled"] >= 1
        assert summary["task_events_org_backfilled"] >= 1
        assert summary["github_tokens_reencrypted"] >= 1

        t_doc = await db["tasks"].find_one({"_id": t_id})
        assert t_doc["recovery_count"] == 0
        assert t_doc["pending_recovery"] is False

        ev_doc = await db["task_events"].find_one({"_id": ev_id})
        assert ev_doc["organization_id"] == org_id

        gh_doc = await db["github_installations"].find_one({"_id": gh_id})
        assert gh_doc["access_token"] != legacy_ct
        assert decrypt_secret(gh_doc["access_token"]) == "ghp_legacyPat9876543210"
        assert not needs_reencryption(gh_doc["access_token"])
    finally:
        await db["tasks"].delete_many({"_id": t_id})
        await db["task_events"].delete_many({"_id": ev_id})
        await db["github_installations"].delete_many({"_id": gh_id})
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_rem06_worker_crash_recovery_counter_and_limits(monkeypatch):
    monkeypatch.setattr("services.worker.main.LEASE_TIMEOUT_SECONDS", 1)
    db = await get_database()
    uid = uuid.uuid4().hex[:8]
    org_id = f"org-w-{uid}"
    t_normal_id = f"t-normal-{uid}"
    t_resume_id = f"t-resume-{uid}"
    t_crash_id = f"t-crash-{uid}"
    t_cancel_id = f"t-cancel-{uid}"
    repo = TaskRepository()

    try:
        # 1. Normal QUEUED claim preserves recovery_count == 0 and retry_count == 0
        normal_task = await repo.create(
            Task(
                id=t_normal_id,
                organization_id=org_id,
                user_id="user-1",
                repository_id="r1",
                title="Normal Task",
                description="Fresh task",
                status=TaskStatus.QUEUED,
            )
        )
        worker_a = DurableWorker("worker-a", max_crash_recoveries=2)
        claimed_normal = await worker_a.claim_next_task(normal_task.id)
        assert claimed_normal is not None
        assert claimed_normal.recovery_count == 0
        assert claimed_normal.retry_count == 0

        # 2. Approval resume claim (unlocked CREATING_BRANCH) does NOT increment recovery_count
        approval_task = await repo.create(
            Task(
                id=t_resume_id,
                organization_id=org_id,
                user_id="user-1",
                repository_id="r1",
                title="Approval Resume",
                description="Resumed cleanly after approval",
                status=TaskStatus.CREATING_BRANCH,
                locked_by=None,
                pending_recovery=False,
            )
        )
        claimed_resume = await worker_a.claim_next_task(approval_task.id)
        assert claimed_resume is not None
        assert claimed_resume.recovery_count == 0
        assert claimed_resume.retry_count == 0

        # 3. Stale lease crash recovery + concurrent contention: only ONE worker wins, recovery_count=1
        stale_time = datetime.now(timezone.utc) - timedelta(seconds=120)
        await repo.create(
            Task(
                id=t_crash_id,
                organization_id=org_id,
                user_id="user-1",
                repository_id="r1",
                title="Crashed Task",
                description="Orphaned worker",
                status=TaskStatus.IMPLEMENTATION,
                locked_by="dead-worker-0",
                heartbeat_at=stale_time,
                retry_count=2,
                recovery_count=0,
            )
        )
        contenders = [DurableWorker(f"contender-{i}", max_crash_recoveries=2) for i in range(5)]
        results = await asyncio.gather(*(w.claim_next_task(t_crash_id) for w in contenders))
        winners = [r for r in results if r is not None]
        assert len(winners) == 1
        assert winners[0].recovery_count == 1
        assert winners[0].retry_count == 2

        # 4. Graceful worker shutdown interruption sets pending_recovery=True -> next claim sets recovery_count=2
        await repo.update(t_crash_id, {"locked_by": None, "heartbeat_at": None, "pending_recovery": True})
        worker_b = DurableWorker("worker-b", max_crash_recoveries=2)
        claimed_second = await worker_b.claim_next_task(t_crash_id)
        assert claimed_second is not None
        assert claimed_second.recovery_count == 2
        assert claimed_second.retry_count == 2

        # 5. Exceeding max_crash_recoveries=2 transitions task to FAILED on next stale reclaim
        await repo.update(t_crash_id, {"locked_by": "worker-b", "heartbeat_at": stale_time})
        worker_c = DurableWorker("worker-c", max_crash_recoveries=2)
        claimed_third = await worker_c.claim_next_task(t_crash_id)
        assert claimed_third is None
        final_task = await repo.get_by_id(t_crash_id)
        assert final_task is not None
        assert final_task.status == TaskStatus.FAILED
        assert final_task.failure_reason == "crash_recovery_limit_exceeded"
        assert final_task.recovery_count == 2
        assert final_task.locked_by is None

        # 6. Cancelled task is NEVER reclaimed
        await repo.create(
            Task(
                id=t_cancel_id,
                organization_id=org_id,
                user_id="user-1",
                repository_id="r1",
                title="Cancelled Task",
                description="Do not reclaim",
                status=TaskStatus.CANCELLED,
                locked_by="old-worker",
                heartbeat_at=stale_time,
            )
        )
        assert await worker_c.claim_next_task(t_cancel_id) is None
    finally:
        for coll in ("tasks", "task_events", "audit_logs"):
            await db[coll].delete_many({"organization_id": org_id})


@pytest.mark.asyncio
async def test_rem05_mandatory_gates_and_workflow_overrides():
    db = await get_database()
    uid = uuid.uuid4().hex[:8]
    org_id = f"org-ovr-{uid}"
    cfg_repo = AgentConfigRepository()
    try:
        for role in ("supervisor", "coder", "security", "reviewer"):
            with pytest.raises(ValidationError, match="mandatory"):
                await cfg_repo.update_agent_config(org_id, role, {"enabled": False})

        await cfg_repo.update_agent_config(org_id, "researcher", {"enabled": False})
        await cfg_repo.update_agent_config(
            org_id,
            "planner",
            {"model_provider": "mock", "model_name": "mock-planner-v2", "temperature": 0.4, "max_tokens": 2048, "timeout_seconds": 90},
        )

        sup = SupervisorAgent()
        seeded = await cfg_repo.list_or_seed_for_org(org_id)
        coder_seed = next(c for c in seeded if c.role == "coder")
        assert coder_seed.timeout_seconds >= 300
        effective_map = {
            "supervisor": {"enabled": True, "mandatory": True},
            "researcher": {"enabled": False, "mandatory": False},
            "planner": {"enabled": True, "mandatory": False},
            "coder": {"enabled": True, "mandatory": True},
            "tester": {"enabled": True, "mandatory": False},
            "repair": {"enabled": False, "mandatory": False},
            "security": {"enabled": False, "mandatory": True},
            "reviewer": {"enabled": False, "mandatory": True},
        }
        team = sup._normalize_team(
            TaskClassification.SMALL_BUG_FIX,
            [AgentRole.RESEARCHER, AgentRole.PLANNER, AgentRole.CODER, AgentRole.TESTER],
            agent_configs=effective_map,
            execution_policy="standard",
        )
        assert AgentRole.RESEARCHER not in team
        assert AgentRole.SECURITY in team
        assert AgentRole.REVIEWER in team
        assert AgentRole.PLANNER in team
    finally:
        await db["agent_configs"].delete_many({"organization_id": org_id})


@pytest.mark.asyncio
async def test_rem06_repair_count_independent_and_pr_crash_idempotency(tmp_path):
    db = await get_database()
    uid = uuid.uuid4().hex[:8]
    org_id = f"org-idem-{uid}"
    task_id = f"t-idem-{uid}"
    repo = TaskRepository()
    commit_calls: List[str] = []
    pr_calls: List[str] = []

    class FakeGitHub:
        is_configured = False

        async def download_archive_files(self, repo_slug, branch, token):
            return "base-sha-1", {"calc.py": "def add(a, b):\n    return a - b\n"}

        async def commit_and_push_branch(self, **kwargs):
            commit_calls.append(kwargs["branch_name"])
            return "commit-sha-unique-1"

        async def create_pull_request_with_token(self, **kwargs):
            pr_calls.append(kwargs["head_branch"])
            return {"html_url": "https://github.com/org/repo/pull/42", "number": 42}

    class FakeSupervisor:
        async def assess_and_route(self, **kwargs):
            return (
                SupervisorDecision(
                    classification=TaskClassification.SMALL_BUG_FIX,
                    risk_level=RiskLevel.LOW,
                    feasible=True,
                    selected_agents=[
                        AgentRole.SUPERVISOR,
                        AgentRole.RESEARCHER,
                        AgentRole.PLANNER,
                        AgentRole.CODER,
                        AgentRole.TESTER,
                        AgentRole.REPAIR,
                        AgentRole.SECURITY,
                        AgentRole.REVIEWER,
                    ],
                ),
                LLMUsage(input_tokens=10, output_tokens=5, total_tokens=15, provider="mock", model="mock-v1"),
            )

        def verify_completion(self, **_kwargs):
            return True, "All checks passed."

    class FakeResearcher:
        async def investigate(self, **kwargs):
            return (
                ResearchResult(
                    summary="Found calc.py bug",
                    relevant_files=["calc.py"],
                    confidence=0.95,
                ),
                LLMUsage(input_tokens=10, output_tokens=5, total_tokens=15, provider="mock", model="mock-v1"),
            )

    class FakePlanner:
        async def create_plan(self, **kwargs):
            return (
                TaskPlan(
                    goal="Fix calc.add",
                    summary="Fix subtraction typo in calc.py",
                    impacted_files=["calc.py"],
                    steps=[
                        PlanStep(
                            step_number=1,
                            title="Fix add",
                            description="Return a + b",
                            assigned_agent=AgentRole.CODER,
                            target_files=["calc.py"],
                        )
                    ],
                ),
                LLMUsage(input_tokens=10, output_tokens=5, total_tokens=15, provider="mock", model="mock-v1"),
            )

    class FakeCoder:
        async def execute_code_changes(self, **kwargs):
            await kwargs["sandbox"].write_file(kwargs["workspace_id"], "calc.py", "def add(a, b):\n    return a + b\n")
            return type(
                "CodingOut",
                (),
                {
                    "diff_summary": DiffSummary(
                        files_changed=1,
                        total_additions=1,
                        total_deletions=1,
                        files=[FileDiff(file_path="calc.py", status="modified", additions=1, deletions=1, patch="+return a+b")],
                    ),
                    "no_changes_needed": False,
                    "input_tokens": 20,
                    "output_tokens": 10,
                    "provider_used": "mock",
                    "model_used": "mock-coder",
                    "runtime_used": "model_gateway",
                    "summary": "Edited calc.py",
                },
            )()

    class FlakyTester:
        def __init__(self):
            self.calls = 0

        async def run_tests(self, sandbox, workspace_id, research=None):
            self.calls += 1
            if self.calls == 1:
                return TestingResult(passed=False, total_tests=1, passed_tests=0, failed_tests=1, repair_needed=True, repair_analysis="fail")
            return TestingResult(passed=True, total_tests=1, passed_tests=1, failed_tests=0, repair_needed=False)

    class FakeRepair:
        async def diagnose_and_repair(self, **kwargs):
            await kwargs["sandbox"].write_file(kwargs["workspace_id"], "calc.py", "def add(a, b):\n    return a + b\n")
            return (
                RepairResult(
                    attempt_number=1,
                    root_cause="Fixed bug",
                    fixed=True,
                    escalated=False,
                    testing_result=TestingResult(passed=True, total_tests=1, passed_tests=1, failed_tests=0),
                ),
                LLMUsage(input_tokens=12, output_tokens=6, total_tokens=18, provider="mock", model="mock-v1"),
            )

    class FakeSecurity:
        async def audit_diff(self, **kwargs):
            return SecurityResult(passed=True, risk_level="LOW", summary="Clean"), LLMUsage(provider="mock", model="mock")

    class FakeReviewer:
        async def review_changes(self, **kwargs):
            return ReviewResult(status="approved", summary="LGTM", acceptance_criteria_met=True), LLMUsage(provider="mock", model="mock")

    # Seed task & run repair loop -> retry_count == 1, recovery_count == 0
    runner = AegisWorkflowRunner()
    runner.supervisor = FakeSupervisor()
    runner.researcher = FakeResearcher()
    runner.planner = FakePlanner()
    runner.coder = FakeCoder()
    runner.tester = FlakyTester()
    runner.repair_agent = FakeRepair()
    runner.security = FakeSecurity()
    runner.reviewer = FakeReviewer()
    runner.github = FakeGitHub()
    runner._get_sandbox = lambda allow_network=False: LocalProcessSandbox(base_workspaces_dir=str(tmp_path / "sb_idem"))

    try:
        await WorkspacePolicyRepository().update_policy(
            org_id,
            {"require_approval_for_commits": True, "require_approval_for_pull_requests": True},
        )
        # Upsert twice on same (org, installation_id) must succeed without Mongo _id immutable WriteError
        await GitHubInstallationRepository().upsert(
            GitHubInstallation(
                organization_id=org_id,
                installation_id=-77,
                account_login="tester",
                auth_type="pat",
                access_token="ghp_InitialTokenBeforeRotation1234",
            )
        )
        repo_inst = await GitHubInstallationRepository().upsert(
            GitHubInstallation(
                organization_id=org_id,
                installation_id=-77,
                account_login="tester",
                auth_type="pat",
                access_token="ghp_FakePatTokenForMockedGitHubTest",
            )
        )
        assert repo_inst.access_token == "ghp_FakePatTokenForMockedGitHubTest"
        target_repo = await RepositoryRepository().upsert_from_github(
            org_id,
            int(repo_inst.installation_id),
            {"id": 777, "name": "demo", "full_name": "tester/demo", "owner": {"login": "tester"}, "default_branch": "main"},
        )
        task = await repo.create(
            Task(
                id=task_id,
                organization_id=org_id,
                user_id="user-1",
                repository_id=target_repo.id,
                title="Fix calc",
                description="Fix add",
                status=TaskStatus.QUEUED,
                execution_policy="standard",
            )
        )

        state = await runner.execute_task_workflow(task)
        assert state.status == TaskStatus.WAITING_FOR_APPROVAL
        saved = await repo.get_by_id(task.id, organization_id=org_id)
        assert saved is not None
        assert saved.retry_count == 1
        assert saved.recovery_count == 0
        assert saved.effective_agent_configs

        # Crash recovery right after commit_sha persisted in COMMITTING -> must NOT call commit_and_push_branch twice
        await repo.update(
            task.id,
            {
                "status": TaskStatus.COMMITTING.value,
                "commit_sha": "commit-sha-unique-1",
                "recovery_count": 1,
            },
        )
        crashed_task = await repo.get_by_id(task.id, organization_id=org_id)
        state2 = await runner.execute_task_workflow(crashed_task)
        assert state2.status == TaskStatus.COMPLETED
        assert len(commit_calls) == 0
        assert len(pr_calls) == 1
    finally:
        for coll in (
            "tasks",
            "task_events",
            "agent_runs",
            "tool_calls",
            "task_steps",
            "task_artifacts",
            "approvals",
            "pull_requests",
            "repositories",
            "github_installations",
            "workspace_policies",
            "agent_configs",
            "usage_records",
            "audit_logs",
        ):
            await db[coll].delete_many({"organization_id": org_id})


@pytest.mark.asyncio
async def test_rem07_testing_agent_zero_test_rejection_and_node_tests(tmp_path):
    sb = LocalProcessSandbox(base_workspaces_dir=str(tmp_path / "sb"))
    ws_py = "ws-py-zero"
    await sb.create_workspace(ws_py)
    await sb.write_file(ws_py, "test_sample.py", "# Empty test file with zero collected tests\nx = 1\n")

    tester = TestingAgent()
    res_py = await tester.run_tests(sb, ws_py)
    assert res_py.passed is False
    assert "test_sample.py" in res_py.discovered_test_files
    assert "zero tests" in res_py.raw_output.lower() or "collected" in res_py.raw_output.lower()

    ws_node = "ws-node-test"
    await sb.create_workspace(ws_node)
    await sb.write_file(ws_node, "package.json", '{"name": "demo-node", "version": "1.0.0"}')
    await sb.write_file(
        ws_node,
        "math.test.mjs",
        'import test from "node:test";\nimport assert from "node:assert/strict";\ntest("adds", () => assert.equal(1 + 2, 3));\n',
    )
    res_node = await tester.run_tests(sb, ws_node)
    assert "math.test.mjs" in res_node.discovered_test_files
    assert res_node.passed is True
    assert res_node.passed_tests >= 1


@pytest.mark.asyncio
async def test_rem02_github_client_handles_401_and_403_safely():
    secret_pat = "ghp_SuperSecretTokenThatMustNeverLeakInErrors123"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Bad credentials"})

    client = GitHubAppClient(base_url="https://api.github.test")

    orig_async_client = httpx.AsyncClient

    class PatchedClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(transport=httpx.MockTransport(handler))

    import integrations.github.client as gh_mod

    gh_mod.httpx.AsyncClient = PatchedClient
    try:
        with pytest.raises(GitHubIntegrationError) as exc_info:
            await client.list_pat_repositories(secret_pat)
        assert "401" in exc_info.value.message
        assert secret_pat not in exc_info.value.message
    finally:
        gh_mod.httpx.AsyncClient = orig_async_client


@pytest.mark.asyncio
async def test_bug09_groq_json_validate_failed_retries_without_response_format(monkeypatch):
    import integrations.llm.gateway as gw_mod
    from integrations.llm.gateway import ModelGateway, ProviderConfig

    seen_payloads: List[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        body = _json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if "response_format" in body:
            return httpx.Response(
                400,
                json={"error": {"code": "json_validate_failed", "message": "Failed to validate JSON."}},
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"status": "ok"}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    orig_client = gw_mod.httpx.AsyncClient

    class PatchedClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(transport=httpx.MockTransport(handler))

    gw_mod.httpx.AsyncClient = PatchedClient
    try:
        gw = ModelGateway(provider="groq", model_name="openai/gpt-oss-20b")
        cfg = ProviderConfig(provider="groq", api_key="gsk_fake_test_key_123456", model_name="openai/gpt-oss-20b")
        res = await gw._call_openai_compatible(
            cfg=cfg,
            messages=[{"role": "user", "content": "Return JSON"}],
            temperature=0.0,
            json_mode=True,
            tools=None,
        )
        assert len(seen_payloads) == 2
        assert "response_format" in seen_payloads[0]
        assert "response_format" not in seen_payloads[1]
        assert res.content == '{"status": "ok"}'
    finally:
        gw_mod.httpx.AsyncClient = orig_client


def test_bug08_bug10_reviewer_diff_rule_and_policy_honors_workspace_override():
    from agents.reviewer.agent import _SYSTEM_PROMPT as REV_PROMPT
    from database.models.governance import WorkspacePolicy
    from orchestration.policies.risk_matrix import PolicyEngine

    assert "Unified diffs use" in REV_PROMPT

    engine = PolicyEngine()
    auto_wp = WorkspacePolicy(
        organization_id="org-pol",
        require_approval_for_commits=False,
        require_approval_for_pull_requests=False,
    )
    needs, _, _ = engine.evaluate_execution("create_pull_request", "standard", auto_wp, ["README.md"])
    assert needs is False
    # Sensitive paths MUST still require approval even when PR approval is off
    needs_sec, _, _ = engine.evaluate_execution("create_pull_request", "standard", auto_wp, ["services/api/auth.py"])
    assert needs_sec is True
    # Strict policy MUST still require approval
    needs_strict, _, _ = engine.evaluate_execution("create_pull_request", "strict", auto_wp, ["README.md"])
    assert needs_strict is True


@pytest.mark.asyncio
async def test_bug12_daily_rpd_429_fails_over_without_sleeping():
    import integrations.llm.gateway as gw_mod
    from integrations.llm.gateway import ModelGateway, NonRetryableProviderError, ProviderConfig

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"message": "Rate limit reached on requests per day (RPD): Limit 100, Used 100"}},
        )

    orig_client = gw_mod.httpx.AsyncClient

    class PatchedClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(transport=httpx.MockTransport(handler))

    gw_mod.httpx.AsyncClient = PatchedClient
    try:
        gw = ModelGateway(provider="groq", model_name="openai/gpt-oss-20b")
        cfg = ProviderConfig(provider="groq", api_key="gsk_fake_test_key_123456", model_name="openai/gpt-oss-20b")
        with pytest.raises(NonRetryableProviderError, match="RPD"):
            await gw._call_openai_compatible(
                cfg=cfg,
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.0,
                json_mode=False,
                tools=None,
            )
    finally:
        gw_mod.httpx.AsyncClient = orig_client


def test_rem01_production_startup_fail_closed_and_localhost_guards():
    valid_prod = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        SECRET_KEY="prod-super-strong-secret-key-at-least-32-chars-ok",
        JWT_SECRET_KEY="prod-jwt-super-strong-secret-key-at-least-32-chars",
        ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        FRONTEND_URL="https://aegis-code-tau.vercel.app",
        BACKEND_URL="https://aegiscode-backend-dvt0.onrender.com",
        ALLOWED_ORIGINS='["https://aegis-code-tau.vercel.app"]',
        MONGODB_URI="mongodb+srv://cluster.mongodb.net/aegiscode",
        RUN_EMBEDDED_WORKER=False,
        SANDBOX_PROVIDER="e2b",
        E2B_API_KEY="e2b_live_key_placeholder_for_config_test",
        MODEL_API_KEY="gsk_live_key_placeholder_for_config_test",
    )
    valid_prod.validate_production_startup()
    assert valid_prod.check_production_config(strict_runtime=True)["healthy"] is True

    # Each mandatory security/runtime boundary must fail closed on startup
    bad_cases = [
        {"JWT_SECRET_KEY": None},
        {"ENCRYPTION_KEY": None},
        {"RUN_EMBEDDED_WORKER": True},
        {"FRONTEND_URL": "http://localhost:3000"},
        {"ALLOWED_ORIGINS": '["https://aegis-code-tau.vercel.app", "http://localhost:3000"]'},
        {"BACKEND_URL": "http://localhost:8000"},
        {"MONGODB_URI": "mongodb://localhost:27017"},
        {"SANDBOX_PROVIDER": "local_process"},
        {"E2B_API_KEY": None, "SANDBOX_API_KEY": None},
        {"MODEL_API_KEY": ""},
    ]
    for patch in bad_cases:
        candidate = valid_prod.model_copy(update=patch)
        with pytest.raises(RuntimeError, match="Unsafe or incomplete production configuration"):
            candidate.validate_production_startup()

    # Worker process omits HTTP/CORS origin env vars but still fails closed on crypto/DB/E2B/LLM
    worker_prod = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        SECRET_KEY="prod-super-strong-secret-key-at-least-32-chars-ok",
        JWT_SECRET_KEY="prod-jwt-super-strong-secret-key-at-least-32-chars",
        ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        MONGODB_URI="mongodb+srv://cluster.mongodb.net/aegiscode",
        RUN_EMBEDDED_WORKER=False,
        SANDBOX_PROVIDER="e2b",
        E2B_API_KEY="e2b_live_key_placeholder_for_config_test",
        MODEL_API_KEY="gsk_live_key_placeholder_for_config_test",
    )
    worker_prod.validate_production_startup(require_http_origins=False)
    for patch in (
        {"ENCRYPTION_KEY": None},
        {"RUN_EMBEDDED_WORKER": True},
        {"MONGODB_URI": "mongodb://localhost:27017"},
        {"SANDBOX_PROVIDER": "local_process"},
        {"E2B_API_KEY": None, "SANDBOX_API_KEY": None},
        {"MODEL_API_KEY": ""},
    ):
        with pytest.raises(RuntimeError, match="Unsafe or incomplete production configuration"):
            worker_prod.model_copy(update=patch).validate_production_startup(require_http_origins=False)


@pytest.mark.asyncio
async def test_rem05_runtime_agent_overrides_propagate_to_gateway_and_coder(tmp_path):
    db = await get_database()
    uid = uuid.uuid4().hex[:8]
    org_id = f"org-rt-ov-{uid}"
    task_id = f"t-rt-ov-{uid}"
    cfg_repo = AgentConfigRepository()
    repo = TaskRepository()
    captured_coder_args: dict = {}

    class _FakeGH:
        is_configured = False

        async def download_archive_files(self, repo_slug, branch, token):
            return "base-sha-ov", {"app.py": "def fn():\n    return 1\n", "test_app.py": "def test_fn():\n    assert True\n"}

    class _SpyCoder:
        async def execute_code_changes(
            self,
            *,
            model_provider=None,
            model_name=None,
            temperature=None,
            max_tokens=None,
            timeout_seconds=None,
            allowed_tools=None,
            **kwargs,
        ):
            captured_coder_args.update(
                {
                    "model_provider": model_provider,
                    "model_name": model_name,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "timeout_seconds": timeout_seconds,
                    "allowed_tools": allowed_tools,
                }
            )
            await kwargs["sandbox"].write_file(kwargs["workspace_id"], "app.py", "def fn():\n    return 2\n")
            return type(
                "CodingOut",
                (),
                {
                    "diff_summary": DiffSummary(
                        files_changed=1,
                        total_additions=1,
                        total_deletions=1,
                        files=[FileDiff(file_path="app.py", status="modified", additions=1, deletions=1, patch="+return 2")],
                    ),
                    "no_changes_needed": False,
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "provider_used": model_provider or "default",
                    "model_used": model_name or "default",
                    "runtime_used": "model_gateway",
                    "summary": "Updated fn",
                },
            )()

    class _SpySupervisor:
        async def assess_and_route(self, **kwargs):
            return (
                SupervisorDecision(
                    classification=TaskClassification.SMALL_BUG_FIX,
                    risk_level=RiskLevel.LOW,
                    feasible=True,
                    selected_agents=[AgentRole.PLANNER, AgentRole.CODER, AgentRole.SECURITY, AgentRole.REVIEWER],
                ),
                LLMUsage(provider="mock", model="mock"),
            )

        def verify_completion(self, **_kwargs):
            return True, "Verified"

    class _SpyPlanner:
        async def create_plan(self, gateway=None, **kwargs):
            assert gateway is not None
            assert gateway.primary.temperature == 0.35
            assert gateway.primary.max_tokens == 2048
            assert gateway.primary.timeout_seconds == 120
            return (
                TaskPlan(
                    goal="Override propagation",
                    summary="Verify runtime overrides",
                    impacted_files=["app.py"],
                    steps=[PlanStep(step_number=1, title="Edit", description="Edit app.py", assigned_agent=AgentRole.CODER)],
                ),
                LLMUsage(provider="mock", model="mock"),
            )

    class _SpySecurity:
        async def audit_diff(self, **kwargs):
            return SecurityResult(passed=True, risk_level="LOW", summary="Clean"), LLMUsage(provider="mock", model="mock")

    class _SpyReviewer:
        async def review_changes(self, **kwargs):
            return ReviewResult(status="approved", summary="LGTM", acceptance_criteria_met=True), LLMUsage(provider="mock", model="mock")

    try:
        await cfg_repo.update_agent_config(
            org_id,
            "planner",
            {"temperature": 0.35, "max_tokens": 2048, "timeout_seconds": 120},
        )
        await cfg_repo.update_agent_config(
            org_id,
            "coder",
            {
                "model_provider": "gemini",
                "model_name": "gemini-2.5-flash",
                "temperature": 0.25,
                "max_tokens": 4096,
                "timeout_seconds": 210,
            },
        )
        await WorkspacePolicyRepository().update_policy(
            org_id,
            {"require_approval_for_commits": True, "require_approval_for_pull_requests": True},
        )
        inst = await GitHubInstallationRepository().upsert(
            GitHubInstallation(
                organization_id=org_id,
                installation_id=-88,
                account_login="ov-tester",
                auth_type="pat",
                access_token="ghp_OverrideTestTokenValue12345678",
            )
        )
        target_repo = await RepositoryRepository().upsert_from_github(
            org_id,
            int(inst.installation_id),
            {"id": 888, "name": "ov-demo", "full_name": "ov-tester/demo", "owner": {"login": "ov-tester"}, "default_branch": "main"},
        )
        task = await repo.create(
            Task(
                id=task_id,
                organization_id=org_id,
                user_id="usr-ov",
                repository_id=target_repo.id,
                title="Verify agent runtime overrides",
                description="Test override propagation",
                status=TaskStatus.QUEUED,
                execution_policy="standard",
            )
        )
        runner = AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(base_workspaces_dir=str(tmp_path / "sb_ov")),
            github=_FakeGH(),
            supervisor=_SpySupervisor(),
            planner=_SpyPlanner(),
            coder=_SpyCoder(),
            security=_SpySecurity(),
            reviewer=_SpyReviewer(),
        )
        state = await runner.execute_task_workflow(task)
        assert state.status == TaskStatus.WAITING_FOR_APPROVAL
        assert captured_coder_args["model_provider"] == "gemini"
        assert captured_coder_args["model_name"] == "gemini-2.5-flash"
        assert captured_coder_args["temperature"] == 0.25
        assert captured_coder_args["max_tokens"] == 4096
        assert captured_coder_args["timeout_seconds"] == 210
    finally:
        for coll in (
            "tasks",
            "task_events",
            "agent_runs",
            "tool_calls",
            "task_steps",
            "task_artifacts",
            "approvals",
            "repositories",
            "github_installations",
            "workspace_policies",
            "agent_configs",
            "usage_records",
            "audit_logs",
        ):
            await db[coll].delete_many({"organization_id": org_id})


@pytest.mark.asyncio
async def test_security_archive_traversal_symlink_and_protected_branches():
    import io
    import zipfile
    from sandbox.policy import validate_sandbox_command
    from packages.shared.errors import SecurityBlockError

    # 1. Path traversal / symlink / .git archive entries must be blocked cleanly
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("org-repo-sha/safe.py", "print('ok')\n")
        zf.writestr("org-repo-sha/../../etc/passwd", "root:x:0:0\n")
        zf.writestr("org-repo-sha/.git/config", "[remote \"origin\"]\nurl=secret\n")
        sym_info = zipfile.ZipInfo("org-repo-sha/link_secret")
        sym_info.create_system = 3
        sym_info.external_attr = (0o120777 << 16)
        zf.writestr(sym_info, "/etc/shadow")
    zip_bytes = buf.getvalue()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/zipball/abc123"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(200, json={"object": {"sha": "abc123"}})

    import integrations.github.client as gh_mod

    orig_client = gh_mod.httpx.AsyncClient

    class PatchedClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(transport=httpx.MockTransport(handler))

    gh_mod.httpx.AsyncClient = PatchedClient
    try:
        client = GitHubAppClient(base_url="https://api.github.test")
        sha, files, manifest = await client.download_archive_with_manifest(
            "org/repo", "main", "tok", expected_sha="abc123"
        )
        assert sha == "abc123"
        assert list(files.keys()) == ["safe.py"]
        blocked_entries = [m for m in manifest if not m["hydratable"]]
        assert len(blocked_entries) == 3

        # 2. Protected branch names blocked even when base_branch is different
        with pytest.raises(GitHubIntegrationError, match="protected base branch"):
            await client.commit_and_push_branch(
                repo_slug="org/repo",
                token="tok",
                branch_name="main",
                base_branch="develop",
                expected_base_sha=None,
                commit_message="bypass attempt",
                modified_or_added_files={"README.md": "hi"},
            )
    finally:
        gh_mod.httpx.AsyncClient = orig_client

    # 3. Command validation: allows path substrings like tests/env or set.test while blocking env/set commands
    validate_sandbox_command("pytest tests/env/test_config.py")
    validate_sandbox_command("node --test test/set.test.mjs")
    for dangerous_cmd in ("env", "printenv", "/usr/bin/env python", "export TOKEN=1", "set"):
        with pytest.raises(SecurityBlockError):
            validate_sandbox_command(dangerous_cmd)
