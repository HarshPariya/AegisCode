"""End-to-End & Integration Acceptance Tests covering Scenarios A through K for Full Repository Health Audit."""
from __future__ import annotations

import uuid
from typing import Dict, List, Optional

import pytest
from httpx import ASGITransport, AsyncClient

from agents.coder.agent import CodingAgent
from agents.planner.agent import PlannerAgent
from agents.repair.agent import RepairAgent
from agents.researcher.agent import ResearchAgent
from agents.reviewer.agent import ReviewAgent
from agents.security.agent import SecurityAgent
from agents.supervisor.agent import SupervisorAgent
from agents.tester.agent import TestingAgent
from database.connection import get_database
from database.models.repository import GitHubInstallation, Repository
from database.models.user import Membership
from database.repositories.repository_repository import GitHubInstallationRepository, RepositoryRepository
from database.repositories.telemetry_repository import WorkspacePolicyRepository
from database.repositories.user_repository import MembershipRepository, OrganizationRepository, UserRepository
from integrations.llm.gateway import LLMUsage, ModelGateway
from orchestration.graph.workflow import AegisWorkflowRunner
from packages.contracts.models import CodingResult, ReviewResult, SecurityResult
from packages.shared.constants import OrganizationRole, RiskLevel, TaskStatus
from packages.shared.errors import ModelExecutionError
from sandbox.local.process_sandbox import LocalProcessSandbox
from services.api.main import app
from services.worker.main import DurableWorker
from tests.integration.test_workflow import FakeGitHubClient


class _ScriptedAuditCoder(CodingAgent):
    """Deterministic sandbox coder writing controlled patches for acceptance scenarios."""

    def __init__(self, patches: Dict[str, str], summary: str = "Applied root-cause repair."):
        super().__init__()
        self.patches = patches
        self.summary_text = summary
        self.calls = 0

    async def execute_code_changes(self, sandbox, workspace_id, **kwargs):
        self.calls += 1
        for rel_path, content in self.patches.items():
            await sandbox.write_file(workspace_id, rel_path, content)
        diff = await sandbox.collect_diff(workspace_id)
        return CodingResult(
            summary=self.summary_text,
            modified_files=[f.file_path for f in diff.files],
            diff_summary=diff,
            commands_executed=["python -m pytest -v --tb=short"],
            runtime_used="openhands",
            provider_used="test-double",
            model_used="deterministic",
            input_tokens=40,
            output_tokens=60,
        )


async def _cleanup_org(org_id: str, user_ids: Optional[List[str]] = None) -> None:
    db = await get_database()
    for col in (
        "tasks", "task_events", "task_steps", "agent_runs", "tool_calls",
        "usage_records", "approvals", "pull_requests", "audit_logs",
        "repositories", "github_installations", "workspace_policies",
        "agent_configs", "task_artifacts", "memberships",
        "repository_audits", "repository_audit_files", "audit_findings",
        "audit_root_causes", "audit_repair_plans", "audit_repair_executions",
        "audit_verification_results", "audit_summaries",
    ):
        await db[col].delete_many({"organization_id": org_id})
    await OrganizationRepository().delete(org_id)
    for uid in user_ids or []:
        await UserRepository().delete(uid)


async def _register_and_seed_repo(ac: AsyncClient, repo_slug: str = "acme/demo-repo"):
    uid = uuid.uuid4().hex[:8]
    email = f"audit_{uid}@aegiscode.ai"
    reg = await ac.post(
        "/api/auth/register",
        json={"email": email, "username": f"aud_{uid}", "password": "StrongPassword9!", "full_name": "Audit User"},
    )
    assert reg.status_code == 201
    token = reg.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    user_id = reg.json()["user"]["id"]
    org_id = reg.json()["user"]["organization_id"]

    await WorkspacePolicyRepository().update_policy(
        org_id,
        {
            "require_plan_approval_for_high_risk": True,
            "require_approval_for_commits": False,
            "require_approval_for_pull_requests": True,
            "require_approval_for_auth_or_security": True,
        },
    )
    inst = await GitHubInstallationRepository().upsert(
        GitHubInstallation(
            organization_id=org_id,
            installation_id=-int(uuid.uuid4().int % 1_000_000 + 100),
            account_login=repo_slug.split("/")[0],
            auth_type="pat",
            access_token="ghp_audit_acceptance_pat_1234567890",
        )
    )
    repo = await RepositoryRepository().create(
        Repository(
            organization_id=org_id,
            full_name=repo_slug,
            name=repo_slug.split("/")[1],
            owner_login=repo_slug.split("/")[0],
            default_branch="main",
            github_installation_id=inst.installation_id,
        )
    )
    return headers, user_id, org_id, repo


class _OfflineAuditGateway(ModelGateway):
    """Deterministic offline gateway so integration scenarios never depend on live LLM keys or rate limits."""

    def __init__(self):
        super().__init__(provider="mock", model_name="offline-audit-double", api_key="")

    async def generate_structured_with_usage(
        self,
        prompt: str,
        system_prompt: str,
        response_schema,
        temperature: Optional[float] = None,
        cancel_check=None,
    ):
        usage = LLMUsage(provider="mock", model="offline-audit-double", input_tokens=20, output_tokens=20, total_tokens=40)
        name = getattr(response_schema, "__name__", "")
        if name == "ReviewResult":
            return (
                ReviewResult(
                    status="approved",
                    summary="Independent review verified repair diff and regression evidence.",
                    findings=[],
                    acceptance_criteria_met=True,
                ),
                usage,
            )
        if name == "SecurityResult":
            return (
                SecurityResult(
                    passed=True,
                    risk_level=RiskLevel.LOW,
                    findings=[],
                    summary="Security verification passed.",
                ),
                usage,
            )
        raise ModelExecutionError("Offline test double triggers deterministic audit routing/grouping path.")


def _make_runner(gh: FakeGitHubClient, coder: Optional[CodingAgent] = None):
    c = coder or _ScriptedAuditCoder({})
    t = TestingAgent()
    runner = AegisWorkflowRunner(
        sandbox=LocalProcessSandbox(),
        github=gh,
        supervisor=SupervisorAgent(),
        researcher=ResearchAgent(),
        planner=PlannerAgent(),
        coder=c,
        tester=t,
        repair_agent=RepairAgent(coder=c, tester=t),
        security=SecurityAgent(),
        reviewer=ReviewAgent(),
    )
    gw = _OfflineAuditGateway()
    runner._build_agent_gateway = lambda *_a, **_kw: gw  # type: ignore[method-assign]
    return runner


@pytest.mark.asyncio
async def test_scenarios_a_and_j_healthy_repository_and_no_change_completion(monkeypatch):
    """Scenario A (audit_only) & Scenario J (audit_and_fix on clean repo): zero fake issues, no empty PR."""
    gh = FakeGitHubClient(
        files={
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        }
    )
    coder = _ScriptedAuditCoder({"calc.py": "# should never run"})
    monkeypatch.setattr("services.worker.main.AegisWorkflowRunner", lambda *_a, **_kw: _make_runner(gh, coder))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        headers, user_id, org_id, repo = await _register_and_seed_repo(ac, "acme/clean-repo")
        try:
            for mode in ("audit_only", "audit_and_fix"):
                resp = await ac.post(
                    "/api/audits",
                    headers=headers,
                    json={"repository_id": repo.id, "branch": "main", "audit_mode": mode},
                )
                assert resp.status_code == 201
                audit_id = resp.json()["audit"]["id"]
                task_id = resp.json()["task"]["id"]

                worker = DurableWorker(worker_id=f"w-clean-{mode}")
                claimed = await worker.claim_next_task(task_id=task_id)
                assert claimed is not None
                await worker.process_task(claimed)

                detail = (await ac.get(f"/api/audits/{audit_id}", headers=headers)).json()
                assert detail["task"]["status"] == TaskStatus.COMPLETED.value
                assert detail["summary"]["clean_within_scope"] is True
                assert "NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE." in detail["summary"]["headline"]
                assert detail["summary"]["confirmed_defects_count"] == 0
                assert detail["task"]["pull_request_url"] is None
                assert detail["task"]["pr_status"] == "skipped"
                assert gh.commit_count == 0
                assert gh.pr_count == 0
                assert coder.calls == 0

                rep = (await ac.get(f"/api/audits/{audit_id}/report", headers=headers)).json()
                assert "NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE." in rep["markdown_report"]
        finally:
            await _cleanup_org(org_id, [user_id])


@pytest.mark.asyncio
async def test_scenarios_b_c_h_i_audit_only_and_audit_and_fix_with_grouped_root_cause(monkeypatch):
    """Scenarios B, C, H, I: audit_only makes 0 changes; audit_and_fix groups symptoms, approves, fixes, verifies & opens PR."""
    broken_files = {
        "discount.py": "def compute_discount(price, pct):\n    return price + (price * pct / 100.0)\n",
        "test_checkout.py": (
            "from discount import compute_discount\n\n"
            "def test_cart_total():\n    assert compute_discount(100, 10) == 90\n\n"
            "def test_invoice_total():\n    assert compute_discount(200, 25) == 150\n\n"
            "def test_checkout_discount():\n    assert compute_discount(80, 10) == 72\n"
        ),
    }
    gh = FakeGitHubClient(files=dict(broken_files))
    fixed_coder = _ScriptedAuditCoder(
        patches={"discount.py": "def compute_discount(price, pct):\n    return price - (price * pct / 100.0)\n"},
        summary="Fixed subtraction sign bug in compute_discount().",
    )
    monkeypatch.setattr("services.worker.main.AegisWorkflowRunner", lambda *_a, **_kw: _make_runner(gh, fixed_coder))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        headers, user_id, org_id, repo = await _register_and_seed_repo(ac, "acme/billing-repo")
        try:
            # Scenario H: AUDIT ONLY
            ao_resp = await ac.post(
                "/api/audits",
                headers=headers,
                json={"repository_id": repo.id, "branch": "main", "audit_mode": "audit_only"},
            )
            assert ao_resp.status_code == 201
            ao_id = ao_resp.json()["audit"]["id"]
            ao_task_id = ao_resp.json()["task"]["id"]

            worker = DurableWorker(worker_id="w-audit-only")
            await worker.process_task(await worker.claim_next_task(task_id=ao_task_id))

            ao_detail = (await ac.get(f"/api/audits/{ao_id}", headers=headers)).json()
            assert ao_detail["task"]["status"] == TaskStatus.COMPLETED.value
            assert ao_detail["summary"]["confirmed_defects_count"] == 3
            assert len(ao_detail["root_causes"]) == 1
            assert ao_detail["root_causes"][0]["primary_file"] == "discount.py"
            assert ao_detail["root_causes"][0]["symptom_count"] == 3
            assert fixed_coder.calls == 0
            assert gh.commit_count == 0
            assert gh.pr_count == 0

            # Scenarios B, C & I: AUDIT AND FIX
            af_resp = await ac.post(
                "/api/audits",
                headers=headers,
                json={"repository_id": repo.id, "branch": "main", "audit_mode": "audit_and_fix"},
            )
            assert af_resp.status_code == 201
            af_id = af_resp.json()["audit"]["id"]
            af_task_id = af_resp.json()["task"]["id"]

            # Phase 1: pauses at WAITING_FOR_PLAN_APPROVAL for High findings
            await worker.process_task(await worker.claim_next_task(task_id=af_task_id))
            mid1 = (await ac.get(f"/api/audits/{af_id}", headers=headers)).json()
            assert mid1["task"]["status"] == TaskStatus.WAITING_FOR_PLAN_APPROVAL.value
            plan_apps = [a for a in mid1["approvals"] if a["approval_type"] == "plan_approval" and a["status"] == "pending"]
            assert len(plan_apps) == 1

            # Direct /execute bypass rejected with 409
            assert (await ac.post(f"/api/tasks/{af_task_id}/execute", headers=headers)).status_code == 409

            # Approve repair plan -> transitions to IMPLEMENTATION
            app_res = await ac.post(
                f"/api/approvals/{plan_apps[0]['id']}/approve",
                headers=headers,
                json={"reason": "Approved root-cause fix for discount.py"},
            )
            assert app_res.status_code == 200
            assert app_res.json()["task_status"] == TaskStatus.IMPLEMENTATION.value

            # Phase 2: implements fix, verifies 3/3 tests pass, reviews, pauses at WAITING_FOR_APPROVAL (PR gate)
            await worker.process_task(await worker.claim_next_task(task_id=af_task_id))
            mid2 = (await ac.get(f"/api/audits/{af_id}", headers=headers)).json()
            assert mid2["task"]["status"] == TaskStatus.WAITING_FOR_APPROVAL.value
            assert mid2["task"]["test_results"]["passed"] is True
            assert mid2["task"]["test_results"]["passed_tests"] == 3
            assert len(mid2["verifications"]) >= 2
            assert mid2["verifications"][0]["phase"] == "baseline_audit"
            assert mid2["verifications"][0]["failed_tests"] == 3
            assert mid2["verifications"][-1]["phase"] == "final_regression"
            assert mid2["verifications"][-1]["passed_tests"] == 3
            assert mid2["task"]["diff"]["files_changed"] == 1

            exec_apps = [a for a in mid2["approvals"] if a["approval_type"] == "execution_approval" and a["status"] == "pending"]
            assert len(exec_apps) == 1
            await ac.post(
                f"/api/approvals/{exec_apps[0]['id']}/approve",
                headers=headers,
                json={"reason": "PR diff & 3/3 regression tests verified."},
            )

            # Phase 3: creates real branch, commit, PR and final AuditSummary
            await worker.process_task(await worker.claim_next_task(task_id=af_task_id))
            done = (await ac.get(f"/api/audits/{af_id}", headers=headers)).json()
            assert done["task"]["status"] == TaskStatus.COMPLETED.value
            assert done["task"]["pull_request_number"] == 42
            assert done["audit"]["pull_request_url"] == "https://github.com/acme/billing-repo/pull/42"
            assert done["summary"]["repairs_succeeded"] >= 1
            assert done["summary"]["remaining_failures_count"] == 0
            assert gh.commit_count == 1
            assert gh.pr_count == 1
        finally:
            await _cleanup_org(org_id, [user_id])


@pytest.mark.asyncio
async def test_scenarios_d_f_k_security_defect_pagination_and_multitenant_rbac(monkeypatch):
    """Scenarios D, F & K: Security defect requires approval & redacts secrets; file inventory paginates; cross-org & VIEWER blocked."""
    secret_fixture = "sk-FakeTestSecretValue1234567890abcd"
    files = {
        "config_loader.py": f'import yaml\nKEY = "{secret_fixture}"\n\ndef load_cfg(raw):\n    return yaml.load(raw)\n',
        "test_cfg.py": "from config_loader import load_cfg\n\ndef test_load():\n    assert load_cfg('a: 1') == {'a': 1}\n",
    }
    for i in range(15):
        files[f"src/mod_{i:02d}.py"] = f"def val_{i}():\n    return {i}\n"

    gh = FakeGitHubClient(files=files)
    sec_coder = _ScriptedAuditCoder(
        patches={"config_loader.py": 'import os\nimport yaml\nKEY = os.environ.get("APP_KEY", "")\n\ndef load_cfg(raw):\n    return yaml.safe_load(raw)\n'},
        summary="Removed hardcoded secret and switched yaml.load to yaml.safe_load.",
    )
    monkeypatch.setattr("services.worker.main.AegisWorkflowRunner", lambda *_a, **_kw: _make_runner(gh, sec_coder))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        headers_a, uid_a, org_a, repo_a = await _register_and_seed_repo(ac, "acme/sec-repo")

        # Register User B in Org B
        uid_b_tag = uuid.uuid4().hex[:8]
        reg_b = await ac.post(
            "/api/auth/register",
            json={"email": f"orgb_{uid_b_tag}@aegiscode.ai", "username": f"orgb_{uid_b_tag}", "password": "StrongPassword9!"},
        )
        assert reg_b.status_code == 201
        tok_b = reg_b.json()["access_token"]
        headers_b = {"Authorization": f"Bearer {tok_b}"}
        uid_b = reg_b.json()["user"]["id"]
        org_b = reg_b.json()["user"]["organization_id"]

        # Register VIEWER in Org A
        reg_v = await ac.post(
            "/api/auth/register",
            json={"email": f"viewer_{uid_b_tag}@aegiscode.ai", "username": f"view_{uid_b_tag}", "password": "StrongPassword9!"},
        )
        assert reg_v.status_code == 201
        tok_v = reg_v.json()["access_token"]
        uid_v = reg_v.json()["user"]["id"]
        org_v = reg_v.json()["user"]["organization_id"]
        await MembershipRepository().create(
            Membership(organization_id=org_a, user_id=uid_v, role=OrganizationRole.VIEWER)
        )
        headers_viewer_in_a = {"Authorization": f"Bearer {tok_v}", "X-Organization-Id": org_a}

        try:
            # Unauthenticated access rejected
            assert (await ac.get("/api/audits")).status_code == 401

            # VIEWER cannot launch audit
            v_post = await ac.post(
                "/api/audits",
                headers=headers_viewer_in_a,
                json={"repository_id": repo_a.id, "audit_mode": "audit_only"},
            )
            assert v_post.status_code == 403

            # Org A launches Scenario D audit_and_fix
            resp = await ac.post(
                "/api/audits",
                headers=headers_a,
                json={"repository_id": repo_a.id, "audit_mode": "audit_and_fix", "idempotency_key": f"idem-{uid_b_tag}"},
            )
            assert resp.status_code == 201
            audit_id = resp.json()["audit"]["id"]
            task_id = resp.json()["task"]["id"]

            # Idempotency check returns same audit/task
            idem_resp = await ac.post(
                "/api/audits",
                headers=headers_a,
                json={"repository_id": repo_a.id, "audit_mode": "audit_and_fix", "idempotency_key": f"idem-{uid_b_tag}"},
            )
            assert idem_resp.json()["audit"]["id"] == audit_id

            worker = DurableWorker(worker_id="w-sec")
            await worker.process_task(await worker.claim_next_task(task_id=task_id))

            detail = (await ac.get(f"/api/audits/{audit_id}", headers=headers_a)).json()
            assert detail["task"]["status"] == TaskStatus.WAITING_FOR_PLAN_APPROVAL.value
            assert detail["summary"]["security_findings_count"] >= 2

            # Secret literal must NEVER leak in findings or markdown report
            findings_res = (await ac.get(f"/api/audits/{audit_id}/findings", headers=headers_a)).json()
            assert findings_res["total"] >= 2
            for item in findings_res["items"]:
                assert secret_fixture not in str(item)
            md_rep = await ac.get(f"/api/audits/{audit_id}/report?format=markdown", headers=headers_a)
            assert md_rep.status_code == 200
            assert secret_fixture not in md_rep.text

            # Scenario F: File inventory pagination
            page1 = (await ac.get(f"/api/audits/{audit_id}/files?skip=0&limit=5", headers=headers_a)).json()
            page2 = (await ac.get(f"/api/audits/{audit_id}/files?skip=5&limit=5", headers=headers_a)).json()
            assert page1["total"] == len(files)
            assert len(page1["items"]) == 5
            assert len(page2["items"]) == 5
            assert {i["file_path"] for i in page1["items"]}.isdisjoint({i["file_path"] for i in page2["items"]})

            # Scenario K: Multi-tenant protection (Org B cannot read, list files, download report, or cancel Org A's audit)
            assert (await ac.get(f"/api/audits/{audit_id}", headers=headers_b)).status_code == 403
            assert (await ac.get(f"/api/audits/{audit_id}/files", headers=headers_b)).status_code == 403
            assert (await ac.get(f"/api/audits/{audit_id}/findings", headers=headers_b)).status_code == 403
            assert (await ac.get(f"/api/audits/{audit_id}/report", headers=headers_b)).status_code == 403
            assert (await ac.post(f"/api/audits/{audit_id}/cancel", headers=headers_b)).status_code == 403
            org_b_list = (await ac.get("/api/audits", headers=headers_b)).json()
            assert not any(a["id"] == audit_id for a in org_b_list)

            # Complete approval -> fix -> PR cleanly
            plan_app = next(a for a in detail["approvals"] if a["approval_type"] == "plan_approval")
            await ac.post(f"/api/approvals/{plan_app['id']}/approve", headers=headers_a)
            await worker.process_task(await worker.claim_next_task(task_id=task_id))

            mid2 = (await ac.get(f"/api/audits/{audit_id}", headers=headers_a)).json()
            assert mid2["task"]["status"] == TaskStatus.WAITING_FOR_APPROVAL.value
            exec_app = next(a for a in mid2["approvals"] if a["approval_type"] == "execution_approval")
            await ac.post(f"/api/approvals/{exec_app['id']}/approve", headers=headers_a)
            await worker.process_task(await worker.claim_next_task(task_id=task_id))

            done = (await ac.get(f"/api/audits/{audit_id}", headers=headers_a)).json()
            assert done["task"]["status"] == TaskStatus.COMPLETED.value
            assert done["audit"]["pull_request_number"] == 42
        finally:
            await _cleanup_org(org_a, [uid_a])
            await _cleanup_org(org_b, [uid_b])
            await _cleanup_org(org_v, [uid_v])


@pytest.mark.asyncio
async def test_scenarios_e_and_g_mixed_language_and_blocked_unavailable_dependencies(monkeypatch):
    """Scenarios E & G (E2E): Mixed Python+Node audit passes honestly; missing external deps report BLOCKED never PASS."""
    mixed_files = {
        "py_calc.py": "def mul(a, b):\n    return a * b\n",
        "test_py_calc.py": "from py_calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        "package.json": '{"name": "mixed-audit", "version": "1.0.0"}',
        "js_math.test.mjs": (
            'import test from "node:test";\n'
            'import assert from "node:assert/strict";\n'
            'test("sub", () => assert.equal(9 - 4, 5));\n'
        ),
    }
    blocked_files = {
        "requirements.txt": "missing_private_sdk_pkg==9.9.9\n",
        "test_missing.py": "import missing_private_sdk_pkg\n\ndef test_dep():\n    assert True\n",
        "package.json": '{"name": "blocked-node", "scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "^1.0.0"}}',
    }
    active_gh = FakeGitHubClient(files=mixed_files)
    monkeypatch.setattr("services.worker.main.AegisWorkflowRunner", lambda *_a, **_kw: _make_runner(active_gh))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        headers, user_id, org_id, repo = await _register_and_seed_repo(ac, "acme/polyglot-repo")
        try:
            # Scenario E: Mixed-language audit_only
            e_resp = await ac.post(
                "/api/audits",
                headers=headers,
                json={"repository_id": repo.id, "branch": "main", "audit_mode": "audit_only"},
            )
            assert e_resp.status_code == 201
            e_id = e_resp.json()["audit"]["id"]
            e_task = e_resp.json()["task"]["id"]

            worker = DurableWorker(worker_id="w-poly")
            await worker.process_task(await worker.claim_next_task(task_id=e_task))

            e_detail = (await ac.get(f"/api/audits/{e_id}", headers=headers)).json()
            assert e_detail["task"]["status"] == TaskStatus.COMPLETED.value
            assert e_detail["summary"]["clean_within_scope"] is True
            assert "NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE." in e_detail["summary"]["headline"]
            lang_res = e_detail["verifications"][0]["language_results"]
            assert "python" in lang_res
            assert "node" in lang_res
            assert lang_res["python"]["passed_tests"] >= 1
            assert lang_res["node"]["passed_tests"] >= 1

            # Scenario G: Unavailable dependencies -> BLOCKED checks (never PASS)
            active_gh = FakeGitHubClient(files=blocked_files)
            g_resp = await ac.post(
                "/api/audits",
                headers=headers,
                json={"repository_id": repo.id, "branch": "main", "audit_mode": "audit_only"},
            )
            assert g_resp.status_code == 201
            g_id = g_resp.json()["audit"]["id"]
            g_task = g_resp.json()["task"]["id"]
            await worker.process_task(await worker.claim_next_task(task_id=g_task))

            g_detail = (await ac.get(f"/api/audits/{g_id}", headers=headers)).json()
            verif = g_detail["verifications"][0]
            assert verif["overall_status"] == "BLOCKED"
            assert verif["passed"] is False
            assert g_detail["summary"]["checks_blocked_count"] >= 2
        finally:
            await _cleanup_org(org_id, [user_id])
