"""Integration tests for REM-01, REM-02, REM-05, REM-06, and REM-08 API & workflow contracts."""
from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from database.connection import close_database, get_database, init_database
from database.models.repository import Repository
from database.models.task import Task
from database.models.user import Membership
from database.repositories.repository_repository import RepositoryRepository
from database.repositories.task_repository import TaskRepository
from database.repositories.user_repository import MembershipRepository
from integrations.llm.gateway import LLMUsage
from orchestration.graph.workflow import AegisWorkflowRunner
from packages.shared.constants import OrganizationRole, TaskStatus
from sandbox.local.process_sandbox import LocalProcessSandbox
from services.api.main import app


async def _cleanup_orgs(org_ids: list[str], user_ids: list[str]) -> None:
    db = await get_database()
    if org_ids:
        for coll in (
            "organizations",
            "memberships",
            "agent_configs",
            "workspace_policies",
            "github_installations",
            "repositories",
            "tasks",
            "task_events",
            "agent_runs",
            "tool_calls",
            "task_steps",
            "approvals",
            "pull_requests",
            "audit_logs",
            "usage_records",
        ):
            await db[coll].delete_many({"organization_id": {"$in": org_ids}})
        await db["organizations"].delete_many({"_id": {"$in": org_ids}})
    if user_ids:
        await db["users"].delete_many({"_id": {"$in": user_ids}})


@pytest.mark.asyncio
async def test_rem01_rem08_multi_org_isolation_rbac_and_agent_api():
    await init_database()
    created_orgs: list[str] = []
    created_users: list[str] = []
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
            # 1. REM-01 Health & unauthenticated route protection & CORS
            h = await client.get("/health")
            assert h.status_code == 200
            assert h.json()["version"] == "2.0.0"

            rdy = await client.get("/ready")
            assert rdy.json()["version"] == "2.0.0"
            assert "config_health" in rdy.json()

            assert (await client.get("/api/metrics")).status_code == 401
            assert (await client.get("/api/agents")).status_code == 401

            cors_bad = await client.options(
                "/api/metrics",
                headers={"Origin": "https://evil-untrusted.example", "Access-Control-Request-Method": "GET"},
            )
            assert "access-control-allow-origin" not in {k.lower(): v for k, v in cors_bad.headers.items()}

            cors_ok = await client.options(
                "/api/metrics",
                headers={
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "Authorization, X-Organization-Id",
                },
            )
            assert cors_ok.headers.get("access-control-allow-origin") == "http://localhost:3000"

            # 2. Register User A (gets Org A) and User B (gets Org C)
            uid_a = uuid.uuid4().hex[:8]
            uid_b = uuid.uuid4().hex[:8]
            reg_a = await client.post(
                "/api/auth/register",
                json={"email": f"usera-{uid_a}@example.com", "password": "StrongPassword!123", "full_name": "User A"},
            )
            assert reg_a.status_code == 201
            tok_a = reg_a.json()["access_token"]
            org_a = reg_a.json()["user"]["organization_id"]
            created_orgs.append(org_a)
            created_users.append(reg_a.json()["user"]["id"])

            reg_b = await client.post(
                "/api/auth/register",
                json={"email": f"userb-{uid_b}@example.com", "password": "StrongPassword!123", "full_name": "User B"},
            )
            assert reg_b.status_code == 201
            tok_b = reg_b.json()["access_token"]
            org_c = reg_b.json()["user"]["organization_id"]
            created_orgs.append(org_c)
            created_users.append(reg_b.json()["user"]["id"])

            # 3. User A creates Org B and switches cleanly via X-Organization-Id
            create_org_b = await client.post(
                "/api/organizations",
                headers={"Authorization": f"Bearer {tok_a}"},
                json={"name": f"Org B {uid_a}"},
            )
            assert create_org_b.status_code == 201
            org_b = create_org_b.json()["id"]
            created_orgs.append(org_b)

            orgs_a = await client.get("/api/organizations", headers={"Authorization": f"Bearer {tok_a}"})
            assert orgs_a.status_code == 200
            assert {o["id"] for o in orgs_a.json()} >= {org_a, org_b}
            assert org_c not in {o["id"] for o in orgs_a.json()}

            # Seed repo + task in Org B ONLY
            repo_b = await RepositoryRepository().create(
                Repository(
                    organization_id=org_b,
                    github_repo_id=990011,
                    name="orgb-repo",
                    full_name="orgb/repo",
                    owner_login="orgb",
                    default_branch="main",
                )
            )
            t_b_resp = await client.post(
                "/api/tasks",
                headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_b},
                json={
                    "repository_id": repo_b.id,
                    "title": "Org B Isolated Task",
                    "description": "Must only exist inside Org B.",
                },
            )
            assert t_b_resp.status_code == 201
            task_b_id = t_b_resp.json()["id"]
            assert t_b_resp.json()["organization_id"] == org_b

            # Visible under Org B
            list_b = await client.get("/api/tasks", headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_b})
            assert any(t["id"] == task_b_id for t in list_b.json())

            # Invisible under Org A
            list_a = await client.get("/api/tasks", headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_a})
            assert not any(t["id"] == task_b_id for t in list_a.json())

            # TaskEvent documents must persist organization_id
            ev_resp = await client.get(
                f"/api/tasks/{task_b_id}/events",
                headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_b},
            )
            assert ev_resp.status_code == 200
            assert len(ev_resp.json()) >= 1
            assert all(ev["organization_id"] == org_b for ev in ev_resp.json())

            # Injecting arbitrary X-Organization-Id (Org C belonging to User B) returns 403
            idor_resp = await client.get(
                "/api/tasks",
                headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_c},
            )
            assert idor_resp.status_code == 403

            # Cross-tenant direct task lookup by User B in Org C returns 403
            b_lookup = await client.get(
                f"/api/tasks/{task_b_id}",
                headers={"Authorization": f"Bearer {tok_b}", "X-Organization-Id": org_c},
            )
            assert b_lookup.status_code == 403

            # SSE stream rejects unauthorized org_id query override with 403
            sse_bad = await client.get(
                f"/api/tasks/{task_b_id}/events/stream",
                params={"token": tok_a, "org_id": org_c},
            )
            assert sse_bad.status_code == 403

            # 4. REM-05 /api/agents bypass prevention & override persistence
            agents_resp = await client.get(
                "/api/agents",
                headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_b},
            )
            assert agents_resp.status_code == 200
            sec_item = next(a for a in agents_resp.json()["agents"] if a["role"] == "security")
            assert sec_item["mandatory"] is True

            # Attempting to disable mandatory gates via API must fail with 400
            for role in ("security", "reviewer", "coder", "supervisor"):
                block_resp = await client.put(
                    f"/api/agents/{role}",
                    headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_b},
                    json={"enabled": False},
                )
                assert block_resp.status_code == 400

            # Disabling optional researcher & overriding planner params succeeds and isolates per-org
            upd_res = await client.put(
                "/api/agents/researcher",
                headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_b},
                json={"enabled": False},
            )
            assert upd_res.status_code == 200
            assert upd_res.json()["enabled"] is False

            bad_prov = await client.put(
                "/api/agents/planner",
                headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": org_b},
                json={"model_provider": "nonexistent_llm", "model_name": "x"},
            )
            assert bad_prov.status_code == 400

            # 5. VIEWER role cannot mutate policies or agent configs
            viewer_uid = uuid.uuid4().hex[:8]
            reg_v = await client.post(
                "/api/auth/register",
                json={"email": f"viewer-{viewer_uid}@example.com", "password": "StrongPassword!123"},
            )
            assert reg_v.status_code == 201
            viewer_id = reg_v.json()["user"]["id"]
            created_users.append(viewer_id)
            created_orgs.append(reg_v.json()["user"]["organization_id"])
            await MembershipRepository().create(
                Membership(organization_id=org_b, user_id=viewer_id, role=OrganizationRole.VIEWER)
            )
            tok_v = reg_v.json()["access_token"]
            v_mut = await client.put(
                "/api/agents/planner",
                headers={"Authorization": f"Bearer {tok_v}", "X-Organization-Id": org_b},
                json={"temperature": 0.5},
            )
            assert v_mut.status_code == 403
    finally:
        await _cleanup_orgs(created_orgs, created_users)
        await close_database()


@pytest.mark.asyncio
async def test_rem02_pat_route_lifecycle_with_mocked_github():
    await init_database()
    created_orgs: list[str] = []
    created_users: list[str] = []
    import integrations.github.client as gh_client_mod
    import services.api.routes.github as gh_route_mod

    orig_route_async_client = gh_route_mod.httpx.AsyncClient
    orig_client_async_client = gh_client_mod.httpx.AsyncClient

    fake_repos = [
        {
            "id": 5001,
            "name": "repo-one",
            "full_name": "octo/repo-one",
            "owner": {"login": "octo"},
            "default_branch": "main",
            "private": True,
            "permissions": {"pull": True, "push": True},
        },
        {
            "id": 5002,
            "name": "repo-two",
            "full_name": "octo/repo-two",
            "owner": {"login": "octo"},
            "default_branch": "main",
            "private": False,
            "permissions": {"pull": True, "push": True},
        },
    ]
    mode = {"state": "valid"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if mode["state"] == "revoked":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if path.endswith("/user"):
            return httpx.Response(200, json={"id": 4242, "login": "octo", "type": "User"})
        if path.endswith("/user/repos"):
            if mode["state"] == "readonly":
                return httpx.Response(
                    200,
                    json=[{**fake_repos[0], "permissions": {"pull": True, "push": False}}],
                )
            if mode["state"] == "pruned":
                return httpx.Response(200, json=[fake_repos[0]])
            return httpx.Response(200, json=fake_repos)
        return httpx.Response(404, json={"message": "Not Found"})

    class PatchedClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(transport=httpx.MockTransport(handler))

    gh_route_mod.httpx.AsyncClient = PatchedClient
    gh_client_mod.httpx.AsyncClient = PatchedClient

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
            uid = uuid.uuid4().hex[:8]
            reg = await client.post(
                "/api/auth/register",
                json={"email": f"pat-{uid}@example.com", "password": "StrongPassword!123"},
            )
            assert reg.status_code == 201
            tok = reg.json()["access_token"]
            org_id = reg.json()["user"]["organization_id"]
            created_orgs.append(org_id)
            created_users.append(reg.json()["user"]["id"])

            # Revoked token fails with 400
            mode["state"] = "revoked"
            bad_res = await client.post(
                "/api/github/pat/connect",
                headers={"Authorization": f"Bearer {tok}"},
                json={"personal_access_token": "github_pat_revoked_1234567890"},
            )
            assert bad_res.status_code == 400

            # Read-only fine-grained token fails with 400
            mode["state"] = "readonly"
            ro_res = await client.post(
                "/api/github/pat/connect",
                headers={"Authorization": f"Bearer {tok}"},
                json={"personal_access_token": "github_pat_readonly_1234567890"},
            )
            assert ro_res.status_code == 400

            # Valid read/write PAT succeeds and NEVER exposes token in JSON response
            mode["state"] = "valid"
            secret_pat = "github_pat_ValidReadWriteToken999999"
            ok_res = await client.post(
                "/api/github/pat/connect",
                headers={"Authorization": f"Bearer {tok}"},
                json={"personal_access_token": secret_pat},
            )
            assert ok_res.status_code == 200
            assert secret_pat not in ok_res.text
            assert ok_res.json()["synced_count"] == 2
            inst_id = ok_res.json()["installation"]["installation_id"]

            # Sync after revoking access on repo-two prunes stale repo
            mode["state"] = "pruned"
            sync_res = await client.post(
                f"/api/github/installations/{inst_id}/sync",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert sync_res.status_code == 200
            assert sync_res.json()["synced_count"] == 1
            repos_list = await client.get("/api/repositories", headers={"Authorization": f"Bearer {tok}"})
            assert len(repos_list.json()) == 1

            # Disconnect removes installation & repositories
            disc = await client.delete(
                f"/api/github/installations/{inst_id}",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert disc.status_code == 200
            repos_after = await client.get("/api/repositories", headers={"Authorization": f"Bearer {tok}"})
            assert repos_after.json() == []
    finally:
        gh_route_mod.httpx.AsyncClient = orig_route_async_client
        gh_client_mod.httpx.AsyncClient = orig_client_async_client
        await _cleanup_orgs(created_orgs, created_users)
        await close_database()


@pytest.mark.asyncio
async def test_rem04_worker_shutdown_cancel_marks_pending_recovery(tmp_path):
    await init_database()
    org_id = f"org-shut-{uuid.uuid4().hex[:6]}"
    try:
        task_repo = TaskRepository()
        task = await task_repo.create(
            Task(
                id=f"t-shut-{uuid.uuid4().hex[:6]}",
                organization_id=org_id,
                user_id="user-1",
                repository_id="missing-repo",
                title="Shutdown Test",
                description="Simulate SIGTERM during execution",
                status=TaskStatus.QUEUED,
                locked_by="w1",
            )
        )

        entered = asyncio.Event()

        class HangingSupervisor:
            async def assess_and_route(self, **_kwargs):
                entered.set()
                await asyncio.sleep(5)
                return None, LLMUsage()

        runner = AegisWorkflowRunner()
        runner.supervisor = HangingSupervisor()
        runner._get_sandbox = lambda allow_network=False: LocalProcessSandbox(base_workspaces_dir=str(tmp_path / "sb"))
        exec_task = asyncio.create_task(runner.execute_task_workflow(task))
        await asyncio.wait_for(entered.wait(), timeout=15.0)
        await asyncio.sleep(0.05)
        exec_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await exec_task

        reloaded = await task_repo.get_by_id(task.id, organization_id=org_id)
        assert reloaded is not None
        assert reloaded.status != TaskStatus.CANCELLED
        assert reloaded.pending_recovery is True
        assert reloaded.locked_by is None
    finally:
        await _cleanup_orgs([org_id], [])
        await close_database()


@pytest.mark.asyncio
async def test_rem02_and_sec_jwt_expiry_and_github_state_forgery(monkeypatch):
    from datetime import timedelta
    from packages.config.settings import get_settings
    from packages.shared.auth import create_access_token
    from database.models.repository import GitHubInstallation
    from database.repositories.repository_repository import GitHubInstallationRepository
    import services.api.routes.github as gh_routes

    await init_database()
    created_orgs: list[str] = []
    created_users: list[str] = []
    inst_id_claimed = 884422
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
            uid = uuid.uuid4().hex[:8]
            reg_a = await client.post(
                "/api/auth/register",
                json={"email": f"sec-a-{uid}@example.com", "password": "StrongPassword!123"},
            )
            assert reg_a.status_code == 201
            tok_a = reg_a.json()["access_token"]
            org_a = reg_a.json()["user"]["organization_id"]
            user_a = reg_a.json()["user"]["id"]
            created_orgs.append(org_a)
            created_users.append(user_a)

            reg_b = await client.post(
                "/api/auth/register",
                json={"email": f"sec-b-{uid}@example.com", "password": "StrongPassword!123"},
            )
            assert reg_b.status_code == 201
            tok_b = reg_b.json()["access_token"]
            org_b = reg_b.json()["user"]["organization_id"]
            created_orgs.append(org_b)
            created_users.append(reg_b.json()["user"]["id"])

            # 1. Expired JWT must be rejected with 401
            expired_tok = create_access_token(
                {"sub": user_a, "email": f"sec-a-{uid}@example.com", "org_id": org_a},
                expires_delta=timedelta(seconds=-30),
            )
            assert (await client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired_tok}"})).status_code == 401

            # 2. Forged state token on /api/github/installations/register must return 403
            forged_resp = await client.post(
                "/api/github/installations/register",
                headers={"Authorization": f"Bearer {tok_a}"},
                json={"installation_id": inst_id_claimed, "state": "forged.invalidsig"},
            )
            assert forged_resp.status_code == 403

            # 3. In production mode, missing state token must fail closed with 400
            prod_cfg = get_settings().model_copy(
                update={
                    "ENVIRONMENT": "production",
                    "SECRET_KEY": "prod-super-strong-secret-key-at-least-32-chars-ok",
                    "FRONTEND_URL": "https://aegis-code-tau.vercel.app",
                }
            )
            monkeypatch.setattr(gh_routes, "get_settings", lambda: prod_cfg)
            missing_state = await client.post(
                "/api/github/installations/register",
                headers={"Authorization": f"Bearer {tok_a}"},
                json={"installation_id": inst_id_claimed},
            )
            assert missing_state.status_code == 400
            monkeypatch.undo()

            # 4. Cross-tenant installation hijack must fail closed with 403
            await GitHubInstallationRepository().upsert(
                GitHubInstallation(
                    organization_id=org_a,
                    installation_id=inst_id_claimed,
                    account_login="org-a-owner",
                    auth_type="app",
                )
            )
            hijack = await client.post(
                "/api/github/installations/register",
                headers={"Authorization": f"Bearer {tok_b}"},
                json={"installation_id": inst_id_claimed},
            )
            assert hijack.status_code == 403
    finally:
        await _cleanup_orgs(created_orgs, created_users)
        await close_database()
