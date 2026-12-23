"""Dedicated Full Repository Health Audit & Root-Cause Repair orchestrator."""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional

from database.models.approval import Approval
from database.models.audit import (
    AuditFinding,
    AuditSummary,
    RepairExecution,
    RepairPlan,
    RepositoryAudit,
    RootCause,
    VerificationResult,
)
from database.models.base import utc_now
from database.models.governance import WorkspacePolicy
from database.models.repository import Repository
from database.models.task import Task, TaskEvent, TaskStep
from database.repositories.base import BaseRepository
from database.repositories.repo_audit_repository import (
    AuditFindingRepository,
    AuditSummaryRepository,
    RepairExecutionRepository,
    RepairPlanRepository,
    RepositoryAuditFileRepository,
    RepositoryAuditRepository,
    RootCauseRepository,
    VerificationResultRepository,
)
from orchestration.audit.analyzer import (
    build_audit_summary,
    build_repair_plan_from_audit,
    synthesize_audit_findings,
)
from orchestration.audit.inventory import InventoryBuildOutput, build_repository_inventory
from orchestration.graph.state import AgentTaskState
from packages.contracts.models import (
    DiffSummary,
    TaskPlan,
    TestingResult,
)
from packages.shared.constants import AgentRole, AuditMode, RiskLevel, TaskClassification, TaskStatus
from packages.shared.logging import get_logger, redact_secrets

logger = get_logger("aegiscode.audit.runner")


def _build_audit_repair_prompt_context(
    repair_plan: RepairPlan,
    root_causes: List[RootCause],
    findings: List[AuditFinding],
    baseline_verif: Optional[VerificationResult],
) -> str:
    lines = [
        "FULL REPOSITORY HEALTH AUDIT — PRIORITIZED ROOT-CAUSE REPAIR ASSIGNMENT",
        f"Goal: {repair_plan.goal}",
        f"Impacted Files: {', '.join(repair_plan.impacted_files) or 'See root causes'}",
        "",
        "Prioritized Root Causes to Fix:",
    ]
    rc_map = {rc.root_cause_id: rc for rc in root_causes}
    f_map = {f.finding_id: f for f in findings}
    for rc_id in repair_plan.prioritized_root_cause_ids:
        rc = rc_map.get(rc_id)
        if not rc:
            continue
        lines.append(f"- {rc.root_cause_id} [{rc.severity}] {rc.title}")
        lines.append(f"  Primary file: {rc.primary_file} ({rc.primary_symbol_or_line or 'see evidence'})")
        lines.append(f"  Root cause: {rc.root_cause_explanation}")
        lines.append(f"  Recommended fix: {rc.recommended_fix}")
        for fid in rc.finding_ids[:5]:
            f = f_map.get(fid)
            if f:
                lines.append(f"  Symptom {f.finding_id}: {f.title} | Evidence: {f.reproduction_evidence[:300]}")
    if baseline_verif and baseline_verif.raw_output:
        lines.extend([
            "",
            "Baseline Verification Failure Output (Excerpt):",
            baseline_verif.raw_output[-2500:],
        ])
    lines.extend([
        "",
        "Repair Rules:",
        "1. Fix the root causes listed above cleanly without speculative unrelated refactors.",
        "2. Preserve existing unrelated behavior, comments, and security gates.",
        "3. Never delete or disable tests or security checks to make checks pass.",
        "4. Add or update regression tests if needed to prove the root-cause fix.",
    ])
    return "\n".join(lines)


async def _persist_audit_event(
    runner,
    state: AgentTaskState,
    event_type: str,
    actor: str,
    status: str,
    message: str,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    meta = {"message": redact_secrets(message)[:500]}
    if extra:
        meta.update(extra)
    try:
        await runner.task_repo.add_event(
            TaskEvent(
                organization_id=state.organization_id,
                task_id=state.task_id,
                run_id=state.audit_id or state.task_id,
                type=event_type,
                actor=actor,
                status=status,
                metadata=meta,
            )
        )
    except Exception as exc:
        logger.debug(f"Audit event skipped: {exc}")


async def _save_summary_for_audit(
    audit: RepositoryAudit,
    *,
    audit_repo: RepositoryAuditRepository,
    finding_repo: AuditFindingRepository,
    rc_repo: RootCauseRepository,
    plan_repo: RepairPlanRepository,
    exec_repo: RepairExecutionRepository,
    verif_repo: VerificationResultRepository,
    summary_repo: AuditSummaryRepository,
    runner,
    state: AgentTaskState,
    final_diff: Optional[DiffSummary] = None,
) -> AuditSummary:
    findings, _ = await finding_repo.list_for_audit(audit.id, audit.organization_id, limit=500)
    root_causes = await rc_repo.list_for_audit(audit.id, audit.organization_id)
    rplan = await plan_repo.get_latest_for_audit(audit.id, audit.organization_id)
    execs = await exec_repo.list_for_audit(audit.id, audit.organization_id)
    verifs = await verif_repo.list_for_audit(audit.id, audit.organization_id)

    summary = build_audit_summary(
        audit=audit,
        findings=findings,
        root_causes=root_causes,
        repair_plan=rplan,
        repair_executions=execs,
        verifications=verifs,
        final_diff=final_diff or audit.final_diff,
        pull_request_url=state.pull_request_url or audit.pull_request_url,
        commit_sha=state.commit_sha or audit.commit_sha,
    )
    await summary_repo.upsert_for_audit(summary)
    await runner._persist_task_telemetry(
        state,
        {
            "audit_id": audit.id,
            "audit_mode": audit.audit_mode,
        },
    )
    return summary


async def execute_audit_workflow(
    *,
    runner,
    task: Task,
    state: AgentTaskState,
    sandbox,
    target_repo: Optional[Repository],
    gh_token: Optional[str],
    workspace_policy: WorkspacePolicy,
    effective_configs: Dict[str, Dict[str, Any]],
    cancel_cb,
    on_tool_call,
) -> AgentTaskState:
    """Execute or resume a Full Repository Health Audit (audit_only or audit_and_fix)."""
    audit_repo = RepositoryAuditRepository()
    file_repo = RepositoryAuditFileRepository()
    finding_repo = AuditFindingRepository()
    rc_repo = RootCauseRepository()
    plan_repo = RepairPlanRepository()
    exec_repo = RepairExecutionRepository()
    verif_repo = VerificationResultRepository()
    summary_repo = AuditSummaryRepository()
    approval_repo = BaseRepository(Approval, "approvals")

    audit_mode = state.audit_mode or AuditMode.AUDIT_ONLY.value
    audit_scope = state.audit_scope or "full_repository"
    state.audit_mode = audit_mode
    state.audit_scope = audit_scope

    audit = await audit_repo.get_by_id_or_task(task.audit_id or task.id, task.organization_id)
    if not audit:
        audit = await audit_repo.create(
            RepositoryAudit(
                id=task.audit_id or str(uuid.uuid4()),
                organization_id=state.organization_id,
                workspace_id=state.workspace_id,
                user_id=state.user_id,
                task_id=state.task_id,
                repository_id=state.repository_id,
                repository_full_name=state.repository_full_name,
                branch=state.base_branch,
                base_commit=state.base_commit,
                audit_mode=audit_mode,  # type: ignore[arg-type]
                scope=audit_scope,
                status=state.status.value,
                started_at=utc_now(),
            )
        )
    state.audit_id = audit.id
    await runner._persist_task_telemetry(state, {"audit_id": audit.id, "audit_mode": audit_mode})

    current_status = state.status
    skip_to_github = current_status in (
        TaskStatus.CREATING_BRANCH,
        TaskStatus.COMMITTING,
        TaskStatus.CREATING_PULL_REQUEST,
    )
    resuming_after_plan = current_status == TaskStatus.IMPLEMENTATION and state.plan is not None

    if skip_to_github:
        await runner._load_staged_artifacts(state)
        if audit_mode == AuditMode.AUDIT_ONLY.value:
            err = "Audit-only mode forbids branch, commit, or Pull Request creation."
            task = await runner.state_mgr.transition_to(task, TaskStatus.FAILED, actor="supervisor", reason=err)
            state.status = TaskStatus.FAILED
            state.error = err
            return state
        task, state = await runner._publish_github_pr(
            task=task,
            state=state,
            target_repo=target_repo,
            gh_token=gh_token,
            custom_pr_body=await _build_pr_body(
                state=state,
                audit=audit,
                rc_repo=rc_repo,
                verif_repo=verif_repo,
            ),
        )
        await audit_repo.update(
            audit.id,
            {
                "status": state.status.value,
                "pull_request_url": state.pull_request_url,
                "pull_request_number": state.pull_request_number,
                "commit_sha": state.commit_sha,
                "completed_at": utc_now(),
            },
            organization_id=state.organization_id,
        )
        audit.pull_request_url = state.pull_request_url
        audit.pull_request_number = state.pull_request_number
        audit.commit_sha = state.commit_sha
        await _save_summary_for_audit(
            audit,
            audit_repo=audit_repo,
            finding_repo=finding_repo,
            rc_repo=rc_repo,
            plan_repo=plan_repo,
            exec_repo=exec_repo,
            verif_repo=verif_repo,
            summary_repo=summary_repo,
            runner=runner,
            state=state,
        )
        return state

    # Hydrate sandbox (uses base_commit if already captured before plan approval!)
    await runner._hydrate_sandbox(sandbox, state, target_repo, gh_token)
    await runner._persist_task_telemetry(state, {"effective_agent_configs": effective_configs})
    await audit_repo.update(
        audit.id,
        {
            "base_commit": state.base_commit,
            "repository_full_name": state.repository_full_name,
        },
        organization_id=state.organization_id,
    )
    audit.base_commit = state.base_commit
    audit.repository_full_name = state.repository_full_name

    if await cancel_cb():
        return await runner._handle_cancel(task, state)

    inv_output: Optional[InventoryBuildOutput] = None
    baseline_testing: Optional[TestingResult] = state.testing
    baseline_verif: Optional[VerificationResult] = None
    findings: List[AuditFinding] = []
    root_causes: List[RootCause] = []
    repair_plan: Optional[RepairPlan] = None
    classification = (
        TaskClassification.REPO_AUDIT_AND_FIX
        if audit_mode == AuditMode.AUDIT_AND_FIX.value
        else TaskClassification.REPO_AUDIT_ONLY
    )

    if not resuming_after_plan:
        if task.status not in (TaskStatus.QUEUED, TaskStatus.REPOSITORY_ANALYSIS):
            interrupted = getattr(task.status, "value", str(task.status))
            task = await runner.state_mgr.transition_to(
                task, TaskStatus.FAILED, actor="supervisor",
                reason=f"Recovering interrupted audit execution from {interrupted}.",
            )
            task = await runner.state_mgr.transition_to(
                task, TaskStatus.QUEUED, actor="supervisor",
                reason="Re-queued for fresh sandbox audit execution.",
            )

        # --- Stage 1: Supervisor Routing ---
        task = await runner.state_mgr.transition_to(
            task,
            TaskStatus.REPOSITORY_ANALYSIS,
            actor="supervisor",
            reason=f"Starting Full Repository Health Audit ({audit_mode}).",
        )
        await audit_repo.update(
            audit.id,
            {"status": TaskStatus.REPOSITORY_ANALYSIS.value, "started_at": audit.started_at or utc_now()},
            organization_id=state.organization_id,
        )

        sup_cfg = effective_configs.get(AgentRole.SUPERVISOR.value, {})
        sup_run = await runner._begin_agent_run(
            state,
            AgentRole.SUPERVISOR,
            TaskStatus.REPOSITORY_ANALYSIS,
            message=f"Supervisor classifying Full Repository Health Audit ({audit_mode}).",
            agent_cfg=sup_cfg,
        )
        t0 = time.perf_counter()
        try:
            sup_kwargs: Dict[str, Any] = {
                "task_id": task.id,
                "title": state.title,
                "description": state.description,
                "constraints": state.constraints,
                "execution_policy": state.execution_policy,
                "workspace_policy": workspace_policy,
                "cancel_check": cancel_cb,
            }
            if runner._accepts_kwarg(runner.supervisor.assess_and_route, "agent_configs"):
                sup_kwargs["agent_configs"] = effective_configs
            if runner._accepts_kwarg(runner.supervisor.assess_and_route, "task_type"):
                sup_kwargs["task_type"] = state.task_type
            if runner._accepts_kwarg(runner.supervisor.assess_and_route, "audit_mode"):
                sup_kwargs["audit_mode"] = audit_mode
            if runner._accepts_kwarg(runner.supervisor.assess_and_route, "gateway"):
                sup_kwargs["gateway"] = runner._build_agent_gateway(
                    AgentRole.SUPERVISOR, effective_configs, task.id, workspace_policy.max_tokens_per_task
                )
            decision, sup_usage = await runner.supervisor.assess_and_route(**sup_kwargs)
        except Exception as exc:
            await runner._complete_agent_run(
                state, sup_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
            )
            raise
        state.supervisor_decision = decision
        classification = decision.classification
        await runner._complete_agent_run(
            state,
            sup_run,
            "completed",
            time.perf_counter() - t0,
            TaskStatus.REPOSITORY_ANALYSIS,
            usage=sup_usage,
            summary=f"Classified as {classification.value}; mode={audit_mode}; team={[a.value for a in decision.selected_agents]}",
        )
        if not decision.feasible:
            reason = decision.infeasibility_reason or "Audit task deemed infeasible by Supervisor."
            task = await runner.state_mgr.transition_to(task, TaskStatus.BLOCKED, actor="supervisor", reason=reason)
            state.status = TaskStatus.BLOCKED
            state.error = reason
            await audit_repo.update(audit.id, {"status": "BLOCKED", "error_message": reason}, organization_id=state.organization_id)
            return state

        selected_names = [a.value for a in decision.selected_agents]
        await runner._persist_task_telemetry(
            state,
            {"task_classification": classification.value, "selected_agents": selected_names},
        )
        await audit_repo.update(audit.id, {"selected_agents": selected_names}, organization_id=state.organization_id)

        # --- Stage 2: ResearcherAgent Full Repository Inventory ---
        res_cfg = effective_configs.get(AgentRole.RESEARCHER.value, {})
        res_run = await runner._begin_agent_run(
            state,
            AgentRole.RESEARCHER,
            TaskStatus.REPOSITORY_ANALYSIS,
            message="Researcher inventorying tracked files, dependencies, and bounded source chunks.",
            agent_cfg=res_cfg,
        )
        t0 = time.perf_counter()
        try:
            inv_output = await build_repository_inventory(
                audit_id=audit.id,
                task_id=state.task_id,
                organization_id=state.organization_id,
                repository_id=state.repository_id,
                sandbox=sandbox,
                workspace_id=state.workspace_id,
                archive_manifest=state.archive_manifest,
                blocked_sensitive_files=state.blocked_sensitive_files,
            )
            await file_repo.replace_for_audit(audit.id, state.organization_id, inv_output.files)
            await audit_repo.update(
                audit.id,
                {"inventory": inv_output.summary.model_dump()},
                organization_id=state.organization_id,
            )
            audit.inventory = inv_output.summary

            await _persist_audit_event(
                runner,
                state,
                "audit.inventory.completed",
                "researcher",
                TaskStatus.REPOSITORY_ANALYSIS.value,
                (
                    f"Inventoried {inv_output.summary.total_tracked_files} tracked files; "
                    f"inspected {inv_output.summary.files_actually_inspected}/{inv_output.summary.inspectable_files_count} "
                    f"({inv_output.summary.content_analysis_coverage_pct}% coverage)."
                ),
            )

            res_gw = runner._build_agent_gateway(
                AgentRole.RESEARCHER, effective_configs, task.id, workspace_policy.max_tokens_per_task
            )
            if hasattr(runner.researcher, "investigate_audit"):
                state.research, res_usage = await runner.researcher.investigate_audit(
                    task_id=task.id,
                    task_title=state.title,
                    task_description=state.description,
                    inventory=inv_output,
                    gateway=res_gw,
                    cancel_check=cancel_cb,
                )
            else:
                state.research, res_usage = await runner.researcher.investigate(
                    task_id=task.id,
                    task_title=state.title,
                    task_description=state.description,
                    sandbox=sandbox,
                    workspace_id=state.workspace_id,
                    cancel_check=cancel_cb,
                )
        except Exception as exc:
            await runner._complete_agent_run(
                state, res_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
            )
            raise

        await runner._complete_agent_run(
            state,
            res_run,
            "completed",
            time.perf_counter() - t0,
            TaskStatus.REPOSITORY_ANALYSIS,
            usage=res_usage,
            summary=state.research.summary,
        )
        await runner._persist_task_telemetry(state, {"research": state.research.model_dump()})

        if await cancel_cb():
            return await runner._handle_cancel(task, state)

        # --- Stage 3: Baseline Technical Audit (TestingAgent) ---
        task = await runner.state_mgr.transition_to(
            task,
            TaskStatus.TESTING,
            actor="tester",
            reason="Testing Agent executing real repository checks (tests, lint, typecheck, config, imports, SAST).",
        )
        await audit_repo.update(audit.id, {"status": TaskStatus.TESTING.value}, organization_id=state.organization_id)
        tester_cfg = effective_configs.get(AgentRole.TESTER.value, {})
        test_run = await runner._begin_agent_run(
            state,
            AgentRole.TESTER,
            TaskStatus.TESTING,
            runtime="sandbox",
            message="Testing Agent executing ecosystem-aware repository verification checks.",
            agent_cfg=tester_cfg,
        )
        t0 = time.perf_counter()
        try:
            if hasattr(runner.tester, "run_audit_checks"):
                baseline_testing, static_findings = await runner.tester.run_audit_checks(
                    sandbox,
                    state.workspace_id,
                    inspected_contents=inv_output.inspected_contents if inv_output else None,
                    all_tracked_files=[f.file_path for f in inv_output.files] if inv_output else None,
                    blocked_sensitive_files=inv_output.blocked_sensitive_files if inv_output else None,
                    pre_redacted_secrets=inv_output.pre_redacted_secrets if inv_output else None,
                )
            else:
                baseline_testing = await runner.tester.run_tests(sandbox, state.workspace_id, research=state.research)
                static_findings = []
        except Exception as exc:
            await runner._complete_agent_run(
                state, test_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, runtime="sandbox", error=str(exc)
            )
            raise

        state.testing = baseline_testing
        baseline_verif = await verif_repo.create(
            VerificationResult(
                organization_id=state.organization_id,
                audit_id=audit.id,
                task_id=state.task_id,
                phase="baseline_audit",
                overall_status=baseline_testing.overall_status,  # type: ignore[arg-type]
                passed=baseline_testing.passed,
                total_tests=baseline_testing.total_tests,
                passed_tests=baseline_testing.passed_tests,
                failed_tests=baseline_testing.failed_tests,
                skipped_tests=baseline_testing.skipped_tests,
                lint_passed=baseline_testing.lint_passed,
                typecheck_passed=baseline_testing.typecheck_passed,
                checks=baseline_testing.checks,
                language_results=baseline_testing.language_results,
                commands_run=baseline_testing.commands_run,
                raw_output=baseline_testing.raw_output,
                remaining_failures=[c.check_id for c in baseline_testing.checks if c.status == "FAILED"],
            )
        )
        # Annotate ecosystem inventories with executed check results
        if inv_output and baseline_testing.checks:
            for chk in baseline_testing.checks:
                eco_key = chk.ecosystem
                if eco_key in inv_output.summary.ecosystems:
                    eco_obj = inv_output.summary.ecosystems[eco_key]
                    if chk.command:
                        eco_obj.checks_executed.append(chk.command)
                    if chk.status == "PASSED":
                        eco_obj.checks_passed.append(chk.check_id)
                    elif chk.status == "FAILED":
                        eco_obj.checks_failed.append(chk.check_id)
                    elif chk.status == "BLOCKED":
                        eco_obj.checks_blocked.append(chk.check_id)
                    elif chk.status == "NOT_TESTED":
                        eco_obj.checks_not_tested.append(chk.check_id)

        await audit_repo.update(
            audit.id,
            {
                "checks": [c.model_dump() for c in baseline_testing.checks],
                "inventory": inv_output.summary.model_dump() if inv_output else None,
            },
            organization_id=state.organization_id,
        )
        audit.checks = baseline_testing.checks

        await runner._complete_agent_run(
            state,
            test_run,
            "completed" if baseline_testing.overall_status in ("PASSED", "NOT_TESTED") else "failed",
            time.perf_counter() - t0,
            TaskStatus.TESTING,
            runtime="sandbox",
            summary=f"Status={baseline_testing.overall_status} ({baseline_testing.passed_tests}/{baseline_testing.total_tests} tests, {len(baseline_testing.checks)} checks)",
        )
        await runner._persist_task_telemetry(state, {"test_results": baseline_testing.model_dump()})

        # --- Stage 4: Repository Security Audit (SecurityAgent) ---
        task = await runner.state_mgr.transition_to(
            task,
            TaskStatus.SECURITY_REVIEW,
            actor="security",
            reason="Security Agent inspecting repository SAST, secret exposure, and prompt-injection findings.",
        )
        sec_cfg = effective_configs.get(AgentRole.SECURITY.value, {})
        sec_run = await runner._begin_agent_run(
            state,
            AgentRole.SECURITY,
            TaskStatus.SECURITY_REVIEW,
            runtime="policy_scanner",
            message="Security Agent auditing repository findings and secret redaction.",
            agent_cfg=sec_cfg,
        )
        t0 = time.perf_counter()
        if hasattr(runner.security, "audit_repository_findings"):
            state.security, sec_usage = await runner.security.audit_repository_findings(
                task_id=task.id,
                description=state.description,
                static_findings=static_findings,
                prompt_injection_warnings=inv_output.prompt_injection_warnings if inv_output else [],
                audit_mode=audit_mode,
                gateway=runner._build_agent_gateway(
                    AgentRole.SECURITY, effective_configs, task.id, workspace_policy.max_tokens_per_task
                ),
                cancel_check=cancel_cb,
            )
        else:
            state.security, sec_usage = await runner.security.audit_diff(
                diff_text="",
                description=state.description,
                task_id=task.id,
                cancel_check=cancel_cb,
                no_changes_needed=True,
                research_warnings=inv_output.prompt_injection_warnings if inv_output else None,
            )
        await runner._complete_agent_run(
            state,
            sec_run,
            "completed" if state.security.passed else "failed",
            time.perf_counter() - t0,
            TaskStatus.SECURITY_REVIEW,
            runtime="policy_scanner",
            usage=sec_usage,
            summary=state.security.summary,
        )
        await runner._persist_task_telemetry(state, {"security_results": state.security.model_dump()})

        # --- Stage 5: Root-Cause Analysis & Prioritized Repair Plan (PlannerAgent) ---
        task = await runner.state_mgr.transition_to(
            task,
            TaskStatus.PLANNING,
            actor="planner",
            reason="Correlating symptoms into root causes and drafting prioritized repair plan.",
        )
        await audit_repo.update(audit.id, {"status": TaskStatus.PLANNING.value}, organization_id=state.organization_id)
        plan_cfg = effective_configs.get(AgentRole.PLANNER.value, {})
        plan_run = await runner._begin_agent_run(
            state,
            AgentRole.PLANNER,
            TaskStatus.PLANNING,
            message="Planner grouping findings by root cause and building prioritized repair plan.",
            agent_cfg=plan_cfg,
        )
        t0 = time.perf_counter()
        try:
            synth_gw = runner._build_agent_gateway(
                AgentRole.PLANNER, effective_configs, task.id, workspace_policy.max_tokens_per_task
            )
            synth = await synthesize_audit_findings(
                audit_id=audit.id,
                task_id=state.task_id,
                organization_id=state.organization_id,
                inventory=inv_output,  # type: ignore[arg-type]
                baseline_testing=baseline_testing,
                static_findings=static_findings,
                security_result=state.security,
                gateway=synth_gw,
                cancel_check=cancel_cb,
            )
            findings = synth.findings
            root_causes = synth.root_causes
            await finding_repo.replace_for_audit(audit.id, state.organization_id, findings)
            await rc_repo.replace_for_audit(audit.id, state.organization_id, root_causes)

            repair_plan = build_repair_plan_from_audit(
                audit=audit,
                findings=findings,
                root_causes=root_causes,
                execution_policy=state.execution_policy,
                workspace_policy=workspace_policy,
            )
            await plan_repo.create(repair_plan)

            state.plan = TaskPlan(
                goal=repair_plan.goal,
                summary=repair_plan.summary,
                steps=repair_plan.steps,
                impacted_files=repair_plan.impacted_files,
                acceptance_criteria=state.acceptance_criteria or [
                    "All confirmed defects addressed by root cause",
                    "Regression tests pass without weakening security gates",
                ],
                required_tests=repair_plan.regression_tests,
                compatibility_risks=repair_plan.approval_reasons,
                estimated_complexity="high" if repair_plan.requires_human_approval else ("low" if not repair_plan.requires_code_changes else "medium"),
                task_classification=classification.value,
                selected_agents=[a.value for a in decision.selected_agents],
                requires_plan_approval=repair_plan.requires_human_approval,
                requires_code_changes=repair_plan.requires_code_changes,
                no_change_reason=repair_plan.no_change_reason,
            )
        except Exception as exc:
            await runner._complete_agent_run(
                state, plan_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
            )
            raise

        await runner._complete_agent_run(
            state,
            plan_run,
            "completed",
            time.perf_counter() - t0,
            TaskStatus.PLANNING,
            usage=synth.usage,
            summary=repair_plan.summary,
        )
        await runner._persist_task_telemetry(state, {"plan": state.plan.model_dump()})

        for step in state.plan.steps:
            await runner.step_repo.create(
                TaskStep(
                    organization_id=state.organization_id,
                    task_id=state.task_id,
                    step_number=step.step_number,
                    name=step.title,
                    agent=step.assigned_agent,
                    status="completed" if step.assigned_agent in (AgentRole.RESEARCHER, AgentRole.PLANNER) else "pending",
                )
            )

        await _persist_audit_event(
            runner,
            state,
            "audit.root_causes.synthesized",
            "planner",
            TaskStatus.PLANNING.value,
            f"Identified {len(findings)} finding(s) grouped into {len(root_causes)} root cause(s).",
        )

        # --- Stage 6: Audit-Only Mode OR Clean Repo Short-Circuit ---
        if audit_mode == AuditMode.AUDIT_ONLY.value or not repair_plan.requires_code_changes:
            coder_cfg = effective_configs.get(AgentRole.CODER.value, {})
            skip_msg = (
                "Audit-Only mode: repository files were not modified and no PR was created."
                if audit_mode == AuditMode.AUDIT_ONLY.value
                else "NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE."
            )
            skip_run = await runner._begin_agent_run(
                state,
                AgentRole.CODER,
                TaskStatus.PLANNING,
                runtime="none",
                message=skip_msg,
                agent_cfg=coder_cfg,
            )
            await runner._complete_agent_run(
                state,
                skip_run,
                "skipped",
                0.0,
                TaskStatus.PLANNING,
                runtime="none",
                model_name="none",
                provider="none",
                summary=skip_msg,
            )
            state.diff_summary = DiffSummary()
            await runner._persist_task_telemetry(state, {"diff": state.diff_summary.model_dump(), "pr_status": "skipped"})

            task = await runner.state_mgr.transition_to(
                task,
                TaskStatus.CODE_REVIEW,
                actor="reviewer",
                reason="Reviewing audit findings, coverage, and report completeness.",
            )
            rev_cfg = effective_configs.get(AgentRole.REVIEWER.value, {})
            rev_run = await runner._begin_agent_run(
                state,
                AgentRole.REVIEWER,
                TaskStatus.CODE_REVIEW,
                message="Reviewer validating audit report scope, coverage, and zero-mutation guarantee.",
                agent_cfg=rev_cfg,
            )
            t0 = time.perf_counter()
            state.review, rev_usage = await runner.reviewer.review_changes(
                task_title=state.title,
                task_description=state.description,
                diff_text="",
                acceptance_criteria=state.acceptance_criteria,
                testing=baseline_testing if baseline_testing.passed else None,
                security=None,
                task_id=task.id,
                gateway=runner._build_agent_gateway(
                    AgentRole.REVIEWER, effective_configs, task.id, workspace_policy.max_tokens_per_task
                ),
                cancel_check=cancel_cb,
                no_changes_needed=True,
                no_change_reason=skip_msg,
            )
            await runner._complete_agent_run(
                state,
                rev_run,
                "completed",
                time.perf_counter() - t0,
                TaskStatus.CODE_REVIEW,
                usage=rev_usage,
                summary=state.review.summary,
            )
            await runner._persist_task_telemetry(state, {"review_results": state.review.model_dump()})

            await _persist_audit_event(
                runner,
                state,
                "github.pr.skipped",
                "github",
                TaskStatus.COMPLETED.value,
                f"Skipped branch, commit, and Pull Request: {skip_msg}",
            )
            await audit_repo.update(
                audit.id,
                {"status": TaskStatus.COMPLETED.value, "completed_at": utc_now()},
                organization_id=state.organization_id,
            )
            audit.status = TaskStatus.COMPLETED.value
            summary = await _save_summary_for_audit(
                audit,
                audit_repo=audit_repo,
                finding_repo=finding_repo,
                rc_repo=rc_repo,
                plan_repo=plan_repo,
                exec_repo=exec_repo,
                verif_repo=verif_repo,
                summary_repo=summary_repo,
                runner=runner,
                state=state,
                final_diff=DiffSummary(),
            )
            task = await runner.state_mgr.transition_to(
                task,
                TaskStatus.COMPLETED,
                actor="supervisor",
                reason=summary.headline,
            )
            state.status = TaskStatus.COMPLETED
            return state

        # --- Stage 6b: Plan Approval Gate for Critical/High findings or Strict Policy ---
        approved_plan = await approval_repo.list(
            query={"task_id": task.id, "approval_type": "plan_approval", "status": "approved"},
            organization_id=state.organization_id,
        )
        if repair_plan.requires_human_approval and not approved_plan:
            pending_plan = await approval_repo.list(
                query={"task_id": task.id, "approval_type": "plan_approval", "status": "pending"},
                organization_id=state.organization_id,
            )
            if not pending_plan:
                app = await approval_repo.create(
                    Approval(
                        task_id=task.id,
                        organization_id=task.organization_id,
                        approval_type="plan_approval",
                        requested_by=task.user_id,
                        requested_by_agent="planner",
                        action="Approve Prioritized Root-Cause Repair Plan",
                        risk_level=RiskLevel.HIGH.value,
                        reason=(
                            "Repair plan targets Critical/High or sensitive findings: "
                            + ("; ".join(repair_plan.approval_reasons[:3]) or repair_plan.summary)
                        ),
                        details={
                            "audit_id": audit.id,
                            "plan_summary": repair_plan.summary,
                            "impacted_files": repair_plan.impacted_files,
                            "root_cause_ids": repair_plan.prioritized_root_cause_ids,
                        },
                    )
                )
                if app.id not in audit.approval_ids:
                    audit.approval_ids.append(app.id)
                    await audit_repo.update(
                        audit.id,
                        {"approval_ids": audit.approval_ids, "status": TaskStatus.WAITING_FOR_PLAN_APPROVAL.value},
                        organization_id=state.organization_id,
                    )
            await _save_summary_for_audit(
                audit,
                audit_repo=audit_repo,
                finding_repo=finding_repo,
                rc_repo=rc_repo,
                plan_repo=plan_repo,
                exec_repo=exec_repo,
                verif_repo=verif_repo,
                summary_repo=summary_repo,
                runner=runner,
                state=state,
            )
            task = await runner.state_mgr.transition_to(
                task,
                TaskStatus.WAITING_FOR_PLAN_APPROVAL,
                actor="planner",
                reason="Waiting for human approval of repair plan before modifying code.",
            )
            state.status = TaskStatus.WAITING_FOR_PLAN_APPROVAL
            state.requires_approval = True
            return state
    else:
        # Resuming after plan approval -> load persisted audit state from MongoDB
        findings, _ = await finding_repo.list_for_audit(audit.id, state.organization_id, limit=500)
        root_causes = await rc_repo.list_for_audit(audit.id, state.organization_id)
        repair_plan = await plan_repo.get_latest_for_audit(audit.id, state.organization_id)
        verifs = await verif_repo.list_for_audit(audit.id, state.organization_id)
        baseline_verif = verifs[0] if verifs else None
        if repair_plan:
            await plan_repo.update(
                repair_plan.id,
                {"status": "approved", "approved_at": utc_now()},
                organization_id=state.organization_id,
            )

    # =========================================================================
    # AUDIT_AND_FIX REPAIR, VERIFICATION, SECURITY, REVIEW & PR STAGE
    # =========================================================================
    if await cancel_cb():
        return await runner._handle_cancel(task, state)

    if task.status != TaskStatus.IMPLEMENTATION:
        task = await runner.state_mgr.transition_to(
            task,
            TaskStatus.IMPLEMENTATION,
            actor="coder",
            reason="Implementing approved root-cause repair plan inside isolated sandbox.",
        )
    await audit_repo.update(audit.id, {"status": TaskStatus.IMPLEMENTATION.value}, organization_id=state.organization_id)

    coder_cfg = effective_configs.get(AgentRole.CODER.value, {})
    coder_run = await runner._begin_agent_run(
        state,
        AgentRole.CODER,
        TaskStatus.IMPLEMENTATION,
        runtime=runner._get_coder_runtime_name() if hasattr(runner, "_get_coder_runtime_name") else "openhands",
        message="Coding Agent applying root-cause fixes inside isolated sandbox.",
        agent_cfg=coder_cfg,
    )
    repair_ctx = (
        _build_audit_repair_prompt_context(repair_plan, root_causes, findings, baseline_verif)
        if repair_plan
        else state.description
    )
    t0 = time.perf_counter()
    try:
        coder_kwargs: Dict[str, Any] = {
            "task_id": task.id,
            "organization_id": state.organization_id,
            "run_id": task.trace_id or uuid.uuid4().hex[:12],
            "task_title": state.title,
            "task_description": state.description,
            "workspace_id": state.workspace_id,
            "sandbox": sandbox,
            "research": state.research,
            "plan": state.plan,
            "repair_context": repair_ctx,
            "acceptance_criteria": state.acceptance_criteria,
            "constraints": state.constraints,
            "timeout_seconds": coder_cfg.get("timeout_seconds") or 300,
            "on_tool_call": on_tool_call,
            "cancel_check": cancel_cb,
        }
        if coder_cfg.get("is_model_overridden"):
            if runner._accepts_kwarg(runner.coder.execute_code_changes, "model_provider"):
                coder_kwargs["model_provider"] = coder_cfg.get("model_provider")
            if runner._accepts_kwarg(runner.coder.execute_code_changes, "model_name"):
                coder_kwargs["model_name"] = coder_cfg.get("model_name")
        if coder_cfg.get("temperature") is not None and runner._accepts_kwarg(runner.coder.execute_code_changes, "temperature"):
            coder_kwargs["temperature"] = coder_cfg.get("temperature")
        if coder_cfg.get("max_tokens") is not None and runner._accepts_kwarg(runner.coder.execute_code_changes, "max_tokens"):
            coder_kwargs["max_tokens"] = coder_cfg.get("max_tokens")
        if coder_cfg.get("allowed_tools") and runner._accepts_kwarg(runner.coder.execute_code_changes, "allowed_tools"):
            coder_kwargs["allowed_tools"] = coder_cfg.get("allowed_tools")
        state.coding = await runner.coder.execute_code_changes(**coder_kwargs)
    except Exception as exc:
        await runner._complete_agent_run(
            state, coder_run, "failed", time.perf_counter() - t0, TaskStatus.FAILED, error=str(exc)
        )
        raise

    state.diff_summary = state.coding.diff_summary
    await runner._complete_agent_run(
        state,
        coder_run,
        "completed",
        time.perf_counter() - t0,
        TaskStatus.IMPLEMENTATION,
        in_tokens=state.coding.input_tokens,
        out_tokens=state.coding.output_tokens,
        provider=state.coding.provider_used,
        model_name=state.coding.model_used,
        runtime=state.coding.runtime_used,
        summary=state.coding.summary,
    )
    await runner._persist_task_telemetry(state, {"diff": state.diff_summary.model_dump()})

    pre_evidence = (baseline_verif.raw_output[-2000:] if baseline_verif and baseline_verif.raw_output else "")
    initial_exec = await exec_repo.create(
        RepairExecution(
            organization_id=state.organization_id,
            audit_id=audit.id,
            task_id=state.task_id,
            root_cause_ids=(repair_plan.prioritized_root_cause_ids if repair_plan else []),
            attempt_number=1,
            agent="coder",
            runtime_used=state.coding.runtime_used,
            provider_used=state.coding.provider_used,
            model_used=state.coding.model_used,
            modified_files=state.coding.modified_files,
            diff_summary=state.diff_summary,
            commands_executed=state.coding.commands_executed,
            pre_repair_failure_evidence=pre_evidence,
            status="succeeded" if state.diff_summary.files_changed > 0 else "failed",
            summary=state.coding.summary,
        )
    )

    if not state.diff_summary or state.diff_summary.files_changed == 0:
        err = f"Repair stage produced zero file changes for confirmed defects: {state.coding.summary[:300]}"
        task = await runner.state_mgr.transition_to(task, TaskStatus.FAILED, actor="coder", reason=err)
        state.status = TaskStatus.FAILED
        state.error = err
        await audit_repo.update(audit.id, {"status": "FAILED", "error_message": err}, organization_id=state.organization_id)
        await _save_summary_for_audit(
            audit,
            audit_repo=audit_repo,
            finding_repo=finding_repo,
            rc_repo=rc_repo,
            plan_repo=plan_repo,
            exec_repo=exec_repo,
            verif_repo=verif_repo,
            summary_repo=summary_repo,
            runner=runner,
            state=state,
        )
        return state

    # --- Post-Repair Verification & Bounded RepairAgent Loop ---
    task = await runner.state_mgr.transition_to(
        task,
        TaskStatus.TESTING,
        actor="tester",
        reason="Re-running failing tests and full regression suite after root-cause repair.",
    )
    tester_cfg = effective_configs.get(AgentRole.TESTER.value, {})
    repair_cfg = effective_configs.get(AgentRole.REPAIR.value, {})
    post_test_run = await runner._begin_agent_run(
        state,
        AgentRole.TESTER,
        TaskStatus.TESTING,
        runtime="sandbox",
        message="Running targeted & regression checks after repair.",
        agent_cfg=tester_cfg,
    )
    t0 = time.perf_counter()
    if hasattr(runner.tester, "run_audit_checks"):
        post_testing, post_static_findings = await runner.tester.run_audit_checks(
            sandbox,
            state.workspace_id,
            blocked_sensitive_files=state.blocked_sensitive_files,
        )
    else:
        post_testing = await runner.tester.run_tests(sandbox, state.workspace_id, research=state.research)
        post_static_findings = []
    state.testing = post_testing

    await exec_repo.update(
        initial_exec.id,
        {"post_repair_output": post_testing.raw_output[-3000:]},
        organization_id=state.organization_id,
    )
    await verif_repo.create(
        VerificationResult(
            organization_id=state.organization_id,
            audit_id=audit.id,
            task_id=state.task_id,
            phase="final_regression",
            repair_execution_id=initial_exec.id,
            overall_status=post_testing.overall_status,  # type: ignore[arg-type]
            passed=post_testing.passed,
            total_tests=post_testing.total_tests,
            passed_tests=post_testing.passed_tests,
            failed_tests=post_testing.failed_tests,
            skipped_tests=post_testing.skipped_tests,
            lint_passed=post_testing.lint_passed,
            typecheck_passed=post_testing.typecheck_passed,
            checks=post_testing.checks,
            language_results=post_testing.language_results,
            commands_run=post_testing.commands_run,
            raw_output=post_testing.raw_output,
            diff_inspected=True,
            remaining_failures=[c.check_id for c in post_testing.checks if c.status == "FAILED"],
        )
    )
    await runner._complete_agent_run(
        state,
        post_test_run,
        "completed" if (post_testing.passed or (post_testing.overall_status == "NOT_TESTED" and not post_static_findings)) else "failed",
        time.perf_counter() - t0,
        TaskStatus.TESTING,
        runtime="sandbox",
        summary=f"Post-repair status={post_testing.overall_status} ({post_testing.passed_tests}/{post_testing.total_tests} tests)",
    )
    await runner._persist_task_telemetry(state, {"test_results": post_testing.model_dump()})

    # Invoke RepairAgent when real test/static failures remain
    while (post_testing.overall_status == "FAILED" or post_testing.repair_needed) and state.repair_count < state.max_repairs:
        if await cancel_cb():
            return await runner._handle_cancel(task, state)
        if not repair_cfg.get("enabled", True) and state.execution_policy != "strict":
            break
        state.repair_count += 1
        task = await runner.state_mgr.transition_to(
            task,
            TaskStatus.REPAIRING,
            actor="repair",
            reason=f"Repair Agent resolving remaining failure (attempt {state.repair_count}/{state.max_repairs}).",
        )
        rep_run = await runner._begin_agent_run(
            state,
            AgentRole.REPAIR,
            TaskStatus.REPAIRING,
            message=f"Repair Agent attempt {state.repair_count}/{state.max_repairs}.",
            agent_cfg=repair_cfg,
        )
        t0 = time.perf_counter()
        rep_res, rep_usage = await runner.repair_agent.diagnose_and_repair(
            task_id=task.id,
            organization_id=state.organization_id,
            run_id=task.trace_id or uuid.uuid4().hex[:8],
            attempt_number=state.repair_count,
            max_attempts=state.max_repairs,
            task_title=state.title,
            task_description=state.description,
            failing_test=post_testing,
            sandbox=sandbox,
            workspace_id=state.workspace_id,
            research=state.research,
            plan=state.plan,
            gateway=runner._build_agent_gateway(
                AgentRole.REPAIR, effective_configs, task.id, workspace_policy.max_tokens_per_task
            ),
            coder_overrides={
                "model_provider": coder_cfg.get("model_provider") if coder_cfg.get("is_model_overridden") else None,
                "model_name": coder_cfg.get("model_name") if coder_cfg.get("is_model_overridden") else None,
                "temperature": coder_cfg.get("temperature"),
                "max_tokens": coder_cfg.get("max_tokens"),
                "timeout_seconds": coder_cfg.get("timeout_seconds"),
                "allowed_tools": coder_cfg.get("allowed_tools"),
            },
            on_tool_call=on_tool_call,
            cancel_check=cancel_cb,
        )
        await runner._complete_agent_run(
            state,
            rep_run,
            "completed" if rep_res.fixed else "failed",
            time.perf_counter() - t0,
            TaskStatus.REPAIRING,
            usage=rep_usage,
            summary=rep_res.root_cause,
        )
        state.diff_summary = await sandbox.collect_diff(state.workspace_id)
        if hasattr(runner.tester, "run_audit_checks"):
            post_testing, post_static_findings = await runner.tester.run_audit_checks(
                sandbox, state.workspace_id, blocked_sensitive_files=state.blocked_sensitive_files
            )
        elif rep_res.testing_result:
            post_testing = rep_res.testing_result
        state.testing = post_testing

        rep_exec = await exec_repo.create(
            RepairExecution(
                organization_id=state.organization_id,
                audit_id=audit.id,
                task_id=state.task_id,
                root_cause_ids=(repair_plan.prioritized_root_cause_ids if repair_plan else []),
                attempt_number=state.repair_count + 1,
                agent="repair",
                modified_files=rep_res.modified_files,
                diff_summary=state.diff_summary,
                post_repair_output=post_testing.raw_output[-3000:],
                status="succeeded" if post_testing.overall_status != "FAILED" else "failed",
                summary=rep_res.root_cause,
            )
        )
        await verif_repo.create(
            VerificationResult(
                organization_id=state.organization_id,
                audit_id=audit.id,
                task_id=state.task_id,
                phase="final_regression",
                repair_execution_id=rep_exec.id,
                overall_status=post_testing.overall_status,  # type: ignore[arg-type]
                passed=post_testing.passed,
                total_tests=post_testing.total_tests,
                passed_tests=post_testing.passed_tests,
                failed_tests=post_testing.failed_tests,
                skipped_tests=post_testing.skipped_tests,
                lint_passed=post_testing.lint_passed,
                typecheck_passed=post_testing.typecheck_passed,
                checks=post_testing.checks,
                language_results=post_testing.language_results,
                commands_run=post_testing.commands_run,
                raw_output=post_testing.raw_output,
                diff_inspected=True,
                remaining_failures=[c.check_id for c in post_testing.checks if c.status == "FAILED"],
            )
        )
        await runner._persist_task_telemetry(
            state, {"diff": state.diff_summary.model_dump(), "test_results": post_testing.model_dump()}
        )
        if rep_res.escalated or (post_testing.overall_status != "FAILED" and not post_testing.repair_needed):
            if task.status == TaskStatus.REPAIRING:
                task = await runner.state_mgr.transition_to(
                    task, TaskStatus.TESTING, actor="tester", reason="Re-verified checks after RepairAgent."
                )
            break

    # Determine truthfully whether repairs passed verification
    baseline_failed_ids = {c.check_id for c in (baseline_verif.checks if baseline_verif else []) if c.status == "FAILED"}
    post_check_map = {c.check_id: c.status for c in post_testing.checks}
    post_failed_ids = {c.check_id for c in post_testing.checks if c.status == "FAILED"}
    baseline_all_resolved = all(post_check_map.get(cid) == "PASSED" for cid in baseline_failed_ids)
    verification_failed = bool(post_failed_ids) or (bool(baseline_failed_ids) and not baseline_all_resolved) or (
        post_testing.overall_status == "BLOCKED"
        and not baseline_failed_ids
    )

    if verification_failed:
        err = f"Post-repair verification failed ({post_testing.overall_status}); remaining failing checks: {sorted(post_failed_ids)}."
        task = await runner.state_mgr.transition_to(task, TaskStatus.FAILED, actor="repair", reason=err)
        state.status = TaskStatus.FAILED
        state.error = err
        await audit_repo.update(audit.id, {"status": "FAILED", "error_message": err, "final_diff": state.diff_summary.model_dump()}, organization_id=state.organization_id)
        await _save_summary_for_audit(
            audit,
            audit_repo=audit_repo,
            finding_repo=finding_repo,
            rc_repo=rc_repo,
            plan_repo=plan_repo,
            exec_repo=exec_repo,
            verif_repo=verif_repo,
            summary_repo=summary_repo,
            runner=runner,
            state=state,
            final_diff=state.diff_summary,
        )
        return state

    # Update finding & root cause statuses now that verification passed
    for f in findings:
        if f.nature == "confirmed_defect":
            await finding_repo.update(f.id, {"status": "fixed"}, organization_id=state.organization_id)
    for rc in root_causes:
        if any(f.root_cause_id == rc.root_cause_id and f.nature == "confirmed_defect" for f in findings):
            await rc_repo.update(rc.id, {"status": "repaired"}, organization_id=state.organization_id)

    # --- Post-Repair Security Diff Audit ---
    diff_text = "\n".join(f.patch for f in state.diff_summary.files if f.patch)
    task = await runner.state_mgr.transition_to(
        task,
        TaskStatus.SECURITY_REVIEW,
        actor="security",
        reason="Security Agent verifying final diff and ensuring no security gates were weakened.",
    )
    sec_cfg = effective_configs.get(AgentRole.SECURITY.value, {})
    sec_run2 = await runner._begin_agent_run(
        state,
        AgentRole.SECURITY,
        TaskStatus.SECURITY_REVIEW,
        message="Auditing post-repair diff for vulnerabilities, secrets, and security gate preservation.",
        agent_cfg=sec_cfg,
    )
    t0 = time.perf_counter()
    state.security, sec_usage2 = await runner.security.audit_diff(
        diff_text=diff_text,
        description=state.description,
        task_id=task.id,
        gateway=runner._build_agent_gateway(
            AgentRole.SECURITY, effective_configs, task.id, workspace_policy.max_tokens_per_task
        ),
        cancel_check=cancel_cb,
    )
    await runner._complete_agent_run(
        state,
        sec_run2,
        "completed" if state.security.passed else "failed",
        time.perf_counter() - t0,
        TaskStatus.SECURITY_REVIEW,
        usage=sec_usage2,
        summary=state.security.summary,
    )
    await runner._persist_task_telemetry(state, {"security_results": state.security.model_dump()})
    if not state.security.passed or state.security.blocked:
        task = await runner.state_mgr.transition_to(task, TaskStatus.BLOCKED, actor="security", reason=state.security.summary)
        state.status = TaskStatus.BLOCKED
        state.error = state.security.summary
        await audit_repo.update(audit.id, {"status": "BLOCKED", "error_message": state.security.summary}, organization_id=state.organization_id)
        await _save_summary_for_audit(
            audit,
            audit_repo=audit_repo,
            finding_repo=finding_repo,
            rc_repo=rc_repo,
            plan_repo=plan_repo,
            exec_repo=exec_repo,
            verif_repo=verif_repo,
            summary_repo=summary_repo,
            runner=runner,
            state=state,
            final_diff=state.diff_summary,
        )
        return state

    # --- Post-Repair Peer Code Review ---
    task = await runner.state_mgr.transition_to(
        task,
        TaskStatus.CODE_REVIEW,
        actor="reviewer",
        reason="Code Reviewer validating final diff, root-cause fixes, and post-fix regression tests.",
    )
    rev_cfg = effective_configs.get(AgentRole.REVIEWER.value, {})
    rev_run2 = await runner._begin_agent_run(
        state,
        AgentRole.REVIEWER,
        TaskStatus.CODE_REVIEW,
        message="Reviewing final repair diff and regression test evidence.",
        agent_cfg=rev_cfg,
    )
    t0 = time.perf_counter()
    state.review, rev_usage2 = await runner.reviewer.review_changes(
        task_title=state.title,
        task_description=state.description,
        diff_text=diff_text,
        acceptance_criteria=state.acceptance_criteria,
        testing=post_testing,
        security=state.security,
        task_id=task.id,
        gateway=runner._build_agent_gateway(
            AgentRole.REVIEWER, effective_configs, task.id, workspace_policy.max_tokens_per_task
        ),
        cancel_check=cancel_cb,
        allow_not_tested=(post_testing.overall_status == "NOT_TESTED" and not post_failed_ids),
    )
    await runner._complete_agent_run(
        state,
        rev_run2,
        "completed" if state.review.status == "approved" else "failed",
        time.perf_counter() - t0,
        TaskStatus.CODE_REVIEW,
        usage=rev_usage2,
        summary=state.review.summary,
    )
    await runner._persist_task_telemetry(state, {"review_results": state.review.model_dump()})

    if state.review.status != "approved":
        target_fail = TaskStatus.BLOCKED if state.review.status == "blocked" else TaskStatus.FAILED
        task = await runner.state_mgr.transition_to(task, target_fail, actor="reviewer", reason=state.review.summary)
        state.status = target_fail
        state.error = state.review.summary
        await audit_repo.update(audit.id, {"status": target_fail.value, "error_message": state.review.summary}, organization_id=state.organization_id)
        await _save_summary_for_audit(
            audit,
            audit_repo=audit_repo,
            finding_repo=finding_repo,
            rc_repo=rc_repo,
            plan_repo=plan_repo,
            exec_repo=exec_repo,
            verif_repo=verif_repo,
            summary_repo=summary_repo,
            runner=runner,
            state=state,
            final_diff=state.diff_summary,
        )
        return state

    # Capture staged changes and check Execution / PR approval gate
    await runner._capture_staged_changes(sandbox, state)
    await runner._save_staged_artifacts(state)
    await audit_repo.update(
        audit.id,
        {"final_diff": state.diff_summary.model_dump(), "checks": [c.model_dump() for c in post_testing.checks]},
        organization_id=state.organization_id,
    )
    audit.final_diff = state.diff_summary
    audit.checks = post_testing.checks

    changed_paths = [f.file_path for f in state.diff_summary.files]
    needs_approval, risk_lvl, approval_reason = runner.policy_engine.evaluate_execution(
        action="create_pull_request",
        execution_policy=state.execution_policy,
        workspace_policy=workspace_policy,
        changed_files=changed_paths,
    )
    approved_exec = await approval_repo.list(
        query={"task_id": task.id, "approval_type": "execution_approval", "status": "approved"},
        organization_id=state.organization_id,
    )
    if needs_approval and not approved_exec:
        pending_exec = await approval_repo.list(
            query={"task_id": task.id, "approval_type": "execution_approval", "status": "pending"},
            organization_id=state.organization_id,
        )
        if not pending_exec:
            app = await approval_repo.create(
                Approval(
                    task_id=task.id,
                    organization_id=task.organization_id,
                    approval_type="execution_approval",
                    requested_by=task.user_id,
                    requested_by_agent="reviewer",
                    action="Authorize Branch, Commit & GitHub Pull Request for Audit Repairs",
                    risk_level=risk_lvl.value,
                    reason=approval_reason,
                    details={
                        "audit_id": audit.id,
                        "files_changed": state.diff_summary.files_changed,
                        "working_branch": state.working_branch,
                        "base_branch": state.base_branch,
                    },
                    diff=diff_text[:20000],
                )
            )
            if app.id not in audit.approval_ids:
                audit.approval_ids.append(app.id)
                await audit_repo.update(
                    audit.id,
                    {"approval_ids": audit.approval_ids, "status": TaskStatus.WAITING_FOR_APPROVAL.value},
                    organization_id=state.organization_id,
                )
        await _save_summary_for_audit(
            audit,
            audit_repo=audit_repo,
            finding_repo=finding_repo,
            rc_repo=rc_repo,
            plan_repo=plan_repo,
            exec_repo=exec_repo,
            verif_repo=verif_repo,
            summary_repo=summary_repo,
            runner=runner,
            state=state,
            final_diff=state.diff_summary,
        )
        task = await runner.state_mgr.transition_to(
            task,
            TaskStatus.WAITING_FOR_APPROVAL,
            actor="reviewer",
            reason=approval_reason,
            metadata={"files_changed": state.diff_summary.files_changed},
        )
        state.status = TaskStatus.WAITING_FOR_APPROVAL
        state.requires_approval = True
        state.approval_reason = approval_reason
        return state

    task, state = await runner._publish_github_pr(
        task=task,
        state=state,
        target_repo=target_repo,
        gh_token=gh_token,
        custom_pr_body=await _build_pr_body(
            state=state,
            audit=audit,
            rc_repo=rc_repo,
            verif_repo=verif_repo,
        ),
    )
    await audit_repo.update(
        audit.id,
        {
            "status": state.status.value,
            "pull_request_url": state.pull_request_url,
            "pull_request_number": state.pull_request_number,
            "commit_sha": state.commit_sha,
            "completed_at": utc_now(),
        },
        organization_id=state.organization_id,
    )
    audit.pull_request_url = state.pull_request_url
    audit.pull_request_number = state.pull_request_number
    audit.commit_sha = state.commit_sha
    await _save_summary_for_audit(
        audit,
        audit_repo=audit_repo,
        finding_repo=finding_repo,
        rc_repo=rc_repo,
        plan_repo=plan_repo,
        exec_repo=exec_repo,
        verif_repo=verif_repo,
        summary_repo=summary_repo,
        runner=runner,
        state=state,
        final_diff=state.diff_summary,
    )
    return state


async def _build_pr_body(
    *,
    state: AgentTaskState,
    audit: RepositoryAudit,
    rc_repo: RootCauseRepository,
    verif_repo: VerificationResultRepository,
) -> str:
    rcs = await rc_repo.list_for_audit(audit.id, audit.organization_id)
    verifs = await verif_repo.list_for_audit(audit.id, audit.organization_id)
    latest = verifs[-1] if verifs else None
    lines = [
        "## AegisCode Full Repository Health Audit — Verified Root-Cause Repair",
        "",
        f"- **Audit ID:** `{audit.id}`",
        f"- **Base Commit SHA:** `{state.base_commit or 'unknown'}`",
        f"- **Root Causes Addressed:** {len(rcs)}",
        "",
        "### Root Causes",
    ]
    for rc in rcs[:10]:
        lines.append(f"- **{rc.root_cause_id}** [{rc.severity}] `{rc.primary_file}`: {rc.title} — {rc.root_cause_explanation[:200]}")
    lines.extend([
        "",
        "### Post-Fix Verification",
        f"- Overall Verification Status: **{latest.overall_status if latest else 'N/A'}**",
        f"- Tests: `{latest.passed_tests if latest else 0}/{latest.total_tests if latest else 0}` passed",
        f"- Security Audit: **{'PASSED' if state.security and state.security.passed else 'FAILED'}**",
        f"- Code Review: **{state.review.status.upper() if state.review else 'N/A'}**",
    ])
    return "\n".join(lines)
