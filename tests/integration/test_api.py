import uuid
import pytest
from database.models.repository import Repository
from database.repositories.repository_repository import RepositoryRepository
from database.repositories.task_repository import TaskRepository
from database.repositories.user_repository import OrganizationRepository, UserRepository


@pytest.mark.asyncio
async def test_api_health_and_probes(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    ready = await client.get("/ready")
    assert ready.status_code in (200, 503)
    data = ready.json()
    assert "database" in data
    assert "coder_runtime" in data
    assert "sandbox" in data

    # GitHub OAuth / App installation callback redirect verification
    cb = await client.get(
        "/api/github/callback?installation_id=777&setup_action=install&state=abc.sig",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert "/repositories" in cb.headers["location"]
    assert "installation_id=777" in cb.headers["location"]

    cfg = await client.get("/api/auth/config")
    assert cfg.status_code == 200
    cfg_data = cfg.json()
    assert "google_enabled" in cfg_data
    assert "google_client_valid" in cfg_data
    assert "google_client_secret" not in cfg_data


@pytest.mark.asyncio
async def test_auth_logout_google_forgery_and_tenant_isolation(client, monkeypatch):
    import services.api.routes.auth as auth_routes
    from packages.config.settings import get_settings

    uid_a = uuid.uuid4().hex[:8]
    uid_b = uuid.uuid4().hex[:8]
    email_a = f"usera_{uid_a}@example.com"
    email_b = f"userb_{uid_b}@example.com"

    # Reject weak passwords
    weak_resp = await client.post(
        "/api/auth/register",
        json={"email": email_a, "username": f"ua_{uid_a}", "password": "abc", "full_name": "Weak"},
    )
    assert weak_resp.status_code == 400

    # Register Org A user
    reg_a = await client.post(
        "/api/auth/register",
        json={"email": email_a, "username": f"ua_{uid_a}", "password": "Password123!", "full_name": "User A"},
    )
    assert reg_a.status_code == 201
    token_a = reg_a.json()["access_token"]
    org_a_id = reg_a.json()["user"]["organization_id"]
    user_a_id = reg_a.json()["user"]["id"]

    # Register Org B user
    reg_b = await client.post(
        "/api/auth/register",
        json={"email": email_b, "username": f"ub_{uid_b}", "password": "Password123!", "full_name": "User B"},
    )
    assert reg_b.status_code == 201
    token_b = reg_b.json()["access_token"]
    org_b_id = reg_b.json()["user"]["organization_id"]
    user_b_id = reg_b.json()["user"]["id"]

    # Reject forged Google OAuth request cleanly regardless of optional env Google OAuth toggle
    base_settings = get_settings()
    google_settings = base_settings.model_copy(
        update={"GOOGLE_CLIENT_ID": base_settings.GOOGLE_CLIENT_ID or "ci-test-google-client.apps.googleusercontent.com"}
    )
    monkeypatch.setattr(auth_routes, "get_settings", lambda: google_settings)

    forged_google = await client.post("/api/auth/google", json={"email": email_a})
    assert forged_google.status_code in (400, 401)

    forged_jwt = await client.post("/api/auth/google", json={"credential": "header.payload.invalidsig"})
    assert forged_jwt.status_code == 401

    # Seed a repository inside Org A
    repo_repo = RepositoryRepository()
    repo_a = await repo_repo.create(
        Repository(
            organization_id=org_a_id,
            full_name=f"orga/repo-{uid_a}",
            name=f"repo-{uid_a}",
            owner_login="orga",
            default_branch="main",
            private=False,
        )
    )

    try:
        # Org A creates task
        create_resp = await client.post(
            "/api/tasks",
            headers={"Authorization": f"Bearer {token_a}"},
            json={
                "repository_id": repo_a.id,
                "title": "Add API input validation",
                "description": "Validate query limits cleanly.",
                "branch": "main",
            },
        )
        assert create_resp.status_code == 201
        task_id = create_resp.json()["id"]
        assert create_resp.json()["status"] == "QUEUED"
        assert create_resp.json()["target_branch"] == "main"

        # Cross-tenant blocks: User B cannot read Org A, Repo A, or Task A
        assert (
            await client.get(
                f"/api/organizations/{org_a_id}",
                headers={"Authorization": f"Bearer {token_b}"},
            )
        ).status_code == 403

        assert (
            await client.get(
                f"/api/tasks/{task_id}",
                headers={"Authorization": f"Bearer {token_b}"},
            )
        ).status_code == 403

        assert (
            await client.post(
                "/api/tasks",
                headers={"Authorization": f"Bearer {token_b}"},
                json={
                    "repository_id": repo_a.id,
                    "title": "Cross tenant hijack",
                    "description": "Should be rejected",
                },
            )
        ).status_code == 404

        # Policies update & readback
        pol_resp = await client.put(
            "/api/settings/policies",
            headers={"Authorization": f"Bearer {token_a}"},
            json={
                "require_plan_approval_for_high_risk": True,
                "require_approval_for_commits": True,
                "require_approval_for_pull_requests": True,
                "require_approval_for_commands": True,
                "require_approval_for_auth_or_security": True,
                "require_approval_for_schema_or_infra": True,
                "max_repair_attempts": 2,
                "max_tokens_per_task": 80000,
                "enforce_sandbox_isolation": True,
                "allow_sandbox_network": False,
            },
        )
        assert pol_resp.status_code == 200
        assert pol_resp.json()["max_repair_attempts"] == 2

        # Metrics strictly scoped to Org A
        metrics_a = await client.get("/api/metrics", headers={"Authorization": f"Bearer {token_a}"})
        assert metrics_a.status_code == 200
        assert metrics_a.json()["total_tasks"] >= 1

        # Token revocation on logout
        logout_resp = await client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token_a}"})
        assert logout_resp.status_code == 200
        revoked_me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token_a}"})
        assert revoked_me.status_code == 401
    finally:
        await TaskRepository().delete_many({"organization_id": org_a_id}) if hasattr(TaskRepository(), "delete_many") else None
        col = await TaskRepository()._col()
        await col.delete_many({"organization_id": {"$in": [org_a_id, org_b_id]}})
        await repo_repo.delete(repo_a.id)
        await OrganizationRepository().delete(org_a_id)
        await OrganizationRepository().delete(org_b_id)
        await UserRepository().delete(user_a_id)
        await UserRepository().delete(user_b_id)


@pytest.mark.asyncio
async def test_api_audit_regressions(client, monkeypatch):
    """Regression coverage for audit findings: regex escaping, PAT 400 vs 401, OAuth None guard, VIEWER RBAC, model key."""
    from unittest.mock import MagicMock
    from database.models.task import UsageRecord
    from database.models.user import Membership
    from database.repositories.telemetry_repository import UsageRecordRepository
    from database.repositories.user_repository import MembershipRepository
    from packages.config.settings import get_settings
    from packages.shared.constants import OrganizationRole
    from services.api.routes import auth as auth_routes
    from services.api.routes import github as github_routes

    uid = uuid.uuid4().hex[:8]
    reg_owner = await client.post(
        "/api/auth/register",
        json={
            "email": f"reg_owner_{uid}@example.com",
            "username": f"regowner_{uid}",
            "password": "RegAuditPass123!",
            "full_name": "Reg Owner",
        },
    )
    assert reg_owner.status_code == 201
    owner_tok = reg_owner.json()["access_token"]
    owner_id = reg_owner.json()["user"]["id"]
    org_id = reg_owner.json()["user"]["organization_id"]

    reg_viewer = await client.post(
        "/api/auth/register",
        json={
            "email": f"reg_viewer_{uid}@example.com",
            "username": f"regviewer_{uid}",
            "password": "RegAuditPass123!",
            "full_name": "Reg Viewer",
        },
    )
    assert reg_viewer.status_code == 201
    viewer_id = reg_viewer.json()["user"]["id"]
    viewer_org_id = reg_viewer.json()["user"]["organization_id"]

    # Move viewer user cleanly into owner's org as VIEWER (single workspace membership)
    m_col = await MembershipRepository()._col()
    await m_col.delete_many({"user_id": viewer_id})
    await OrganizationRepository().delete(viewer_org_id)
    await MembershipRepository().create(
        Membership(organization_id=org_id, user_id=viewer_id, role=OrganizationRole.VIEWER)
    )
    viewer_hdr = {"Authorization": f"Bearer {reg_viewer.json()['access_token']}"}
    owner_hdr = {"Authorization": f"Bearer {owner_tok}"}

    repo = await RepositoryRepository().create(
        Repository(
            organization_id=org_id,
            github_installation_id=777,
            full_name=f"reg-org/demo-{uid}",
            name=f"demo-{uid}",
            owner_login="reg-org",
            default_branch="main",
        )
    )
    usage_rec = await UsageRecordRepository().create(
        UsageRecord(
            organization_id=org_id,
            user_id=owner_id,
            task_id="t-reg",
            agent="coder",
            provider="gemini",
            model_name="gemini/gemini-3.1-flash-lite-preview",
            input_tokens=100,
            output_tokens=50,
            total_tokens=150,
            cost_usd=0.0001,
        )
    )

    try:
        # 1. GOOGLE_CLIENT_ID = None must not crash /api/auth/config and must return 503 on google auth
        base_settings = get_settings()
        patched_settings = base_settings.model_copy(update={"GOOGLE_CLIENT_ID": None})
        monkeypatch.setattr(auth_routes, "get_settings", lambda: patched_settings)
        cfg_resp = await client.get("/api/auth/config")
        assert cfg_resp.status_code == 200
        assert cfg_resp.json()["google_enabled"] is False
        g_resp = await client.post("/api/auth/google", json={"credential": "fake.jwt.token"})
        assert g_resp.status_code == 503

        # 2. Invalid regex metacharacters in ?search=[invalid must return 200 (not 500)
        for ep in ("/api/repositories", "/api/tasks", "/api/history"):
            r = await client.get(f"{ep}?search=[invalid", headers=owner_hdr)
            assert r.status_code == 200, f"{ep} crashed with {r.status_code}"

        # 3. Invalid GitHub PAT returns 400 (not 401), so client session is never cleared
        mock_gh_resp = MagicMock(status_code=401, text='{"message":"Bad credentials"}', headers={})

        class _MockGHClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, *args, **kwargs):
                return mock_gh_resp

        monkeypatch.setattr(github_routes.httpx, "AsyncClient", lambda *a, **kw: _MockGHClient())
        pat_resp = await client.post("/api/github/pat/connect", headers=owner_hdr, json={"personal_access_token": "ghp_invalid_token_12345"})
        assert pat_resp.status_code == 400

        # 4. VIEWER role cannot mutate tasks, repo syncs, or PAT connections
        v_task = await client.post(
            "/api/tasks",
            headers=viewer_hdr,
            json={"repository_id": repo.id, "title": "Viewer forbidden", "description": "Should be 403", "branch": "main"},
        )
        assert v_task.status_code == 403
        v_sync = await client.post("/api/repositories/sync", headers=viewer_hdr)
        assert v_sync.status_code == 403
        v_pat = await client.post("/api/github/pat/connect", headers=viewer_hdr, json={"personal_access_token": "ghp_invalid_token_12345"})
        assert v_pat.status_code == 403

        # 5. Usage by_model key avoids duplicated "gemini/gemini/" prefix
        u_resp = await client.get("/api/usage", headers=owner_hdr)
        assert u_resp.status_code == 200
        by_model = u_resp.json()["by_model"]
        assert "gemini/gemini-3.1-flash-lite-preview" in by_model
        assert "gemini/gemini/gemini-3.1-flash-lite-preview" not in by_model
    finally:
        await UsageRecordRepository().delete(usage_rec.id)
        await RepositoryRepository().delete(repo.id)
        m_col = await MembershipRepository()._col()
        await m_col.delete_many({"user_id": {"$in": [owner_id, viewer_id]}})
        await OrganizationRepository().delete(org_id)
        await OrganizationRepository().delete(viewer_org_id)
        await UserRepository().delete(owner_id)
        await UserRepository().delete(viewer_id)
