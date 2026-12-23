"""End-to-End Verification: User -> API -> MongoDB -> DurableWorker -> Sandbox -> Review -> Approval -> Branch/Commit/PR."""
import uuid
import pytest
from httpx import ASGITransport, AsyncClient

from database.models.repository import GitHubInstallation, Repository
from database.repositories.repository_repository import GitHubInstallationRepository, RepositoryRepository
from database.repositories.telemetry_repository import WorkspacePolicyRepository
from database.repositories.user_repository import OrganizationRepository, UserRepository
from orchestration.graph.workflow import AegisWorkflowRunner
from packages.shared.constants import TaskStatus
from sandbox.local.process_sandbox import LocalProcessSandbox
from services.api.main import app
from services.worker.main import DurableWorker
from tests.integration.test_workflow import (
    FakeCoder,
    FakeGitHubClient,
    FakePlanner,
    FakeReviewer,
    FakeSecurityAgent,
    FakeSupervisor,
    FakeResearcher,
)


@pytest.mark.asyncio
async def test_e2e_api_worker_sandbox_approval_and_pr(monkeypatch):
    transport = ASGITransport(app=app)
    uid = uuid.uuid4().hex[:8]
    email = f"e2e_{uid}@aegiscode.ai"

    gh = FakeGitHubClient(
        files={
            "app.py": "def multiply(a, b):\n    return a + b\n",
            "test_app.py": "from app import multiply\n\ndef test_mul():\n    assert multiply(3, 4) == 12\n",
        }
    )

    class _PatchedCoder(FakeCoder):
        async def execute_code_changes(self, sandbox, workspace_id, **kwargs):
            await sandbox.write_file(workspace_id, "app.py", "def multiply(a, b):\n    return a * b\n")
            diff = await sandbox.collect_diff(workspace_id)
            from packages.contracts.models import CodingResult
            return CodingResult(
                summary="Implemented multiply.",
                modified_files=[f.file_path for f in diff.files],
                diff_summary=diff,
                runtime_used="openhands",
                input_tokens=20,
                output_tokens=30,
            )

    from agents.tester.agent import TestingAgent

    def _build_runner(*_args, **_kwargs):
        return AegisWorkflowRunner(
            sandbox=LocalProcessSandbox(),
            github=gh,
            supervisor=FakeSupervisor(
                decision=FakeSupervisor().decision.model_copy(
                    update={"requires_execution_approval": True}
                )
            ),
            researcher=FakeResearcher(),
            planner=FakePlanner(),
            coder=_PatchedCoder(),
            tester=TestingAgent(),
            security=FakeSecurityAgent(),
            reviewer=FakeReviewer(),
        )

    monkeypatch.setattr("services.worker.main.AegisWorkflowRunner", _build_runner)

    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. User Signup
        reg = await ac.post(
            "/api/auth/register",
            json={"email": email, "username": f"e2e_{uid}", "password": "StrongPassword9!", "full_name": "E2E Dev"},
        )
        assert reg.status_code == 201
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        user_id = reg.json()["user"]["id"]
        org_id = reg.json()["user"]["organization_id"]

        # Seed workspace repo + installation + PR approval policy
        await WorkspacePolicyRepository().update_policy(
            org_id,
            {"require_approval_for_pull_requests": True, "require_approval_for_commits": False},
        )
        inst = await GitHubInstallationRepository().upsert(
            GitHubInstallation(
                organization_id=org_id,
                installation_id=-777123,
                account_login="e2e-org",
                auth_type="pat",
                access_token="ghp_e2e_pat_secret_1234567890",
            )
        )
        repo = await RepositoryRepository().create(
            Repository(
                organization_id=org_id,
                full_name="e2e-org/math-lib",
                name="math-lib",
                owner_login="e2e-org",
                default_branch="main",
                github_installation_id=inst.installation_id,
            )
        )

        try:
            # 2. Create engineering task via API
            t_resp = await ac.post(
                "/api/tasks",
                headers=headers,
                json={
                    "repository_id": repo.id,
                    "title": "Fix multiply operator",
                    "description": "Change multiply(a, b) from addition to multiplication.",
                    "branch": "main",
                    "acceptance_criteria": ["multiply(3, 4) == 12", "pytest passes"],
                },
            )
            assert t_resp.status_code == 201
            task_id = t_resp.json()["id"]

            # 3. Worker claims & runs up to WAITING_FOR_APPROVAL
            worker = DurableWorker(worker_id="e2e-worker-1")
            claimed_1 = await worker.claim_next_task(task_id=task_id)
            assert claimed_1 is not None
            await worker.process_task(claimed_1)

            mid_task = await ac.get(f"/api/tasks/{task_id}", headers=headers)
            assert mid_task.status_code == 200
            assert mid_task.json()["status"] == TaskStatus.WAITING_FOR_APPROVAL.value
            assert mid_task.json()["test_results"]["passed"] is True
            assert mid_task.json()["diff"]["files_changed"] == 1

            # 4. Human approves PR creation via Approval Center API
            approvals = await ac.get("/api/approvals?status=pending", headers=headers)
            assert approvals.status_code == 200
            pending_list = [a for a in approvals.json() if a["task_id"] == task_id]
            assert len(pending_list) == 1
            approve_resp = await ac.post(
                f"/api/approvals/{pending_list[0]['id']}/approve",
                headers=headers,
                json={"reason": "E2E test verified clean diff and passing tests."},
            )
            assert approve_resp.status_code == 200
            assert approve_resp.json()["task_status"] == TaskStatus.CREATING_BRANCH.value

            # 5. Worker resumes from CREATING_BRANCH -> COMPLETED -> Real PR record
            claimed_2 = await worker.claim_next_task(task_id=task_id)
            assert claimed_2 is not None
            await worker.process_task(claimed_2)

            done_task = await ac.get(f"/api/tasks/{task_id}", headers=headers)
            assert done_task.status_code == 200
            body = done_task.json()
            assert body["status"] == TaskStatus.COMPLETED.value
            assert body["pull_request_number"] == 42
            assert body["pull_request_url"] == "https://github.com/e2e-org/math-lib/pull/42"

            prs = await ac.get("/api/pull-requests", headers=headers)
            assert any(p["task_id"] == task_id and p["pr_number"] == 42 for p in prs.json())

            runs = await ac.get(f"/api/tasks/{task_id}/runs", headers=headers)
            assert len(runs.json()) >= 4

            usage = await ac.get("/api/usage", headers=headers)
            assert usage.json()["total_tokens"] > 0
        finally:
            from database.connection import get_database
            db = await get_database()
            for col in (
                "tasks", "task_events", "task_steps", "agent_runs", "tool_calls",
                "usage_records", "approvals", "pull_requests", "audit_logs",
                "repositories", "github_installations", "workspace_policies",
                "agent_configs", "task_artifacts",
            ):
                await db[col].delete_many({"organization_id": org_id})
            await OrganizationRepository().delete(org_id)
            await UserRepository().delete(user_id)
