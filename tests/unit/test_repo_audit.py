"""Unit tests for Full Repository Health Audit inventory, checks, root-cause grouping, and security rules."""
from __future__ import annotations

import pytest

from agents.security.agent import SecurityAgent
from agents.supervisor.agent import SupervisorAgent
from orchestration.audit.analyzer import build_audit_summary, build_repair_plan_from_audit, synthesize_audit_findings
from orchestration.audit.checks import run_technical_audit
from orchestration.audit.inventory import build_repository_inventory, classify_file_path
from database.models.audit import RepositoryAudit
from database.models.governance import WorkspacePolicy
from packages.shared.constants import AgentRole, TaskClassification, TaskType
from sandbox.local.process_sandbox import LocalProcessSandbox


def test_file_classification_and_exclusions():
    assert classify_file_path("services/api/routes/auth.py")[0] == "auth_authz"
    assert classify_file_path("database/models/user.py")[0] == "schema_migration"
    assert classify_file_path(".github/workflows/ci.yml")[0] == "ci_cd"
    assert classify_file_path("package.json")[0] == "manifest"
    assert classify_file_path("package-lock.json")[0] == "lockfile"
    assert classify_file_path("tests/unit/test_auth.py")[0] == "test"
    assert classify_file_path("node_modules/lodash/index.js") == ("excluded", "dependency_directory")
    assert classify_file_path("dist/bundle.js") == ("excluded", "build_output")
    assert classify_file_path("assets/logo.png") == ("excluded", "binary_asset")
    assert classify_file_path(".env") == ("excluded", "blocked_secret_file")
    assert classify_file_path(".env.example") == ("config", None)


@pytest.mark.asyncio
async def test_inventory_large_repo_bounded_coverage_and_exclusions(tmp_path):
    """Scenario F (unit): Verify bounded inspection, exclusions, and truthful <100% coverage."""
    sb = LocalProcessSandbox(base_workspaces_dir=str(tmp_path / "sb"))
    ws = "ws-large-repo"
    await sb.create_workspace(ws)
    await sb.write_file(ws, "pyproject.toml", '[project]\nname = "large-demo"\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    await sb.write_file(ws, "app/main.py", "from app.utils import helper\n\ndef run():\n    return helper()\n")
    await sb.write_file(ws, "app/utils.py", "def helper():\n    return 42\n")
    for idx in range(40):
        await sb.write_file(ws, f"app/mod_{idx}.py", f"def fn_{idx}():\n    return {idx}\n")

    archive_manifest = [
        {"file_path": "node_modules/pkg/index.js", "size_bytes": 1200, "hydratable": False, "reason": "dependency_directory"},
        {"file_path": "assets/banner.png", "size_bytes": 4096, "hydratable": False, "reason": "binary_asset"},
    ]
    inv_out = await build_repository_inventory(
        audit_id="audit-f",
        task_id="task-f",
        organization_id="org-f",
        repository_id="repo-f",
        sandbox=sb,
        workspace_id=ws,
        archive_manifest=archive_manifest,
        blocked_sensitive_files=[".env"],
        max_inspect_files=12,
    )
    assert inv_out.summary.total_tracked_files == 46
    assert inv_out.summary.files_excluded >= 2
    assert inv_out.summary.files_unreadable == 1
    assert inv_out.summary.files_actually_inspected == 12
    assert inv_out.summary.bounded_context_truncated is True
    assert 0 < inv_out.summary.content_analysis_coverage_pct < 100.0
    assert "Python" in inv_out.summary.languages


@pytest.mark.asyncio
async def test_mixed_language_and_unavailable_dependencies_checks(tmp_path):
    """Scenario E & G (unit): Mixed Python+Node execution and BLOCKED on missing external deps."""
    sb = LocalProcessSandbox(base_workspaces_dir=str(tmp_path / "sb"))

    # Scenario E: Mixed-language Python + Node
    ws_mix = "ws-mixed"
    await sb.create_workspace(ws_mix)
    await sb.write_file(ws_mix, "calc.py", "def add(a, b):\n    return a + b\n")
    await sb.write_file(ws_mix, "test_calc.py", "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    await sb.write_file(ws_mix, "package.json", '{"name": "mixed-demo", "version": "1.0.0"}')
    await sb.write_file(
        ws_mix,
        "math.test.mjs",
        'import test from "node:test";\nimport assert from "node:assert/strict";\ntest("mul", () => assert.equal(2 * 3, 6));\n',
    )
    inv_mix = await build_repository_inventory(
        audit_id="audit-mix",
        task_id="task-mix",
        organization_id="org-1",
        repository_id="repo-1",
        sandbox=sb,
        workspace_id=ws_mix,
    )
    res_mix, findings_mix = await run_technical_audit(
        sb,
        ws_mix,
        inspected_contents=inv_mix.inspected_contents,
        all_tracked_files=[f.file_path for f in inv_mix.files],
    )
    assert "python" in res_mix.language_results
    assert "node" in res_mix.language_results
    assert res_mix.passed is True
    assert res_mix.overall_status == "PASSED"
    assert res_mix.language_results["python"]["passed_tests"] >= 1
    assert res_mix.language_results["node"]["passed_tests"] >= 1
    assert not any(f.nature == "confirmed_defect" for f in findings_mix)

    # Scenario G: Missing external dependencies -> BLOCKED (never PASSED)
    ws_blk = "ws-blocked"
    await sb.create_workspace(ws_blk)
    await sb.write_file(ws_blk, "requirements.txt", "nonexistent_external_dep_xyz==1.2.3\n")
    await sb.write_file(ws_blk, "test_ext.py", "import nonexistent_external_dep_xyz\n\ndef test_ok():\n    assert True\n")
    await sb.write_file(
        ws_blk,
        "package.json",
        '{"name": "blk-node", "scripts": {"test": "jest"}, "devDependencies": {"jest": "^29.0.0"}}',
    )
    inv_blk = await build_repository_inventory(
        audit_id="audit-blk",
        task_id="task-blk",
        organization_id="org-1",
        repository_id="repo-1",
        sandbox=sb,
        workspace_id=ws_blk,
    )
    res_blk, _ = await run_technical_audit(
        sb,
        ws_blk,
        inspected_contents=inv_blk.inspected_contents,
        all_tracked_files=[f.file_path for f in inv_blk.files],
    )
    assert res_blk.passed is False
    assert res_blk.overall_status == "BLOCKED"
    chk_map = {c.check_id: c for c in res_blk.checks}
    assert chk_map["python_unit_tests"].status == "BLOCKED"
    assert chk_map["node_unit_tests"].status == "BLOCKED"

    # Zero tests discovered -> NOT_TESTED (never marks 0 tests as passed test suite)
    ws_notest = "ws-notest"
    await sb.create_workspace(ws_notest)
    await sb.write_file(ws_notest, "app.py", "def ok():\n    return 1\n")
    res_nt, _ = await run_technical_audit(sb, ws_notest)
    nt_map = {c.check_id: c for c in res_nt.checks}
    assert nt_map["python_unit_tests"].status == "NOT_TESTED"
    assert res_nt.overall_status == "NOT_TESTED"
    assert res_nt.passed is False


@pytest.mark.asyncio
async def test_root_cause_grouping_and_secret_redaction_and_gate_protection(tmp_path):
    """Scenario C & D (unit): Group multiple failing tests under 1 RootCause, redact secrets, block gate weakening."""
    sb = LocalProcessSandbox(base_workspaces_dir=str(tmp_path / "sb"))
    ws = "ws-rc"
    await sb.create_workspace(ws)
    await sb.write_file(
        ws,
        "billing/discount.py",
        "def apply_discount(amount, pct):\n    return amount + (amount * pct / 100.0)\n",
    )
    await sb.write_file(
        ws,
        "tests/test_billing.py",
        "from billing.discount import apply_discount\n\n"
        "def test_cart_total():\n    assert apply_discount(100, 10) == 90\n\n"
        "def test_invoice_total():\n    assert apply_discount(200, 20) == 160\n\n"
        "def test_checkout_discount():\n    assert apply_discount(50, 10) == 45\n",
    )
    synthetic_tok = "ghp_UnitAuditTestSecretValue987654321"
    await sb.write_file(
        ws,
        "app_secret.py",
        f'GITHUB_TOKEN = "{synthetic_tok}"\n',
    )

    inv = await build_repository_inventory(
        audit_id="audit-rc",
        task_id="task-rc",
        organization_id="org-1",
        repository_id="repo-1",
        sandbox=sb,
        workspace_id=ws,
    )
    res, static_findings = await run_technical_audit(
        sb,
        ws,
        inspected_contents=inv.inspected_contents,
        all_tracked_files=[f.file_path for f in inv.files],
        pre_redacted_secrets=inv.pre_redacted_secrets,
    )
    assert res.failed_tests == 3

    synth = await synthesize_audit_findings(
        audit_id="audit-rc",
        task_id="task-rc",
        organization_id="org-1",
        inventory=inv,
        baseline_testing=res,
        static_findings=static_findings,
    )
    # 3 failing tests share 1 RootCause pointing to billing/discount.py
    billing_rcs = [rc for rc in synth.root_causes if rc.primary_file == "billing/discount.py"]
    assert len(billing_rcs) == 1
    assert billing_rcs[0].symptom_count == 3
    assert len(billing_rcs[0].finding_ids) == 3

    # Hardcoded secret in app_secret.py must be detected AND redacted before persistence
    secret_findings = [f for f in synth.findings if f.affected_file == "app_secret.py" and f.category == "security"]
    assert len(secret_findings) == 1

    # Secret value must NEVER appear in findings, root causes, or markdown report
    for f in synth.findings:
        assert synthetic_tok not in f.observed_behavior
        assert synthetic_tok not in f.reproduction_evidence

    audit = RepositoryAudit(
        id="audit-rc",
        organization_id="org-1",
        workspace_id=ws,
        user_id="usr-1",
        task_id="task-rc",
        repository_id="repo-1",
        repository_full_name="org/demo",
        branch="main",
        audit_mode="audit_and_fix",
        inventory=inv.summary,
        checks=res.checks,
    )
    plan = build_repair_plan_from_audit(
        audit=audit,
        findings=synth.findings,
        root_causes=synth.root_causes,
        execution_policy="standard",
        workspace_policy=WorkspacePolicy(organization_id="org-1", require_plan_approval_for_high_risk=True),
    )
    assert plan.requires_human_approval is True
    assert plan.requires_code_changes is True

    summary = build_audit_summary(
        audit=audit,
        findings=synth.findings,
        root_causes=synth.root_causes,
        repair_plan=plan,
        repair_executions=[],
        verifications=[],
        final_diff=None,
    )
    assert synthetic_tok not in summary.markdown_report
    assert summary.clean_within_scope is False

    # SecurityAgent must block repairs that weaken existing auth/security gates
    sec = SecurityAgent()
    weak_diff = (
        "--- a/services/api/routes/audits.py\n"
        "+++ b/services/api/routes/audits.py\n"
        "@@ -10,2 +10,1 @@\n"
        "-    membership=Depends(require_org_role(OrganizationRole.OWNER)),\n"
        "+    membership=None,\n"
    )
    gate_hits = sec.check_security_gate_weakening(weak_diff)
    assert len(gate_hits) == 1
    assert gate_hits[0].category == "Security Gate Weakening"


@pytest.mark.asyncio
async def test_supervisor_routes_audit_modes_without_coder_in_audit_only():
    sup = SupervisorAgent()
    dec_only, _ = await sup.assess_and_route(
        task_id="t-ao",
        title="Health Audit",
        description="Audit repo",
        constraints=[],
        execution_policy="standard",
        task_type=TaskType.FULL_REPOSITORY_HEALTH_AUDIT.value,
        audit_mode="audit_only",
    )
    assert dec_only.classification == TaskClassification.REPO_AUDIT_ONLY
    assert AgentRole.CODER not in dec_only.selected_agents
    assert AgentRole.REPAIR not in dec_only.selected_agents
    assert AgentRole.REVIEWER in dec_only.selected_agents

    dec_fix, _ = await sup.assess_and_route(
        task_id="t-af",
        title="Health Audit & Fix",
        description="Audit and fix repo",
        constraints=[],
        execution_policy="standard",
        task_type=TaskType.FULL_REPOSITORY_HEALTH_AUDIT.value,
        audit_mode="audit_and_fix",
    )
    assert dec_fix.classification == TaskClassification.REPO_AUDIT_AND_FIX
    assert AgentRole.CODER in dec_fix.selected_agents
    assert AgentRole.REPAIR in dec_fix.selected_agents
    assert AgentRole.SECURITY in dec_fix.selected_agents


@pytest.mark.asyncio
async def test_e2b_command_exit_exception_preserves_stdout_and_gateway_429_size_failover(monkeypatch):
    """Verify E2B CommandExitException keeps pytest stdout/exit_code and gateway 429 'request too large' fails over immediately."""
    from e2b.sandbox.commands.command_handle import CommandExitException
    from integrations.llm.gateway import ModelGateway, NonRetryableProviderError, ProviderConfig
    from sandbox.remote.e2b_sandbox import E2BSandboxProvider

    sb = E2BSandboxProvider(allow_internet=False)

    class _FakeCommands:
        async def run(self, command, timeout=60, cwd="/home/user/workspace"):
            raise CommandExitException(
                stdout="tests/test_app.py::test_x FAILED\n1 failed",
                stderr="token=ghp_FakeSecretShouldBeRedacted123456",
                exit_code=1,
                error="Command failed",
            )

    class _FakeSandbox:
        commands = _FakeCommands()

    async def _fake_get(workspace_id):
        return _FakeSandbox()

    sb._get_sandbox = _fake_get  # type: ignore[method-assign]
    res = await sb.execute_command("ws-e2b-unit", "python -m pytest -v")
    assert res.success is False
    assert res.exit_code == 1
    assert "test_x FAILED" in res.stdout
    assert "ghp_FakeSecretShouldBeRedacted123456" not in res.stderr
    assert "[REDACTED]" in res.stderr

    # Verify HTTP 429 'request too large' triggers immediate NonRetryableProviderError (no retry delay)
    import httpx

    gw = ModelGateway(provider="groq", api_key="gsk_unit_fake_key_1234567890")
    cfg = ProviderConfig(
        provider="groq",
        api_key="gsk_unit_fake_key_1234567890",
        model_name="openai/gpt-oss-20b",
        max_retries=3,
    )

    class _Resp429:
        status_code = 429
        headers = {}
        text = '{"error":{"message":"Request too large for model ... Limit 8000, Requested 9000"}}'

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return _Resp429()

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: _FakeClient())
    with pytest.raises(NonRetryableProviderError):
        await gw._call_openai_compatible(cfg, [{"role": "user", "content": "hi"}], 0.0, False, None)
