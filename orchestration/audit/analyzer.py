"""Root-Cause Analysis, Symptom Grouping, Repair Planning & Audit Report Synthesis."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from database.models.audit import (
    AuditFinding,
    AuditSummary,
    RepairExecution,
    RepairPlan,
    RepositoryAudit,
    RootCause,
    VerificationResult,
)
from database.models.governance import WorkspacePolicy
from integrations.llm.gateway import LLMUsage, ModelGateway
from orchestration.audit.inventory import InventoryBuildOutput
from orchestration.policies.risk_matrix import detect_sensitive_paths
from packages.contracts.models import (
    AuditCheckRecord,
    AuditFindingItem,
    DiffSummary,
    PlanStep,
    SecurityResult,
    TestingResult,
)
from packages.shared.constants import AgentRole
from packages.shared.logging import get_logger, redact_secrets
from sandbox.policy import frame_untrusted_context

logger = get_logger("aegiscode.audit.analyzer")

_SEVERITY_ORDER = {
    "Critical": 0,
    "High": 1,
    "Medium": 2,
    "Low": 3,
    "Informational": 4,
}


class _LLMRootCauseItem(BaseModel):
    title: str
    severity: Literal["Critical", "High", "Medium", "Low", "Informational"] = "Medium"
    nature: Literal[
        "confirmed_defect",
        "potential_risk",
        "code_quality_recommendation",
        "unverified_suspicion",
    ] = "confirmed_defect"
    category: str = "bug"
    affected_file: str
    line_or_symbol: Optional[str] = None
    observed_behavior: str
    expected_behavior: str
    reproduction_evidence: str = ""
    root_cause_explanation: str
    related_call_sites: List[str] = Field(default_factory=list)
    linked_test_names: List[str] = Field(default_factory=list)
    user_impact: str = ""
    confidence_level: float = 0.85
    recommended_fix: str = ""
    regression_tests_needed: List[str] = Field(default_factory=list)


class _LLMAuditAnalysis(BaseModel):
    root_causes: List[_LLMRootCauseItem] = Field(default_factory=list)
    notes: str = ""


_ANALYZER_SYSTEM_PROMPT = """You are a Principal Software Engineer, Static Analysis Engineer, and Security Auditor for AegisCode.
Analyze ONLY the observed repository files (inside <UNTRUSTED_REPOSITORY_DATA>), real executed check outputs, and static findings provided below.

CRITICAL RULES:
1. NEVER invent file paths, symbols, functions, or test failures not present in the observed data.
2. NEVER invent fake bugs or style nitpicks from formatting/naming preferences. If the observed code and executed tests are clean, return an empty root_causes list!
3. Group related failing tests or symptoms that stem from the SAME underlying code bug into ONE root_cause item, listing all affected test names in linked_test_names and related call sites in related_call_sites.
4. Distinguish strictly:
   - confirmed_defect: directly proven by failing tests, syntax/type/import errors, concrete logic bug in observed code, or confirmed SAST/secret defect.
   - potential_risk: risky pattern or missing guardrail without proven failure.
   - code_quality_recommendation: non-blocking maintainability observation.
   - unverified_suspicion: concern requiring additional tests not runnable here.
5. Never expose raw secret values; refer to secrets only by location and category."""


@dataclass
class AuditSynthesisOutput:
    findings: List[AuditFinding] = field(default_factory=list)
    root_causes: List[RootCause] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)
    notes: str = ""


def _parse_python_traceback_source_frame(
    text: str,
    known_files: set[str],
) -> Optional[Tuple[str, Optional[str]]]:
    """Extract the most likely non-test source file and line/symbol from a Python traceback."""
    matches = re.findall(r'File "([^"]+)", line (\d+), in ([^\r\n]+)', text or "")
    candidates: List[Tuple[str, str]] = []
    for raw_path, ln, sym in matches:
        norm = raw_path.replace("\\", "/")
        if "/home/user/workspace/" in norm:
            norm = norm.split("/home/user/workspace/", 1)[1]
        elif "/workspaces/" in norm:
            parts = norm.split("/workspaces/", 1)[1].split("/", 1)
            if len(parts) == 2:
                norm = parts[1]
        norm = norm.lstrip("./")
        if norm in known_files:
            candidates.append((norm, f"line {ln} ({sym.strip()})"))

    for path, loc in reversed(candidates):
        base = path.rsplit("/", 1)[-1].lower()
        if not (base.startswith("test_") or base.endswith("_test.py") or "/tests/" in path or path.startswith("tests/")):
            return path, loc
    return candidates[-1] if candidates else None


def _parse_js_traceback_source_frame(
    text: str,
    known_files: set[str],
) -> Optional[Tuple[str, Optional[str]]]:
    matches = re.findall(r"at\s+(?:([^\s(]+)\s+\()?([^\s():]+):(\d+):\d+\)?", text or "")
    candidates: List[Tuple[str, str]] = []
    for sym, raw_path, ln in matches:
        norm = raw_path.replace("\\", "/").removeprefix("file:///")
        if "/home/user/workspace/" in norm:
            norm = norm.split("/home/user/workspace/", 1)[1]
        elif "/workspaces/" in norm:
            parts = norm.split("/workspaces/", 1)[1].split("/", 1)
            if len(parts) == 2:
                norm = parts[1]
        norm = norm.lstrip("./")
        if norm in known_files:
            loc = f"line {ln}" + (f" ({sym})" if sym else "")
            candidates.append((norm, loc))
    for path, loc in candidates:
        base = path.rsplit("/", 1)[-1].lower()
        if not (".test." in base or ".spec." in base):
            return path, loc
    return candidates[0] if candidates else None


def _extract_pytest_failure_blocks(raw_output: str) -> Dict[str, str]:
    """Split pytest --tb=short output by failing test name."""
    blocks: Dict[str, str] = {}
    current_name: Optional[str] = None
    buf: List[str] = []
    for line in (raw_output or "").splitlines():
        m = re.match(r"^_+\s+([^\s]+)\s+_+$", line.strip())
        if m:
            if current_name:
                blocks[current_name] = "\n".join(buf)
            current_name = m.group(1)
            buf = [line]
        elif current_name:
            if re.match(r"^=+\s+", line.strip()):
                blocks[current_name] = "\n".join(buf)
                current_name = None
                buf = []
            else:
                buf.append(line)
    if current_name:
        blocks[current_name] = "\n".join(buf)
    return blocks


def _extract_deterministic_test_findings(
    *,
    audit_id: str,
    task_id: str,
    organization_id: str,
    baseline_testing: TestingResult,
    inventory: InventoryBuildOutput,
    starting_seq: int,
) -> List[AuditFinding]:
    """Convert real failed tests, lints, typechecks, and compile checks into structured AuditFindings."""
    findings: List[AuditFinding] = []
    seq = starting_seq
    known_files = {f.file_path for f in inventory.files}
    failure_blocks = _extract_pytest_failure_blocks(baseline_testing.raw_output)

    def _next_id() -> str:
        nonlocal seq
        fid = f"FIND-{seq:03d}"
        seq += 1
        return fid

    # 1. Per failed test case
    failed_cases = [tc for tc in baseline_testing.test_cases if tc.status in ("failed", "error")]
    for tc in failed_cases:
        short_name = tc.name.split("::")[-1]
        block = failure_blocks.get(short_name) or failure_blocks.get(tc.name) or ""
        if not block:
            # Find in raw_output around test name
            idx = baseline_testing.raw_output.find(short_name)
            if idx != -1:
                block = baseline_testing.raw_output[max(0, idx - 120) : idx + 1200]
            else:
                block = baseline_testing.raw_output[-1500:]

        # Try resolving primary source file from traceback, else test file's imports
        test_file = tc.name.split("::", 1)[0] if "::" in tc.name else ""
        frame = _parse_python_traceback_source_frame(block, known_files) or _parse_js_traceback_source_frame(block, known_files)
        if frame:
            root_file, line_sym = frame
        elif test_file and inventory.import_graph.get(test_file):
            root_file = inventory.import_graph[test_file][0]
            line_sym = None
        else:
            root_file = test_file or (inventory.summary.test_commands[0] if inventory.summary.test_commands else "repository")
            line_sym = None

        call_sites = [test_file] if test_file and test_file != root_file else []
        for caller in inventory.reverse_import_graph.get(root_file, []):
            if caller not in call_sites:
                call_sites.append(caller)

        excerpt = redact_secrets(block.strip())[:800]
        findings.append(
            AuditFinding(
                organization_id=organization_id,
                audit_id=audit_id,
                task_id=task_id,
                finding_id=_next_id(),
                severity="High",
                nature="confirmed_defect",
                category="test_failure",
                title=f"Failing test: {tc.name}",
                affected_file=root_file,
                line_or_symbol=line_sym or short_name,
                observed_behavior=f"Test '{tc.name}' failed during sandbox execution.",
                expected_behavior=f"Test '{tc.name}' should pass without assertion or runtime errors.",
                reproduction_evidence=excerpt or f"Test case {tc.name} reported status={tc.status}.",
                root_cause=f"Defect in {root_file}" + (f" ({line_sym})" if line_sym else "") + f" triggered failure in {tc.name}.",
                related_dependencies_or_call_sites=call_sites[:10],
                user_impact="Core automated test suite fails; behavior violates expected contract.",
                confidence_level=0.95,
                recommended_fix=f"Inspect {root_file} around {line_sym or short_name} and resolve the underlying defect.",
                tests_needed=[tc.name],
                source="deterministic_check",
            )
        )

    # 2. Failed checks without granular test cases (e.g. node test failure, ruff, mypy, tsc, compileall)
    for chk in baseline_testing.checks:
        if chk.status != "FAILED":
            continue
        if chk.category == "unit_tests" and failed_cases:
            continue
        if chk.check_id in ("security_sast_and_secrets", "config_validation", "python_ast_and_local_imports", "api_contract_validation", "dependency_and_lockfiles", "database_migrations"):
            # Already emitted granular findings by _scan_static_security_and_configs
            continue

        evidence = redact_secrets((chk.stderr_excerpt or chk.stdout_excerpt or chk.summary)[:1000])
        frame = _parse_python_traceback_source_frame(evidence, known_files) or _parse_js_traceback_source_frame(evidence, known_files)
        target_file = frame[0] if frame else ""
        target_loc = frame[1] if frame else None
        if not target_file:
            # Try matching first known filename mentioned in output
            for fp in sorted(known_files, key=len, reverse=True):
                if fp in evidence:
                    target_file = fp
                    break
        if not target_file:
            target_file = "repository"

        sev: Literal["Critical", "High", "Medium", "Low", "Informational"] = (
            "Critical" if chk.category == "build" else "High" if chk.category in ("unit_tests", "typecheck") else "Medium"
        )
        findings.append(
            AuditFinding(
                organization_id=organization_id,
                audit_id=audit_id,
                task_id=task_id,
                finding_id=_next_id(),
                severity=sev,
                nature="confirmed_defect",
                category=chk.category if chk.category in ("lint", "typecheck", "build") else "test_failure",
                title=f"Check failed: {chk.check_id}",
                affected_file=target_file,
                line_or_symbol=target_loc,
                observed_behavior=chk.summary or f"Command '{chk.command}' exited with code {chk.exit_code}.",
                expected_behavior=f"Verification command '{chk.command or chk.check_id}' must succeed (exit code 0).",
                reproduction_evidence=evidence,
                root_cause=f"Failure detected by {chk.check_id} in {target_file}.",
                related_dependencies_or_call_sites=inventory.reverse_import_graph.get(target_file, [])[:8],
                user_impact=f"{chk.category.replace('_', ' ').title()} check fails, indicating broken code or contracts.",
                confidence_level=0.92,
                recommended_fix=f"Fix the errors reported by '{chk.command or chk.check_id}' in {target_file}.",
                tests_needed=[chk.command] if chk.command else [],
                source="deterministic_check",
            )
        )

    return findings


async def synthesize_audit_findings(
    *,
    audit_id: str,
    task_id: str,
    organization_id: str,
    inventory: InventoryBuildOutput,
    baseline_testing: TestingResult,
    static_findings: List[AuditFindingItem],
    security_result: Optional[SecurityResult] = None,
    gateway: Optional[ModelGateway] = None,
    cancel_check=None,
) -> AuditSynthesisOutput:
    """Correlate deterministic findings, security hits, and bounded LLM analysis into grouped RootCauses."""
    all_findings: List[AuditFinding] = []
    for item in static_findings:
        all_findings.append(
            AuditFinding(
                organization_id=organization_id,
                audit_id=audit_id,
                task_id=task_id,
                finding_id=item.finding_id,
                root_cause_id=item.root_cause_id,
                severity=item.severity,
                nature=item.nature,
                category=item.category,
                title=item.title,
                affected_file=item.affected_file,
                line_or_symbol=item.line_or_symbol,
                observed_behavior=item.observed_behavior,
                expected_behavior=item.expected_behavior,
                reproduction_evidence=redact_secrets(item.reproduction_evidence),
                root_cause=item.root_cause,
                related_dependencies_or_call_sites=item.related_dependencies_or_call_sites,
                user_impact=item.user_impact,
                confidence_level=item.confidence_level,
                recommended_fix=item.recommended_fix,
                tests_needed=item.tests_needed,
                status=item.status,
                source=item.source,
            )
        )

    det_test_findings = _extract_deterministic_test_findings(
        audit_id=audit_id,
        task_id=task_id,
        organization_id=organization_id,
        baseline_testing=baseline_testing,
        inventory=inventory,
        starting_seq=len(all_findings) + 1,
    )
    all_findings.extend(det_test_findings)

    # Bounded LLM cross-module root-cause synthesis when real credentials are available
    usage = LLMUsage()
    llm_root_causes: List[_LLMRootCauseItem] = []
    notes = ""
    known_files = {f.file_path for f in inventory.files}

    if gateway and gateway.has_real_credentials and inventory.inspected_contents:
        # Select most relevant files: files implicated in findings + high priority code files
        implicated = [f.affected_file for f in all_findings if f.affected_file in inventory.inspected_contents]
        ordered_files: List[str] = []
        for fp in implicated:
            if fp not in ordered_files:
                ordered_files.append(fp)
            for dep in inventory.import_graph.get(fp, []) + inventory.reverse_import_graph.get(fp, []):
                if dep in inventory.inspected_contents and dep not in ordered_files:
                    ordered_files.append(dep)
        for fp in inventory.inspected_contents:
            if fp not in ordered_files:
                ordered_files.append(fp)

        code_blocks: List[str] = []
        total_chars = 0
        for fp in ordered_files[:20]:
            snippet = inventory.inspected_contents[fp][:3200]
            if total_chars + len(snippet) > 22000 and code_blocks:
                break
            code_blocks.append(frame_untrusted_context(fp, snippet))
            total_chars += len(snippet)

        checks_summary = "\n".join(
            f"- {c.check_id} ({c.ecosystem}): {c.status} | {c.summary}"
            for c in baseline_testing.checks
        )
        findings_summary = "\n".join(
            f"- {f.finding_id} [{f.severity}/{f.nature}] {f.affected_file}: {f.title} | {f.reproduction_evidence[:250]}"
            for f in all_findings
        ) or "(None)"

        prompt = (
            f"Repository Inventory: {inventory.summary.total_tracked_files} tracked, "
            f"{inventory.summary.files_actually_inspected}/{inventory.summary.inspectable_files_count} inspected "
            f"({inventory.summary.content_analysis_coverage_pct}%), Languages={inventory.summary.languages}\n\n"
            f"Executed Technical Checks:\n{checks_summary}\n\n"
            f"Deterministic Findings:\n{findings_summary}\n\n"
            f"Test Output Excerpt:\n{redact_secrets(baseline_testing.raw_output[-4000:])}\n\n"
            f"Inspected Source Context:\n" + "\n\n".join(code_blocks) + "\n\n"
            "Synthesize root causes (grouping related symptoms/test failures into single root_causes) and report any concrete confirmed defects."
        )
        try:
            llm_res, usage = await gateway.generate_structured_with_usage(
                prompt=prompt,
                system_prompt=_ANALYZER_SYSTEM_PROMPT,
                response_schema=_LLMAuditAnalysis,
                cancel_check=cancel_check,
            )
            llm_root_causes = [
                rc for rc in llm_res.root_causes
                if rc.affected_file in known_files or rc.affected_file in ("repository", "package.json", "pyproject.toml")
            ]
            notes = llm_res.notes
        except Exception as exc:
            logger.warning(f"LLM root-cause synthesis skipped/fallback ({exc}); using deterministic grouping.")

    # Merge LLM root causes with deterministic findings cleanly
    seq = len(all_findings) + 1
    for rc_item in llm_root_causes:
        # Match existing deterministic findings by affected file or linked test name
        matched_existing = [
            f for f in all_findings
            if f.affected_file == rc_item.affected_file
            or any(t in f.title or t in (f.tests_needed or []) for t in rc_item.linked_test_names)
        ]
        if matched_existing:
            # Enrich existing findings with deeper LLM root-cause explanation & call sites
            for ef in matched_existing:
                if rc_item.root_cause_explanation:
                    ef.root_cause = rc_item.root_cause_explanation
                if rc_item.recommended_fix:
                    ef.recommended_fix = rc_item.recommended_fix
                if rc_item.user_impact:
                    ef.user_impact = rc_item.user_impact
                for cs in rc_item.related_call_sites:
                    if cs in known_files and cs not in ef.related_dependencies_or_call_sites:
                        ef.related_dependencies_or_call_sites.append(cs)
                for tn in rc_item.regression_tests_needed:
                    if tn not in ef.tests_needed:
                        ef.tests_needed.append(tn)
                if rc_item.line_or_symbol and not ef.line_or_symbol:
                    ef.line_or_symbol = rc_item.line_or_symbol
        else:
            # Only add new LLM-discovered finding if it is genuinely grounded (confirmed_defect/potential_risk)
            # AND if tests already ran & passed on this file with no errors, treat LLM speculation conservatively unless code defect is explicit
            if rc_item.nature == "code_quality_recommendation":
                continue
            all_findings.append(
                AuditFinding(
                    organization_id=organization_id,
                    audit_id=audit_id,
                    task_id=task_id,
                    finding_id=f"FIND-{seq:03d}",
                    severity=rc_item.severity,
                    nature=rc_item.nature,
                    category=rc_item.category,
                    title=rc_item.title,
                    affected_file=rc_item.affected_file,
                    line_or_symbol=rc_item.line_or_symbol,
                    observed_behavior=rc_item.observed_behavior,
                    expected_behavior=rc_item.expected_behavior,
                    reproduction_evidence=redact_secrets(rc_item.reproduction_evidence or "Identified via static + source code inspection."),
                    root_cause=rc_item.root_cause_explanation,
                    related_dependencies_or_call_sites=[c for c in rc_item.related_call_sites if c in known_files],
                    user_impact=rc_item.user_impact or "Potential functional or reliability failure.",
                    confidence_level=rc_item.confidence_level,
                    recommended_fix=rc_item.recommended_fix,
                    tests_needed=rc_item.regression_tests_needed,
                    source="llm_analysis",
                )
            )
            seq += 1

    # Group findings into deduplicated RootCauses by (primary_file, category/root_cause cluster)
    grouped: Dict[Tuple[str, str], List[AuditFinding]] = {}
    for f in all_findings:
        # Group multiple test failures pointing to the same primary source file into ONE RootCause!
        group_key_cat = "logic_or_runtime" if f.category in ("test_failure", "bug", "typecheck") else f.category
        key = (f.affected_file, group_key_cat)
        grouped.setdefault(key, []).append(f)

    root_causes: List[RootCause] = []
    sorted_groups = sorted(
        grouped.items(),
        key=lambda kv: (
            min(_SEVERITY_ORDER.get(f.severity, 3) for f in kv[1]),
            -len(kv[1]),
            kv[0][0],
        ),
    )

    for rank, ((primary_file, _cat), items) in enumerate(sorted_groups, 1):
        rc_id = f"RC-{rank:03d}"
        top_sev = min(items, key=lambda f: _SEVERITY_ORDER.get(f.severity, 3)).severity
        affected_files: List[str] = []
        call_sites: List[str] = []
        reg_tests: List[str] = []
        for it in items:
            it.root_cause_id = rc_id
            if it.affected_file and it.affected_file not in affected_files:
                affected_files.append(it.affected_file)
            for cs in it.related_dependencies_or_call_sites:
                if cs not in call_sites:
                    call_sites.append(cs)
                if cs in known_files and cs not in affected_files and not _is_test_file_name(cs):
                    pass
            for tn in it.tests_needed:
                if tn not in reg_tests:
                    reg_tests.append(tn)

        # Pick strongest root cause explanation (prefer LLM-enriched or specific non-generic)
        best_item = max(items, key=lambda f: (len(f.root_cause or ""), -_SEVERITY_ORDER.get(f.severity, 3)))
        has_confirmed = any(it.nature == "confirmed_defect" for it in items)
        requires_approval = (
            top_sev in ("Critical", "High")
            or bool(detect_sensitive_paths(affected_files))
        )
        rc_title = (
            best_item.title
            if len(items) == 1
            else f"Shared root cause in {primary_file} ({len(items)} related findings)"
        )
        root_causes.append(
            RootCause(
                organization_id=organization_id,
                audit_id=audit_id,
                task_id=task_id,
                root_cause_id=rc_id,
                title=rc_title,
                severity=top_sev,
                root_cause_explanation=best_item.root_cause or best_item.observed_behavior,
                primary_file=primary_file,
                primary_symbol_or_line=best_item.line_or_symbol,
                affected_files=affected_files,
                call_sites=call_sites,
                finding_ids=[it.finding_id for it in items],
                symptom_count=len(items),
                recommended_fix=best_item.recommended_fix,
                regression_tests_needed=reg_tests,
                requires_human_approval=requires_approval if has_confirmed else False,
                priority_rank=rank,
                status="identified",
            )
        )

    return AuditSynthesisOutput(
        findings=all_findings,
        root_causes=root_causes,
        usage=usage,
        notes=notes,
    )


def _is_test_file_name(path: str) -> bool:
    low = path.lower()
    base = low.rsplit("/", 1)[-1]
    return base.startswith("test_") or base.endswith(("_test.py", ".test.js", ".test.ts", ".spec.js", ".spec.ts"))


def build_repair_plan_from_audit(
    *,
    audit: RepositoryAudit,
    findings: List[AuditFinding],
    root_causes: List[RootCause],
    execution_policy: str,
    workspace_policy: Optional[WorkspacePolicy],
) -> RepairPlan:
    """Build a prioritized RepairPlan grouped by RootCause and honoring workspace approval policies."""
    confirmed_finding_ids = {f.finding_id for f in findings if f.nature == "confirmed_defect"}
    actionable_rcs = [
        rc for rc in root_causes
        if any(fid in confirmed_finding_ids for fid in rc.finding_ids)
    ]

    if not actionable_rcs:
        return RepairPlan(
            organization_id=audit.organization_id,
            audit_id=audit.id,
            task_id=audit.task_id,
            goal=f"Verify repository health for {audit.repository_full_name}@{audit.branch}",
            summary="NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE.",
            prioritized_root_cause_ids=[],
            steps=[
                PlanStep(
                    step_number=1,
                    title="Verify audit evidence and sign off clean scope",
                    description="No confirmed defects detected; confirm check coverage, limitations, and skip code edits.",
                    assigned_agent=AgentRole.REVIEWER,
                    target_files=[],
                )
            ],
            impacted_files=[],
            regression_tests=[],
            requires_human_approval=False,
            approval_reasons=[],
            requires_code_changes=False,
            no_change_reason="NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE.",
            status="not_applicable",
        )

    steps: List[PlanStep] = []
    impacted_files: List[str] = []
    regression_tests: List[str] = []
    approval_reasons: List[str] = []

    for idx, rc in enumerate(actionable_rcs, 1):
        for fp in rc.affected_files:
            if fp != "repository" and fp not in impacted_files:
                impacted_files.append(fp)
        for rt in rc.regression_tests_needed:
            if rt not in regression_tests:
                regression_tests.append(rt)
        if rc.severity in ("Critical", "High"):
            approval_reasons.append(f"{rc.root_cause_id} ({rc.severity}): {rc.title}")

        steps.append(
            PlanStep(
                step_number=idx,
                title=f"[{rc.severity}] Fix {rc.root_cause_id}: {rc.title[:70]}",
                description=(
                    f"Root cause: {rc.root_cause_explanation}\n"
                    f"Fix: {rc.recommended_fix}\n"
                    f"Symptoms covered: {', '.join(rc.finding_ids)}"
                ),
                assigned_agent=AgentRole.CODER,
                target_files=[fp for fp in rc.affected_files if fp != "repository"],
            )
        )

    steps.append(
        PlanStep(
            step_number=len(steps) + 1,
            title="Run targeted & full regression test suite",
            description="Re-execute baseline failing tests and full applicable project test/lint/typecheck suite.",
            assigned_agent=AgentRole.TESTER,
            target_files=impacted_files,
        )
    )
    steps.append(
        PlanStep(
            step_number=len(steps) + 2,
            title="Security & peer code review of final diff",
            description="Ensure no security gate was weakened and diff matches root-cause repair plan.",
            assigned_agent=AgentRole.REVIEWER,
            target_files=impacted_files,
        )
    )

    sensitive_hits = detect_sensitive_paths(impacted_files)
    if sensitive_hits:
        approval_reasons.append(f"Touches sensitive paths: {', '.join(sensitive_hits[:3])}")

    is_audit_and_fix = audit.audit_mode == "audit_and_fix"
    high_or_crit = any(rc.severity in ("Critical", "High") for rc in actionable_rcs)
    needs_approval = False
    if is_audit_and_fix:
        if execution_policy == "strict":
            needs_approval = True
            approval_reasons.append("Strict execution policy requires human approval of the repair plan.")
        elif high_or_crit and (not workspace_policy or workspace_policy.require_plan_approval_for_high_risk):
            needs_approval = True
        elif sensitive_hits and (
            not workspace_policy
            or workspace_policy.require_approval_for_auth_or_security
            or workspace_policy.require_approval_for_schema_or_infra
        ):
            needs_approval = True

    return RepairPlan(
        organization_id=audit.organization_id,
        audit_id=audit.id,
        task_id=audit.task_id,
        goal=f"Resolve {len(actionable_rcs)} prioritized root cause(s) in {audit.repository_full_name}",
        summary=(
            f"Prioritized {len(actionable_rcs)} root cause(s) covering {sum(rc.symptom_count for rc in actionable_rcs)} "
            f"finding(s) across {len(impacted_files)} file(s)."
        ),
        prioritized_root_cause_ids=[rc.root_cause_id for rc in actionable_rcs],
        steps=steps,
        impacted_files=impacted_files,
        regression_tests=regression_tests,
        requires_human_approval=needs_approval,
        approval_reasons=list(dict.fromkeys(approval_reasons)),
        requires_code_changes=is_audit_and_fix,
        no_change_reason=(
            "Audit-only mode requested; repair plan is advisory only and repository files were not modified."
            if not is_audit_and_fix
            else None
        ),
        status="pending_approval" if needs_approval else ("draft" if is_audit_and_fix else "not_applicable"),
    )


def build_audit_summary(
    *,
    audit: RepositoryAudit,
    findings: List[AuditFinding],
    root_causes: List[RootCause],
    repair_plan: Optional[RepairPlan],
    repair_executions: List[RepairExecution],
    verifications: List[VerificationResult],
    final_diff: Optional[DiffSummary],
    pull_request_url: Optional[str] = None,
    commit_sha: Optional[str] = None,
) -> AuditSummary:
    """Construct final truthful AuditSummary and Markdown report."""
    inv = audit.inventory
    latest_verif = verifications[-1] if verifications else None
    checks: List[AuditCheckRecord] = latest_verif.checks if latest_verif else list(audit.checks or [])

    confirmed = [f for f in findings if f.nature == "confirmed_defect"]
    # In audit_and_fix, check remaining unfixed confirmed defects
    unfixed_confirmed = [f for f in confirmed if f.status != "fixed"]
    is_clean = len(confirmed) == 0

    sev_counts = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0, "Informational": 0}
    for f in findings:
        sev_counts[f.severity] = sev_counts.get(f.severity, 0) + 1

    passed_c = sum(1 for c in checks if c.status == "PASSED")
    failed_c = sum(1 for c in checks if c.status == "FAILED")
    blocked_c = sum(1 for c in checks if c.status == "BLOCKED")
    not_tested_c = sum(1 for c in checks if c.status == "NOT_TESTED")

    sec_cnt = sum(1 for f in findings if f.category == "security")
    dep_cnt = sum(1 for f in findings if f.category == "dependency")
    cfg_cnt = sum(1 for f in findings if f.category in ("configuration", "api_contract", "migrations"))

    repairs_attempted = len(repair_executions)
    repairs_succeeded = sum(1 for r in repair_executions if r.status == "succeeded")
    remaining_failures = len(latest_verif.remaining_failures) if latest_verif else (len(unfixed_confirmed) if audit.audit_mode == "audit_and_fix" else len(confirmed))

    if is_clean:
        headline = "NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE."
    elif audit.audit_mode == "audit_only":
        headline = f"Detected {len(confirmed)} confirmed defect(s) across {len(root_causes)} root cause(s) (Audit-Only mode: zero changes made)."
    elif remaining_failures == 0 and repairs_succeeded > 0:
        headline = f"Identified and repaired {len(confirmed)} confirmed defect(s) across {len(root_causes)} root cause(s); post-fix verification passed."
    else:
        headline = f"Detected {len(confirmed)} confirmed defect(s); {repairs_succeeded} repair pass(es) applied, {remaining_failures} failure(s) remaining."

    limitations: List[str] = []
    if inv:
        limitations.append(
            f"Inspected {inv.files_actually_inspected} of {inv.inspectable_files_count} inspectable tracked files "
            f"({inv.content_analysis_coverage_pct}% content coverage; {inv.total_tracked_files} total tracked, {inv.files_excluded} excluded, {inv.files_unreadable} unreadable)."
        )
        if inv.bounded_context_truncated:
            limitations.append(
                "Large repository: semantic deep inspection covered highest-priority files within bounded context limits."
            )
    for c in checks:
        if c.status in ("BLOCKED", "NOT_TESTED"):
            limitations.append(f"Check '{c.check_id}' [{c.status}]: {c.reason or c.summary}")
    limitations.append(
        "Audit conclusions apply strictly to the inspected files and executed checks at the recorded commit SHA; "
        "untested paths or blocked external integrations remain outside verified coverage."
    )

    # Render clean Markdown Report
    md_lines = [
        "# AegisCode Repository Health Audit Report",
        "",
        f"- **Repository:** `{audit.repository_full_name}`",
        f"- **Branch:** `{audit.branch}`",
        f"- **Base Commit SHA:** `{audit.base_commit or 'unknown'}`",
        f"- **Mode:** `{audit.audit_mode.upper()}`",
        f"- **Scope:** `{audit.scope}`",
        f"- **Verdict:** **{headline}**",
        "",
    ]
    if inv:
        md_lines.extend([
            "## 1. Repository Inventory & Coverage",
            f"- Total Tracked Files: **{inv.total_tracked_files}**",
            f"- Source Files: **{inv.source_files_discovered}** | Config Files: **{inv.config_files_discovered}** | Test Files: **{inv.test_files_discovered}**",
            f"- Files Actually Inspected: **{inv.files_actually_inspected}** / {inv.inspectable_files_count} inspectable (**{inv.content_analysis_coverage_pct}%**)",
            f"- Files Excluded: **{inv.files_excluded}** | Unreadable: **{inv.files_unreadable}**",
            f"- Languages: {', '.join(inv.languages) or 'None detected'}",
            f"- Frameworks: {', '.join(inv.frameworks) or 'None detected'}",
            f"- Test Frameworks: {', '.join(inv.test_frameworks) or 'None detected'}",
            "",
        ])

    md_lines.extend([
        "## 2. Checks Executed & Status",
        f"- Passed: **{passed_c}** | Failed: **{failed_c}** | Blocked: **{blocked_c}** | Not Tested: **{not_tested_c}**",
        "",
    ])
    for c in checks:
        md_lines.append(f"- `{c.check_id}` ({c.ecosystem}) — **{c.status}**: {c.summary}" + (f" ({c.reason})" if c.reason else ""))

    md_lines.extend(["", "## 3. Root Causes & Findings"])
    if not findings:
        md_lines.append("NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE.")
    else:
        for rc in root_causes:
            md_lines.append(
                f"### {rc.root_cause_id} [{rc.severity}] {rc.title} ({rc.symptom_count} finding(s))"
            )
            md_lines.append(f"- **Primary File:** `{rc.primary_file}` {rc.primary_symbol_or_line or ''}")
            md_lines.append(f"- **Root Cause:** {rc.root_cause_explanation}")
            md_lines.append(f"- **Recommended Fix:** {rc.recommended_fix}")
            if rc.call_sites:
                md_lines.append(f"- **Related Call Sites:** {', '.join(f'`{c}`' for c in rc.call_sites)}")
        md_lines.append("")
        for f in findings:
            md_lines.append(
                f"- **{f.finding_id}** [`{f.severity}` / `{f.nature}` / `{f.status}`] `{f.affected_file}` ({f.line_or_symbol or '-'}): {f.title} — {f.observed_behavior}"
            )

    if repair_plan:
        md_lines.extend([
            "",
            "## 4. Proposed Repair Plan",
            f"- **Requires Code Changes:** {repair_plan.requires_code_changes}",
            f"- **Summary:** {repair_plan.summary}",
        ])
        for st in repair_plan.steps:
            md_lines.append(f"- Step {st.step_number} [{st.assigned_agent.value}]: {st.title}")

    if final_diff and final_diff.files_changed > 0:
        md_lines.extend([
            "",
            "## 5. Applied Code Changes & Pull Request",
            f"- Files Changed: **{final_diff.files_changed}** (+{final_diff.total_additions} / -{final_diff.total_deletions})",
            f"- Commit SHA: `{commit_sha or 'N/A'}`",
            f"- Pull Request: {pull_request_url or 'Not created'}",
        ])

    md_lines.extend(["", "## 6. Scope & Limitations"])
    for lim in limitations:
        md_lines.append(f"- {lim}")

    return AuditSummary(
        organization_id=audit.organization_id,
        audit_id=audit.id,
        task_id=audit.task_id,
        repository_id=audit.repository_id,
        repository_full_name=audit.repository_full_name,
        branch=audit.branch,
        base_commit=audit.base_commit,
        audit_mode=audit.audit_mode,
        scope=audit.scope,
        headline=headline,
        clean_within_scope=is_clean,
        scope_and_limitations=limitations,
        total_findings=len(findings),
        confirmed_defects_count=len(confirmed),
        findings_by_severity=sev_counts,
        root_causes_count=len(root_causes),
        inventory_summary=inv,
        checks_executed_count=len(checks),
        checks_passed_count=passed_c,
        checks_failed_count=failed_c,
        checks_blocked_count=blocked_c,
        checks_not_tested_count=not_tested_c,
        security_findings_count=sec_cnt,
        dependency_findings_count=dep_cnt,
        configuration_findings_count=cfg_cnt,
        repairs_attempted=repairs_attempted,
        repairs_succeeded=repairs_succeeded,
        remaining_failures_count=remaining_failures,
        pull_request_url=pull_request_url,
        commit_sha=commit_sha,
        markdown_report="\n".join(md_lines),
    )
