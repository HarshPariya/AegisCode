"""Testing Agent: Repository-aware sandboxed test, lint, and typecheck execution."""
import json
import re
from typing import List, Optional
from packages.contracts.models import ResearchResult, TestCaseResult, TestingResult
from packages.shared.logging import get_logger
from sandbox.interface.base import SandboxProvider

logger = get_logger("aegiscode.agents.tester")

_MISSING_BIN_MARKERS = (
    "command not found",
    "no such file",
    "cannot find the file",
    "is not recognized",
    "not installed",
)


def _is_missing_tool_output(output: str) -> bool:
    low = (output or "").lower()
    return any(m in low for m in _MISSING_BIN_MARKERS)


def _parse_pytest_output(output: str) -> tuple[int, int, int, int, List[TestCaseResult]]:
    cases: List[TestCaseResult] = []
    for line in output.splitlines():
        m = re.match(r"^([^\s]+::[^\s]+)\s+(PASSED|FAILED|ERROR|SKIPPED)\b", line.strip())
        if m:
            cases.append(TestCaseResult(name=m.group(1), status=m.group(2).lower()))

    passed = 0
    failed = 0
    skipped = 0
    for pattern, target in (
        (r"(\d+)\s+passed", "passed"),
        (r"(\d+)\s+failed", "failed"),
        (r"(\d+)\s+error", "failed"),
        (r"(\d+)\s+skipped", "skipped"),
    ):
        pm = re.search(pattern, output)
        if pm:
            val = int(pm.group(1))
            if target == "passed":
                passed = val
            elif target == "failed":
                failed += val
            elif target == "skipped":
                skipped = val
    total = passed + failed + skipped
    if total == 0 and cases:
        passed = sum(1 for c in cases if c.status == "passed")
        failed = sum(1 for c in cases if c.status in ("failed", "error"))
        skipped = sum(1 for c in cases if c.status == "skipped")
        total = len(cases)
    return total, passed, failed, skipped, cases


def _parse_js_test_output(output: str) -> tuple[int, int, int, int]:
    """Parse Jest, Vitest, and Node built-in `node --test` summary output."""
    passed = failed = skipped = 0
    m_pass = re.search(r"(\d+)\s+pass(?:ed|ing)?|\bpass(?:ed|ing)?\s+(\d+)", output, re.IGNORECASE)
    m_fail = re.search(r"(\d+)\s+fail(?:ed|ing)?|\bfail(?:ed|ing)?\s+(\d+)", output, re.IGNORECASE)
    m_skip = re.search(r"(\d+)\s+skip(?:ped)?|\bskip(?:ped)?\s+(\d+)", output, re.IGNORECASE)
    if m_pass:
        passed = int(m_pass.group(1) or m_pass.group(2))
    if m_fail:
        failed = int(m_fail.group(1) or m_fail.group(2))
    if m_skip:
        skipped = int(m_skip.group(1) or m_skip.group(2))
    return passed + failed + skipped, passed, failed, skipped


class TestingAgent:
    """Executes repository-aware test suites, linters, and typecheckers inside an isolated sandbox."""

    async def run_tests(
        self,
        sandbox: SandboxProvider,
        workspace_id: str,
        research: Optional[ResearchResult] = None,
    ) -> TestingResult:
        logger.info(f"TestingAgent: inspecting manifests and running verification commands in {workspace_id}")
        files = await sandbox.list_files(workspace_id)
        file_set = set(files)

        has_pkg_json = "package.json" in file_set
        has_python = any(f.endswith(".py") for f in files) or "pyproject.toml" in file_set or "requirements.txt" in file_set
        has_tsconfig = "tsconfig.json" in file_set or any(f.endswith("/tsconfig.json") for f in files)

        py_test_files = sorted([
            f for f in files
            if f.endswith(".py")
            and (
                f.split("/")[-1].startswith("test_")
                or f.endswith("_test.py")
                or f.startswith("tests/")
                or "/tests/" in f
            )
            and f.split("/")[-1] != "__init__.py"
        ])
        js_test_files = sorted([
            f for f in files
            if f.endswith((".test.js", ".spec.js", ".test.mjs", ".spec.mjs", ".test.cjs", ".spec.cjs", ".test.ts", ".spec.ts"))
            and "node_modules/" not in f
            and not f.startswith("node_modules")
        ])
        discovered_test_files = py_test_files + js_test_files

        commands_run: List[str] = []
        outputs: List[str] = []
        total_tests = passed_tests = failed_tests = skipped_tests = 0
        test_cases: List[TestCaseResult] = []
        tests_passed = True
        lint_passed: Optional[bool] = None
        typecheck_passed: Optional[bool] = None

        # 1. Python tests, lint & typecheck
        if has_python:
            if py_test_files:
                cmd = "python -m pytest -v --tb=short"
                res = await sandbox.execute_command(workspace_id, cmd, timeout=180)
                combined = (res.stdout + "\n" + res.stderr).strip()
                pytest_missing_fallback = False
                if res.exit_code != 0 and "no module named pytest" in combined.lower():
                    pytest_missing_fallback = True
                    outputs.append("INFO: pytest module unavailable in sandbox; falling back to unittest discover.")
                    cmd = "python -m unittest discover -v"
                    res = await sandbox.execute_command(workspace_id, cmd, timeout=180)
                    combined = (res.stdout + "\n" + res.stderr).strip()

                commands_run.append(cmd)
                outputs.append(f"$ {cmd} (exit={res.exit_code})\n{combined}")

                if "unittest" in cmd:
                    ran_m = re.search(r"Ran\s+(\d+)\s+tests?", combined)
                    ran_cnt = int(ran_m.group(1)) if ran_m else 0
                    fail_m = re.search(r"failures=(\d+)", combined)
                    err_m = re.search(r"errors=(\d+)", combined)
                    skip_m = re.search(r"skipped=(\d+)", combined)
                    u_fail = (int(fail_m.group(1)) if fail_m else 0) + (int(err_m.group(1)) if err_m else 0)
                    u_skip = int(skip_m.group(1)) if skip_m else 0
                    u_pass = max(0, ran_cnt - u_fail - u_skip)
                    total_tests += ran_cnt
                    passed_tests += u_pass
                    failed_tests += u_fail
                    skipped_tests += u_skip
                    if ran_cnt == 0:
                        has_pytest_defs = False
                        for tf in py_test_files[:10]:
                            try:
                                content = await sandbox.read_file(workspace_id, tf)
                                if re.search(r"^\s*(?:async\s+)?def\s+test_", content, re.MULTILINE):
                                    has_pytest_defs = True
                                    break
                            except Exception:
                                pass
                        if pytest_missing_fallback and has_pytest_defs:
                            tests_passed = False
                            failed_tests = max(failed_tests, 1)
                            outputs.append(
                                "ERROR: pytest is unavailable in sandbox and unittest discovered 0 tests for pytest-style test functions."
                            )
                        else:
                            tests_passed = False
                            failed_tests = max(failed_tests, 1)
                            outputs.append(
                                f"ERROR: Test discovery found 0 executed tests despite test file(s): {py_test_files[:5]}."
                            )
                    if res.exit_code != 0:
                        tests_passed = False
                else:
                    t_tot, t_pass, t_fail, t_skip, parsed_cases = _parse_pytest_output(combined)
                    total_tests += t_tot
                    passed_tests += t_pass
                    failed_tests += t_fail
                    skipped_tests += t_skip
                    test_cases.extend(parsed_cases)
                    # Reject zero-test false success when test files exist in repository
                    if res.exit_code == 5 or t_tot == 0:
                        tests_passed = False
                        failed_tests = max(failed_tests, 1)
                        outputs.append(
                            f"ERROR: pytest collected 0 tests (exit={res.exit_code}) despite test file(s): {py_test_files[:5]}."
                        )
                    elif res.exit_code != 0:
                        tests_passed = False
            else:
                cmd = "python -m compileall -q ."
                commands_run.append(cmd)
                res = await sandbox.execute_command(workspace_id, cmd, timeout=90)
                combined = (res.stdout + "\n" + res.stderr).strip()
                outputs.append(f"$ {cmd} (exit={res.exit_code})\n{combined or 'Syntax check passed.'}")
                if res.exit_code != 0:
                    tests_passed = False

            # Run ruff lint check when configured for this repository
            has_ruff_cfg = "ruff.toml" in file_set or ".ruff.toml" in file_set
            has_mypy_cfg = "mypy.ini" in file_set or ".mypy.ini" in file_set
            if "pyproject.toml" in file_set:
                try:
                    pyproj = await sandbox.read_file(workspace_id, "pyproject.toml")
                    if "[tool.ruff]" in pyproj:
                        has_ruff_cfg = True
                    if "[tool.mypy]" in pyproj:
                        has_mypy_cfg = True
                except Exception:
                    pass

            if has_ruff_cfg:
                ruff_res = await sandbox.execute_command(workspace_id, "ruff check .", timeout=60)
                ruff_out = (ruff_res.stdout + "\n" + ruff_res.stderr).strip()
                if _is_missing_tool_output(ruff_out):
                    outputs.append(f"WARNING: ruff configured in repository but unavailable in sandbox: {ruff_out}")
                else:
                    commands_run.append("ruff check .")
                    outputs.append(f"$ ruff check . (exit={ruff_res.exit_code})\n{ruff_out or 'Clean.'}")
                    lint_passed = ruff_res.exit_code == 0
                    if not lint_passed:
                        tests_passed = False

            if has_mypy_cfg:
                mypy_res = await sandbox.execute_command(workspace_id, "mypy .", timeout=90)
                mypy_out = (mypy_res.stdout + "\n" + mypy_res.stderr).strip()
                if _is_missing_tool_output(mypy_out):
                    outputs.append(f"WARNING: mypy configured in repository but unavailable in sandbox: {mypy_out}")
                else:
                    commands_run.append("mypy .")
                    outputs.append(f"$ mypy . (exit={mypy_res.exit_code})\n{mypy_out or 'Clean.'}")
                    typecheck_passed = mypy_res.exit_code == 0
                    if not typecheck_passed:
                        tests_passed = False

        # 2. Node / TypeScript tests, lint & typecheck
        if has_pkg_json or js_test_files:
            pkg_scripts: dict = {}
            if has_pkg_json:
                try:
                    pkg_raw = await sandbox.read_file(workspace_id, "package.json")
                    pkg_scripts = json.loads(pkg_raw).get("scripts", {}) or {}
                except Exception:
                    pkg_scripts = {}

            test_script = str(pkg_scripts.get("test", ""))
            has_real_js_test = bool(test_script) and "no test specified" not in test_script.lower()
            if has_real_js_test:
                cmd = "npm test"
                commands_run.append(cmd)
                res = await sandbox.execute_command(workspace_id, cmd, timeout=180)
                combined = (res.stdout + "\n" + res.stderr).strip()
                outputs.append(f"$ {cmd} (exit={res.exit_code})\n{combined}")
                j_tot, j_pass, j_fail, j_skip = _parse_js_test_output(combined)
                total_tests += j_tot
                passed_tests += j_pass
                failed_tests += j_fail
                skipped_tests += j_skip
                if res.exit_code != 0:
                    tests_passed = False
                elif js_test_files and j_tot == 0:
                    tests_passed = False
                    failed_tests = max(failed_tests, 1)
                    outputs.append(
                        f"ERROR: npm test reported 0 parsed tests despite JS test file(s): {js_test_files[:5]}."
                    )
            elif js_test_files:
                node_test_targets = [f for f in js_test_files if f.endswith((".js", ".mjs", ".cjs"))]
                if node_test_targets:
                    cmd = "node --test " + " ".join(node_test_targets[:20])
                    res = await sandbox.execute_command(workspace_id, cmd, timeout=180)
                    combined = (res.stdout + "\n" + res.stderr).strip()
                    if _is_missing_tool_output(combined):
                        tests_passed = False
                        failed_tests = max(failed_tests, 1)
                        outputs.append(f"ERROR: Node runtime unavailable to execute tests ({combined}).")
                    else:
                        commands_run.append(cmd)
                        outputs.append(f"$ {cmd} (exit={res.exit_code})\n{combined}")
                        j_tot, j_pass, j_fail, j_skip = _parse_js_test_output(combined)
                        total_tests += j_tot
                        passed_tests += j_pass
                        failed_tests += j_fail
                        skipped_tests += j_skip
                        if res.exit_code != 0 or j_tot == 0:
                            tests_passed = False
                            if j_tot == 0:
                                failed_tests = max(failed_tests, 1)
                                outputs.append("ERROR: node --test executed 0 tests.")

            if has_tsconfig:
                cmd = "tsc --noEmit"
                tsc_res = await sandbox.execute_command(workspace_id, cmd, timeout=120)
                tsc_out = (tsc_res.stdout + "\n" + tsc_res.stderr).strip()
                if _is_missing_tool_output(tsc_out):
                    cmd = "npx tsc --noEmit"
                    tsc_res = await sandbox.execute_command(workspace_id, cmd, timeout=120)
                    tsc_out = (tsc_res.stdout + "\n" + tsc_res.stderr).strip()
                if _is_missing_tool_output(tsc_out):
                    outputs.append(f"WARNING: TypeScript compiler unavailable in sandbox: {tsc_out}")
                else:
                    commands_run.append(cmd)
                    outputs.append(f"$ {cmd} (exit={tsc_res.exit_code})\n{tsc_out or 'TypeScript check passed.'}")
                    typecheck_passed = (tsc_res.exit_code == 0)
                    if not typecheck_passed:
                        tests_passed = False

            if "lint" in pkg_scripts:
                cmd = "npm run lint"
                l_res = await sandbox.execute_command(workspace_id, cmd, timeout=120)
                l_out = (l_res.stdout + "\n" + l_res.stderr).strip()
                if _is_missing_tool_output(l_out):
                    outputs.append(f"WARNING: npm run lint tool missing in sandbox: {l_out}")
                else:
                    commands_run.append(cmd)
                    outputs.append(f"$ {cmd} (exit={l_res.exit_code})\n{l_out or 'Lint passed.'}")
                    lint_passed = (l_res.exit_code == 0)
                    if not lint_passed:
                        tests_passed = False

        js_files = [
            f
            for f in files
            if f.endswith((".js", ".mjs", ".cjs"))
            and "node_modules/" not in f
            and not f.startswith("node_modules")
        ]
        if js_files and not has_tsconfig and not (js_test_files and any("node --test" in c for c in commands_run)):
            for js_file in js_files[:25]:
                chk_cmd = f"node --check {js_file}"
                chk_res = await sandbox.execute_command(workspace_id, chk_cmd, timeout=30)
                chk_out = (chk_res.stdout + "\n" + chk_res.stderr).strip()
                if _is_missing_tool_output(chk_out):
                    outputs.append(f"WARNING: node binary unavailable in sandbox for syntax check ({chk_out}).")
                    break
                commands_run.append(chk_cmd)
                outputs.append(f"$ {chk_cmd} (exit={chk_res.exit_code})\n{chk_out or 'Syntax OK.'}")
                if chk_res.exit_code != 0:
                    tests_passed = False
                    failed_tests += 1
                else:
                    passed_tests += 1
                total_tests += 1

        if not commands_run:
            outputs.append("No language-specific test runner detected in workspace.")

        raw_output = "\n\n".join(outputs)[:24000]
        repair_analysis = None if tests_passed else (
            f"Verification failed across commands {commands_run}. "
            f"Failed tests={failed_tests}. Output excerpt:\n{raw_output[-4000:]}"
        )

        return TestingResult(
            passed=tests_passed,
            total_tests=total_tests,
            passed_tests=passed_tests,
            failed_tests=failed_tests,
            skipped_tests=skipped_tests,
            commands_run=commands_run,
            discovered_test_files=discovered_test_files,
            lint_passed=lint_passed,
            typecheck_passed=typecheck_passed,
            test_cases=test_cases,
            raw_output=raw_output,
            repair_needed=not tests_passed,
            repair_analysis=repair_analysis,
        )

    async def run_audit_checks(
        self,
        sandbox: SandboxProvider,
        workspace_id: str,
        *,
        inspected_contents: Optional[dict[str, str]] = None,
        all_tracked_files: Optional[List[str]] = None,
        blocked_sensitive_files: Optional[List[str]] = None,
        pre_redacted_secrets: Optional[List[dict]] = None,
    ):
        """Execute full ecosystem-aware technical audit checks without forcing wrong runners."""
        from orchestration.audit.checks import run_technical_audit

        return await run_technical_audit(
            sandbox,
            workspace_id,
            inspected_contents=inspected_contents,
            all_tracked_files=all_tracked_files,
            blocked_sensitive_files=blocked_sensitive_files,
            pre_redacted_secrets=pre_redacted_secrets,
        )
