"""Deterministic real technical audit checks inside isolated sandboxes."""
from __future__ import annotations

import ast
import json
import re
import time
import tomllib
from typing import Any, Dict, List, Optional, Set, Tuple

from agents.tester.agent import (
    _is_missing_tool_output,
    _parse_js_test_output,
    _parse_pytest_output,
)
from packages.contracts.models import (
    AuditCheckRecord,
    AuditFindingItem,
    TestCaseResult,
    TestingResult,
)
from packages.shared.logging import get_logger, redact_secrets
from sandbox.interface.base import SandboxProvider

logger = get_logger("aegiscode.audit.checks")

_EXTRA_SAST_RULES: List[Tuple[re.Pattern[str], str, str, str, str]] = [
    (
        re.compile(r"\b(ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{12,}\b"),
        "Critical",
        "security",
        "Hardcoded GitHub Credential",
        "Remove hardcoded GitHub token and inject via server-side secret configuration.",
    ),
    (
        re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9_-]{16,}|e2b_[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})\b"),
        "Critical",
        "security",
        "Hardcoded Cloud/API Secret",
        "Move credential out of source control into secret manager / environment variables.",
    ),
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
        "Critical",
        "security",
        "Committed Private Cryptographic Key",
        "Remove private key from source tree and rotate the key immediately.",
    ),
    (
        re.compile(r"\bshell\s*=\s*True\b"),
        "High",
        "security",
        "Subprocess Shell Injection Surface (shell=True)",
        "Use argument arrays with shell=False and explicit input validation.",
    ),
    (
        re.compile(r"\b(os\.system|os\.popen)\s*\("),
        "High",
        "security",
        "Unsafe Shell Execution Primitive",
        "Replace os.system/os.popen with subprocess.run(..., shell=False).",
    ),
    (
        re.compile(r"\b(eval|exec)\s*\("),
        "High",
        "security",
        "Dynamic Code Evaluation (eval/exec)",
        "Replace dynamic code evaluation with safe parsing or explicit dispatch.",
    ),
    (
        re.compile(r"\bpickle\.loads?\s*\("),
        "High",
        "security",
        "Unsafe Pickle Deserialization",
        "Replace pickle with JSON or schema-validated serialization.",
    ),
    (
        re.compile(r"\byaml\.load\s*\((?![^)]*Loader\s*=\s*(?:yaml\.)?SafeLoader)"),
        "High",
        "security",
        "Unsafe YAML Deserialization (yaml.load without SafeLoader)",
        "Use yaml.safe_load() instead of yaml.load().",
    ),
    (
        re.compile(r"\bverify\s*=\s*False\b"),
        "High",
        "security",
        "TLS Certificate Verification Disabled (verify=False)",
        "Enable TLS verification (verify=True) and configure trusted CA bundles.",
    ),
    (
        re.compile(r"""(?:execute|executemany)\(\s*f['"][^'"]*\{"""),
        "High",
        "security",
        "Potential SQL Injection via Formatted Query String",
        "Use parameterized SQL queries/bind parameters instead of f-string interpolation.",
    ),
    (
        re.compile(r"dangerouslySetInnerHTML\b"),
        "Medium",
        "security",
        "React dangerouslySetInnerHTML XSS Surface",
        "Sanitize HTML strictly (e.g., DOMPurify) or render structured JSX.",
    ),
    (
        re.compile(r"169\.254\.169\.254|metadata\.google\.internal"),
        "Critical",
        "security",
        "Cloud Metadata SSRF Endpoint Reference",
        "Block private/link-local/metadata IP ranges in outbound HTTP handlers.",
    ),
]

_PY_STDLIB_COMMON = frozenset({
    "abc", "argparse", "ast", "asyncio", "base64", "collections", "contextlib",
    "copy", "csv", "dataclasses", "datetime", "decimal", "enum", "functools",
    "glob", "hashlib", "hmac", "http", "importlib", "inspect", "io", "ipaddress",
    "itertools", "json", "logging", "math", "os", "pathlib", "pickle", "platform",
    "re", "secrets", "shlex", "shutil", "signal", "socket", "sqlite3", "stat",
    "statistics", "string", "subprocess", "sys", "tempfile", "textwrap", "threading",
    "time", "tomllib", "traceback", "typing", "unittest", "urllib", "uuid",
    "warnings", "weakref", "xml", "zipfile", "zlib",
})


def _extract_missing_python_module(output: str) -> Optional[str]:
    m = re.search(r"ModuleNotFoundError:\s+No module named ['\"]([^'\"]+)['\"]", output)
    if m:
        return m.group(1)
    m2 = re.search(r"No module named ([^\s'\"]+)", output)
    if m2:
        return m2.group(1).strip("'\"")
    return None


def _extract_missing_node_module(output: str) -> Optional[str]:
    m = re.search(r"Cannot find module ['\"]([^'\"]+)['\"]", output)
    if m:
        return m.group(1)
    m2 = re.search(r"ERR_MODULE_NOT_FOUND[^\n]*['\"]([^'\"]+)['\"]", output)
    if m2:
        return m2.group(1)
    return None


def _is_local_module_name(mod_name: str, all_files: Set[str]) -> bool:
    if not mod_name or mod_name.startswith("."):
        return True
    top = mod_name.split(".")[0].split("/")[0]
    for fp in all_files:
        if fp == f"{top}.py" or fp.startswith(f"{top}/") or fp.startswith(f"src/{top}/"):
            return True
    return False


def _declared_node_dependencies(pkg_json_raw: str) -> Set[str]:
    try:
        data = json.loads(pkg_json_raw)
        deps: dict = {}
        deps.update(data.get("dependencies") or {})
        deps.update(data.get("devDependencies") or {})
        return set(deps.keys())
    except Exception:
        return set()


def _parse_requirements_packages(req_text: str) -> Set[str]:
    pkgs: Set[str] = set()
    for line in req_text.splitlines():
        clean = line.split("#", 1)[0].strip()
        if not clean or clean.startswith(("-", "--")):
            continue
        name = re.split(r"[=<>!~\[\];\s]", clean, maxsplit=1)[0].strip().lower()
        if name:
            pkgs.add(name.replace("-", "_"))
    return pkgs


def _is_test_or_fixture_path(fpath: str) -> bool:
    low = fpath.lower()
    base = low.rsplit("/", 1)[-1]
    return (
        base.startswith("test_")
        or base.endswith(("_test.py", ".test.js", ".test.ts", ".spec.js", ".spec.ts"))
        or "/tests/" in low
        or low.startswith("tests/")
        or "/fixtures/" in low
    )


def _scan_static_security_and_configs(
    *,
    inspected_contents: Dict[str, str],
    blocked_sensitive_files: List[str],
    all_files: Set[str],
    allow_test_fixtures: bool = True,
    pre_redacted_secrets: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[AuditCheckRecord], List[AuditFindingItem]]:
    """Run deterministic security SAST, secret redaction, config, AST, API & migration checks."""
    checks: List[AuditCheckRecord] = []
    findings: List[AuditFindingItem] = []
    seq = 1

    def _next_id() -> str:
        nonlocal seq
        fid = f"FIND-{seq:03d}"
        seq += 1
        return fid

    # 1. Tracked secret env files check
    if blocked_sensitive_files:
        for bpath in blocked_sensitive_files:
            findings.append(
                AuditFindingItem(
                    finding_id=_next_id(),
                    severity="Critical",
                    nature="confirmed_defect",
                    category="security",
                    title=f"Tracked secret environment file committed: {bpath}",
                    affected_file=bpath,
                    observed_behavior=f"Sensitive environment file '{bpath}' is tracked in Git (content redacted and excluded from sandbox).",
                    expected_behavior="Environment files containing secrets must be gitignored and excluded from source control.",
                    reproduction_evidence=f"Git archive contains tracked path '{bpath}'.",
                    root_cause=f"Secret file '{bpath}' was committed to repository history.",
                    user_impact="Credentials or private environment variables may be exposed to any repository reader.",
                    confidence_level=0.99,
                    recommended_fix=f"Remove '{bpath}' from Git tracking, add it to .gitignore, and rotate any exposed credentials.",
                    tests_needed=["Verify .gitignore ignores .env* files and tracked files contain no .env secrets."],
                    source="sast",
                )
            )

    # 2. Deterministic SAST + Secret Scan (NEVER leaks matched secret value)
    sast_hits = 0
    matched_locs: Set[Tuple[str, str]] = set()
    for fpath, content in inspected_contents.items():
        if fpath.endswith((".md", ".txt", ".rst")):
            continue
        is_test_file = _is_test_or_fixture_path(fpath)
        # Skip test files ONLY for synthetic secret strings when not explicitly testing fixtures?
        # Wait: scan all non-doc files, EXCEPT suppress noise in obvious security test suites that assert blocks,
        # while catching intentional security defects in app code or security fixtures!
        lines = content.splitlines()
        for ln_no, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith(("#", "//", "/*", "*")):
                continue
            for pat, sev, cat, title, rem in _EXTRA_SAST_RULES:
                if pat.search(line):
                    # Avoid flagging self-referential regex definitions in SAST rule files
                    if "re.compile(" in line or "_STATIC_RULES" in content[:500] and is_test_file:
                        continue
                    if is_test_file and ("test_security" in fpath.lower() or "SecurityBlockError" in content):
                        continue
                    sast_hits += 1
                    loc_key = f"line {ln_no}"
                    matched_locs.add((fpath, loc_key))
                    redacted_line = redact_secrets(stripped)
                    for rpat, *_ in _EXTRA_SAST_RULES[:3]:
                        redacted_line = rpat.sub("[REDACTED_SECRET]", redacted_line)
                    findings.append(
                        AuditFindingItem(
                            finding_id=_next_id(),
                            severity=sev,  # type: ignore[arg-type]
                            nature="confirmed_defect" if sev in ("Critical", "High") else "potential_risk",
                            category=cat,
                            title=title,
                            affected_file=fpath,
                            line_or_symbol=loc_key,
                            observed_behavior=f"Detected {title} at {fpath}:{ln_no} (`{redacted_line[:120]}`).",
                            expected_behavior="Source files must not contain hardcoded secrets or unsafe execution/deserialization primitives.",
                            reproduction_evidence=f"Static SAST rule matched at {fpath}:{ln_no} (secret values redacted).",
                            root_cause=f"Unsafe code/secret pattern in {fpath} at line {ln_no}.",
                            user_impact="Security vulnerability or credential exposure if shipped or exploited.",
                            confidence_level=0.92,
                            recommended_fix=rem,
                            tests_needed=[f"Add security regression check verifying {fpath} avoids {title}."],
                            source="sast",
                        )
                    )
                    break

    for sec_item in pre_redacted_secrets or []:
        fp = str(sec_item.get("file_path") or "")
        ln_no = sec_item.get("line_no") or 0
        loc_key = f"line {ln_no}"
        if not fp or (fp, loc_key) in matched_locs:
            continue
        matched_locs.add((fp, loc_key))
        sast_hits += 1
        title = str(sec_item.get("title") or "Hardcoded Cloud/API Secret")
        excerpt = str(sec_item.get("redacted_excerpt") or "[REDACTED]")
        findings.append(
            AuditFindingItem(
                finding_id=_next_id(),
                severity="Critical",
                nature="confirmed_defect",
                category="security",
                title=title,
                affected_file=fp,
                line_or_symbol=loc_key,
                observed_behavior=f"Detected {title} at {fp}:{ln_no} (`{excerpt}`).",
                expected_behavior="Source files must not contain hardcoded secrets or private keys.",
                reproduction_evidence=f"Static secret scanner matched pattern at {fp}:{ln_no} (secret value redacted).",
                root_cause=f"Committed credential/secret literal in {fp} at line {ln_no}.",
                user_impact="Credential exposure if source code is read or distributed.",
                confidence_level=0.97,
                recommended_fix="Remove credential from source control and load it from secret manager or environment variables.",
                tests_needed=[f"Verify {fp} loads credentials from environment/secrets without hardcoded tokens."],
                source="sast",
            )
        )

    sec_failed = any(f.severity in ("Critical", "High") and f.nature == "confirmed_defect" for f in findings)
    checks.append(
        AuditCheckRecord(
            check_id="security_sast_and_secrets",
            category="security",
            ecosystem="general",
            status="FAILED" if sec_failed else "PASSED",
            passed_count=0 if sec_failed else 1,
            failed_count=sast_hits + len(blocked_sensitive_files),
            summary=(
                f"Detected {sast_hits + len(blocked_sensitive_files)} deterministic security/secret issue(s)."
                if (sast_hits or blocked_sensitive_files)
                else "Static SAST and secret scan passed with 0 findings across inspected files."
            ),
        )
    )

    # 3. Config & Manifest validation (.json, .toml, .yaml/.yml)
    cfg_checked = 0
    cfg_failed = 0
    for fpath, content in inspected_contents.items():
        low = fpath.lower()
        if low.endswith(".json"):
            cfg_checked += 1
            try:
                json.loads(content)
            except json.JSONDecodeError as exc:
                cfg_failed += 1
                findings.append(
                    AuditFindingItem(
                        finding_id=_next_id(),
                        severity="High",
                        nature="confirmed_defect",
                        category="configuration",
                        title=f"Invalid JSON syntax in {fpath}",
                        affected_file=fpath,
                        line_or_symbol=f"line {exc.lineno}",
                        observed_behavior=f"JSON parser failed: {exc.msg} (line {exc.lineno}, col {exc.colno}).",
                        expected_behavior=f"{fpath} must be valid JSON.",
                        reproduction_evidence=f"json.loads({fpath}) raised JSONDecodeError: {exc}",
                        root_cause=f"Malformed JSON in {fpath} at line {exc.lineno}.",
                        user_impact="Configuration/manifest loading will fail at build or runtime.",
                        confidence_level=0.99,
                        recommended_fix=f"Fix JSON syntax error in {fpath} around line {exc.lineno}.",
                        tests_needed=[f"Validate {fpath} parses cleanly with json.loads()."],
                        source="config_scan",
                    )
                )
        elif low.endswith(".toml"):
            cfg_checked += 1
            try:
                tomllib.loads(content)
            except tomllib.TOMLDecodeError as exc:
                cfg_failed += 1
                findings.append(
                    AuditFindingItem(
                        finding_id=_next_id(),
                        severity="High",
                        nature="confirmed_defect",
                        category="configuration",
                        title=f"Invalid TOML syntax in {fpath}",
                        affected_file=fpath,
                        observed_behavior=f"TOML parser failed: {exc}",
                        expected_behavior=f"{fpath} must be valid TOML.",
                        reproduction_evidence=f"tomllib.loads({fpath}) raised TOMLDecodeError: {exc}",
                        root_cause=f"Malformed TOML in {fpath}.",
                        user_impact="Python tooling or configuration loading fails.",
                        confidence_level=0.99,
                        recommended_fix=f"Repair TOML syntax in {fpath}.",
                        source="config_scan",
                    )
                )
        elif low.endswith((".yml", ".yaml")):
            try:
                import yaml  # type: ignore

                cfg_checked += 1
                yaml.safe_load(content)
            except ImportError:
                pass
            except Exception as exc:
                cfg_failed += 1
                findings.append(
                    AuditFindingItem(
                        finding_id=_next_id(),
                        severity="High",
                        nature="confirmed_defect",
                        category="configuration",
                        title=f"Invalid YAML syntax in {fpath}",
                        affected_file=fpath,
                        observed_behavior=f"YAML parser failed: {exc}",
                        expected_behavior=f"{fpath} must be valid YAML.",
                        reproduction_evidence=f"yaml.safe_load({fpath}) failed: {exc}",
                        root_cause=f"Malformed YAML syntax in {fpath}.",
                        user_impact="CI/CD or service deployment config fails to parse.",
                        confidence_level=0.98,
                        recommended_fix=f"Repair YAML indentation/syntax in {fpath}.",
                        source="config_scan",
                    )
                )

    checks.append(
        AuditCheckRecord(
            check_id="config_validation",
            category="config",
            ecosystem="general",
            status="FAILED" if cfg_failed else ("PASSED" if cfg_checked > 0 else "NOT_TESTED"),
            passed_count=max(0, cfg_checked - cfg_failed),
            failed_count=cfg_failed,
            summary=(
                f"Validated {cfg_checked} configuration/manifest file(s); {cfg_failed} invalid."
                if cfg_checked > 0
                else "No JSON/TOML/YAML configuration files found to validate."
            ),
            reason=None if cfg_checked > 0 else "No structured config files discovered.",
        )
    )

    # 4. Python AST syntax & local import check
    py_files = [f for f in inspected_contents if f.endswith(".py")]
    if py_files:
        ast_errors = 0
        import_errors = 0
        for fp in py_files:
            src = inspected_contents[fp]
            try:
                tree = ast.parse(src, filename=fp)
            except SyntaxError as exc:
                ast_errors += 1
                findings.append(
                    AuditFindingItem(
                        finding_id=_next_id(),
                        severity="Critical",
                        nature="confirmed_defect",
                        category="bug",
                        title=f"Python syntax error in {fp}",
                        affected_file=fp,
                        line_or_symbol=f"line {exc.lineno}",
                        observed_behavior=f"SyntaxError: {exc.msg} at line {exc.lineno}.",
                        expected_behavior=f"{fp} must parse as valid Python syntax.",
                        reproduction_evidence=f"ast.parse({fp}) failed: {exc}",
                        root_cause=f"Syntax error in {fp} at line {exc.lineno}.",
                        user_impact="Module cannot be imported or executed.",
                        confidence_level=1.0,
                        recommended_fix=f"Fix Python syntax error in {fp} at line {exc.lineno}.",
                        tests_needed=[f"python -m compileall -q {fp}"],
                        source="deterministic_check",
                    )
                )
                continue

            # Check local top-level package imports that correspond to existing local package directories
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    mod = node.module
                    parts = mod.split(".")
                    root_pkg = parts[0]
                    if root_pkg in _PY_STDLIB_COMMON:
                        continue
                    has_local_pkg = any(p.startswith(f"{root_pkg}/") for p in all_files)
                    if has_local_pkg:
                        mod_path = "/".join(parts)
                        candidates = (f"{mod_path}.py", f"{mod_path}/__init__.py")
                        if not any(c in all_files for c in candidates):
                            import_errors += 1
                            findings.append(
                                AuditFindingItem(
                                    finding_id=_next_id(),
                                    severity="High",
                                    nature="confirmed_defect",
                                    category="bug",
                                    title=f"Broken local module import '{mod}' in {fp}",
                                    affected_file=fp,
                                    line_or_symbol=f"line {node.lineno}",
                                    observed_behavior=f"Imports '{mod}', which does not exist in local package '{root_pkg}/'.",
                                    expected_behavior="All local module imports must resolve to existing files in the repository.",
                                    reproduction_evidence=f"{fp}:{node.lineno} imports '{mod}' but neither {candidates[0]} nor {candidates[1]} exists.",
                                    root_cause=f"Stale or misspelled local import '{mod}' in {fp}.",
                                    user_impact="Module raises ModuleNotFoundError at runtime or test collection.",
                                    confidence_level=0.95,
                                    recommended_fix=f"Update import '{mod}' in {fp} to the correct module path or restore the missing module.",
                                    tests_needed=[f"Import {fp} and run pytest."],
                                    source="deterministic_check",
                                )
                            )

        checks.append(
            AuditCheckRecord(
                check_id="python_ast_and_local_imports",
                category="imports",
                ecosystem="python",
                status="FAILED" if (ast_errors or import_errors) else "PASSED",
                passed_count=max(0, len(py_files) - ast_errors - import_errors),
                failed_count=ast_errors + import_errors,
                summary=(
                    f"Checked {len(py_files)} Python file(s): {ast_errors} syntax error(s), {import_errors} broken local import(s)."
                ),
            )
        )

    # 5. OpenAPI / API contract check
    api_specs = [
        f for f in inspected_contents
        if f.rsplit("/", 1)[-1].lower().startswith(("openapi", "swagger")) and f.endswith((".json", ".yaml", ".yml"))
    ]
    if api_specs:
        api_bad = 0
        for sp in api_specs:
            try:
                doc = json.loads(inspected_contents[sp]) if sp.endswith(".json") else None
                if doc is None:
                    import yaml  # type: ignore

                    doc = yaml.safe_load(inspected_contents[sp])
                if not isinstance(doc, dict) or not ({"openapi", "swagger"} & set(doc.keys())) or "paths" not in doc:
                    api_bad += 1
                    findings.append(
                        AuditFindingItem(
                            finding_id=_next_id(),
                            severity="Medium",
                            nature="confirmed_defect",
                            category="api_contract",
                            title=f"Incomplete OpenAPI/Swagger schema in {sp}",
                            affected_file=sp,
                            observed_behavior="API spec is missing required 'openapi'/'swagger' version or 'paths' section.",
                            expected_behavior="Valid OpenAPI document defines version, info, and paths.",
                            reproduction_evidence=f"Parsed {sp} top-level keys={list(doc.keys()) if isinstance(doc, dict) else type(doc).__name__}.",
                            root_cause=f"Malformed OpenAPI specification in {sp}.",
                            user_impact="API client generation or contract validation fails.",
                            confidence_level=0.92,
                            recommended_fix=f"Ensure {sp} includes valid openapi/swagger, info, and paths objects.",
                            source="deterministic_check",
                        )
                    )
            except Exception:
                api_bad += 1
        checks.append(
            AuditCheckRecord(
                check_id="api_contract_validation",
                category="api_contract",
                ecosystem="general",
                status="FAILED" if api_bad else "PASSED",
                passed_count=max(0, len(api_specs) - api_bad),
                failed_count=api_bad,
                summary=f"Validated {len(api_specs)} OpenAPI/Swagger spec(s); {api_bad} invalid.",
            )
        )

    # 6. Dependency / lockfile check
    has_pkg = "package.json" in all_files
    has_py_manifest = any(f in all_files for f in ("requirements.txt", "pyproject.toml", "setup.py"))
    if has_pkg or has_py_manifest:
        dep_issues = 0
        dep_notes: List[str] = []
        if has_pkg and not any(lf in all_files for lf in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml")):
            dep_issues += 1
            dep_notes.append("Node package.json present without package-lock.json/yarn.lock/pnpm-lock.yaml.")
            findings.append(
                AuditFindingItem(
                    finding_id=_next_id(),
                    severity="Low",
                    nature="potential_risk",
                    category="dependency",
                    title="Missing Node.js lockfile",
                    affected_file="package.json",
                    observed_behavior="package.json exists without a committed lockfile (package-lock.json, yarn.lock, or pnpm-lock.yaml).",
                    expected_behavior="Committed lockfiles ensure deterministic dependency resolution across CI and production.",
                    reproduction_evidence="Repository inventory found package.json and zero Node lockfiles.",
                    root_cause="Lockfile is excluded or not generated.",
                    user_impact="Builds may resolve drifting transitive dependency versions.",
                    confidence_level=0.95,
                    recommended_fix="Generate and commit package-lock.json (or yarn.lock/pnpm-lock.yaml).",
                    source="dependency_scan",
                )
            )
        if "requirements.txt" in inspected_contents:
            for ln_no, line in enumerate(inspected_contents["requirements.txt"].splitlines(), 1):
                clean = line.split("#", 1)[0].strip()
                if clean and " " in clean and not clean.startswith(("-", "--")):
                    dep_issues += 1
                    findings.append(
                        AuditFindingItem(
                            finding_id=_next_id(),
                            severity="Medium",
                            nature="confirmed_defect",
                            category="dependency",
                            title=f"Malformed requirements.txt entry at line {ln_no}",
                            affected_file="requirements.txt",
                            line_or_symbol=f"line {ln_no}",
                            observed_behavior=f"Unexpected whitespace in requirement spec: '{clean}'.",
                            expected_behavior="Each requirements.txt line must follow PEP 508 format.",
                            reproduction_evidence=f"requirements.txt:{ln_no}: {clean}",
                            root_cause="Invalid syntax in requirements.txt.",
                            user_impact="pip install may fail during environment provisioning.",
                            confidence_level=0.9,
                            recommended_fix=f"Fix requirement syntax on line {ln_no} of requirements.txt.",
                            source="dependency_scan",
                        )
                    )
        checks.append(
            AuditCheckRecord(
                check_id="dependency_and_lockfiles",
                category="dependency",
                ecosystem="mixed" if (has_pkg and has_py_manifest) else ("node" if has_pkg else "python"),
                status="FAILED" if any(f.nature == "confirmed_defect" and f.category == "dependency" for f in findings) else "PASSED",
                passed_count=0 if dep_issues else 1,
                failed_count=sum(1 for f in findings if f.nature == "confirmed_defect" and f.category == "dependency"),
                summary="; ".join(dep_notes) if dep_notes else "Manifest and lockfile integrity checks passed.",
            )
        )

    # 7. Database migration sanity check
    mig_files = [
        f for f in inspected_contents
        if ("migrations/" in f.lower() or "alembic/" in f.lower() or f.lower().endswith(".sql"))
    ]
    if mig_files:
        mig_bad = 0
        seen_revs: Dict[str, str] = {}
        for mf in mig_files:
            txt = inspected_contents[mf]
            if mf.endswith(".py"):
                m_rev = re.search(r"""revision\s*(?::\s*str\s*)?=\s*['"]([^'"]+)['"]""", txt)
                if m_rev:
                    rev = m_rev.group(1)
                    if rev in seen_revs:
                        mig_bad += 1
                        findings.append(
                            AuditFindingItem(
                                finding_id=_next_id(),
                                severity="High",
                                nature="confirmed_defect",
                                category="migration",
                                title=f"Duplicate migration revision ID '{rev}'",
                                affected_file=mf,
                                observed_behavior=f"Revision '{rev}' is declared in both {seen_revs[rev]} and {mf}.",
                                expected_behavior="Every database migration revision identifier must be unique.",
                                reproduction_evidence=f"Duplicate revision = '{rev}' across migration files.",
                                root_cause="Conflicting migration revision identifiers.",
                                user_impact="Database migrations will fail or branch unpredictably.",
                                confidence_level=0.98,
                                recommended_fix=f"Assign a unique revision ID in {mf}.",
                                source="deterministic_check",
                            )
                        )
                    else:
                        seen_revs[rev] = mf
        checks.append(
            AuditCheckRecord(
                check_id="database_migrations",
                category="migrations",
                ecosystem="general",
                status="FAILED" if mig_bad else "PASSED",
                passed_count=max(0, len(mig_files) - mig_bad),
                failed_count=mig_bad,
                summary=f"Checked {len(mig_files)} migration/schema file(s); {mig_bad} issue(s).",
            )
        )

    return checks, findings


async def run_technical_audit(
    sandbox: SandboxProvider,
    workspace_id: str,
    *,
    inspected_contents: Optional[Dict[str, str]] = None,
    all_tracked_files: Optional[List[str]] = None,
    blocked_sensitive_files: Optional[List[str]] = None,
    pre_redacted_secrets: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[TestingResult, List[AuditFindingItem]]:
    """Run real technical checks per ecosystem inside sandbox with honest BLOCKED/NOT_TESTED accounting."""
    files = sorted(set(all_tracked_files or await sandbox.list_files(workspace_id)))
    file_set = set(files)
    contents = dict(inspected_contents or {})
    detected_pre_redacted: List[Dict[str, Any]] = list(pre_redacted_secrets or [])
    allow_net = bool(getattr(sandbox, "allow_internet", False))

    # Load inspectable workspace files if caller did not pass inspected_contents (e.g. post-repair verification)
    if inspected_contents is None:
        from orchestration.audit.inventory import _collect_pre_redacted_secrets, classify_file_path

        loaded_count = 0
        for fp in files:
            if loaded_count >= 60:
                break
            cat, excl = classify_file_path(fp)
            if cat == "excluded" or excl is not None:
                continue
            try:
                raw_txt = await sandbox.read_file(workspace_id, fp)
                detected_pre_redacted.extend(_collect_pre_redacted_secrets(fp, raw_txt))
                contents[fp] = redact_secrets(raw_txt)
                loaded_count += 1
            except Exception:
                pass
    else:
        # Ensure key manifests are loaded if omitted
        for manifest in ("package.json", "pyproject.toml", "requirements.txt", "ruff.toml", ".ruff.toml", "mypy.ini", ".mypy.ini", "tsconfig.json"):
            if manifest in file_set and manifest not in contents:
                try:
                    contents[manifest] = await sandbox.read_file(workspace_id, manifest)
                except Exception:
                    pass

    has_pkg_json = "package.json" in file_set
    has_python = any(f.endswith(".py") for f in files) or "pyproject.toml" in file_set or "requirements.txt" in file_set
    has_tsconfig = "tsconfig.json" in file_set or any(f.endswith("/tsconfig.json") for f in files)
    has_js_or_ts = has_pkg_json or has_tsconfig or any(
        f.endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"))
        for f in files
    )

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
        if f.endswith((".test.js", ".spec.js", ".test.mjs", ".spec.mjs", ".test.cjs", ".spec.cjs", ".test.ts", ".spec.ts", ".test.tsx", ".spec.tsx"))
        and "node_modules/" not in f
        and not f.startswith("node_modules")
    ])
    discovered_test_files = py_test_files + js_test_files

    checks, static_findings = _scan_static_security_and_configs(
        inspected_contents=contents,
        blocked_sensitive_files=list(blocked_sensitive_files or []),
        all_files=file_set,
        pre_redacted_secrets=detected_pre_redacted,
    )

    commands_run: List[str] = []
    outputs: List[str] = []
    total_tests = passed_tests = failed_tests = skipped_tests = 0
    test_cases: List[TestCaseResult] = []
    lint_passed: Optional[bool] = None
    typecheck_passed: Optional[bool] = None
    language_results: Dict[str, Any] = {}

    declared_py_deps: Set[str] = set()
    if "requirements.txt" in contents:
        declared_py_deps.update(_parse_requirements_packages(contents["requirements.txt"]))

    # =========================================================================
    # 1. PYTHON ECOSYSTEM CHECKS
    # =========================================================================
    if has_python:
        py_checks: List[AuditCheckRecord] = []
        py_passed = py_failed = py_skipped = 0

        # 1a. Python compileall syntax check
        t0 = time.perf_counter()
        comp_cmd = "python -m compileall -q ."
        comp_res = await sandbox.execute_command(workspace_id, comp_cmd, timeout=90)
        comp_out = (comp_res.stdout + "\n" + comp_res.stderr).strip()
        commands_run.append(comp_cmd)
        outputs.append(f"$ {comp_cmd} (exit={comp_res.exit_code})\n{comp_out or 'Syntax check passed.'}")
        py_checks.append(
            AuditCheckRecord(
                check_id="python_syntax_compile",
                category="build",
                ecosystem="python",
                command=comp_cmd,
                status="PASSED" if comp_res.exit_code == 0 else "FAILED",
                exit_code=comp_res.exit_code,
                duration_seconds=round(time.perf_counter() - t0, 2),
                passed_count=1 if comp_res.exit_code == 0 else 0,
                failed_count=0 if comp_res.exit_code == 0 else 1,
                summary="Python bytecode syntax compilation passed." if comp_res.exit_code == 0 else "Python compilation failed.",
                stdout_excerpt=comp_res.stdout[:1500],
                stderr_excerpt=comp_res.stderr[:1500],
            )
        )

        # 1b. Python unit / integration tests
        if py_test_files:
            t0 = time.perf_counter()
            cmd = "python -m pytest -v --tb=short"
            res = await sandbox.execute_command(workspace_id, cmd, timeout=180)
            combined = (res.stdout + "\n" + res.stderr).strip()
            used_unittest = False
            if res.exit_code != 0 and "no module named pytest" in combined.lower():
                outputs.append("INFO: pytest module unavailable in sandbox; probing unittest discover.")
                u_cmd = "python -m unittest discover -v"
                u_res = await sandbox.execute_command(workspace_id, u_cmd, timeout=180)
                u_comb = (u_res.stdout + "\n" + u_res.stderr).strip()
                if "ran 0 tests" in u_comb.lower():
                    # Check if test files use pytest functions -> BLOCKED due to missing pytest
                    commands_run.append(cmd)
                    outputs.append(f"$ {cmd} (exit={res.exit_code})\n{combined}")
                    py_checks.append(
                        AuditCheckRecord(
                            check_id="python_unit_tests",
                            category="unit_tests",
                            ecosystem="python",
                            command=cmd,
                            status="BLOCKED",
                            exit_code=res.exit_code,
                            duration_seconds=round(time.perf_counter() - t0, 2),
                            summary="pytest is not installed in this sandbox.",
                            reason="pytest binary/module missing in sandbox and network installation is disabled.",
                            stderr_excerpt=combined[:1500],
                        )
                    )
                else:
                    cmd, res, combined, used_unittest = u_cmd, u_res, u_comb, True
            if not (py_checks and py_checks[-1].check_id == "python_unit_tests"):
                commands_run.append(cmd)
                outputs.append(f"$ {cmd} (exit={res.exit_code})\n{combined}")
                missing_mod = _extract_missing_python_module(combined) if res.exit_code != 0 else None
                is_external_missing = bool(
                    missing_mod
                    and not _is_local_module_name(missing_mod, file_set)
                    and (missing_mod.split(".")[0].lower().replace("-", "_") in declared_py_deps or not allow_net)
                )
                if used_unittest:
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
                    py_passed += u_pass
                    py_failed += u_fail
                    py_skipped += u_skip
                    chk_status = "BLOCKED" if is_external_missing else ("PASSED" if (res.exit_code == 0 and ran_cnt > 0) else "FAILED")
                    py_checks.append(
                        AuditCheckRecord(
                            check_id="python_unit_tests",
                            category="unit_tests",
                            ecosystem="python",
                            command=cmd,
                            status=chk_status,  # type: ignore[arg-type]
                            exit_code=res.exit_code,
                            duration_seconds=round(time.perf_counter() - t0, 2),
                            passed_count=u_pass,
                            failed_count=u_fail if chk_status == "FAILED" else 0,
                            skipped_count=u_skip,
                            summary=f"unittest ran {ran_cnt} test(s): {u_pass} passed, {u_fail} failed.",
                            reason=(
                                f"Missing external dependency '{missing_mod}' in offline sandbox."
                                if chk_status == "BLOCKED"
                                else ("0 tests executed despite discovered test files." if ran_cnt == 0 else None)
                            ),
                            stdout_excerpt=res.stdout[:2000],
                            stderr_excerpt=res.stderr[:2000],
                        )
                    )
                else:
                    t_tot, t_pass, t_fail, t_skip, parsed_cases = _parse_pytest_output(combined)
                    total_tests += t_tot
                    passed_tests += t_pass
                    failed_tests += t_fail
                    skipped_tests += t_skip
                    py_passed += t_pass
                    py_failed += t_fail
                    py_skipped += t_skip
                    test_cases.extend(parsed_cases)
                    if is_external_missing and t_pass == 0:
                        py_checks.append(
                            AuditCheckRecord(
                                check_id="python_unit_tests",
                                category="unit_tests",
                                ecosystem="python",
                                command=cmd,
                                status="BLOCKED",
                                exit_code=res.exit_code,
                                duration_seconds=round(time.perf_counter() - t0, 2),
                                summary=f"Test collection blocked by missing external package '{missing_mod}'.",
                                reason=f"External Python dependency '{missing_mod}' is unavailable in offline sandbox (SANDBOX_ALLOW_NETWORK={allow_net}).",
                                stdout_excerpt=res.stdout[:2000],
                                stderr_excerpt=res.stderr[:2000],
                            )
                        )
                    elif res.exit_code == 5 or t_tot == 0:
                        failed_tests = max(failed_tests, 1)
                        py_failed = max(py_failed, 1)
                        outputs.append(f"ERROR: pytest collected 0 tests (exit={res.exit_code}) despite test file(s): {py_test_files[:5]}.")
                        py_checks.append(
                            AuditCheckRecord(
                                check_id="python_unit_tests",
                                category="unit_tests",
                                ecosystem="python",
                                command=cmd,
                                status="FAILED",
                                exit_code=res.exit_code,
                                duration_seconds=round(time.perf_counter() - t0, 2),
                                failed_count=1,
                                summary=f"pytest collected 0 tests across {len(py_test_files)} test file(s).",
                                reason="Zero tests collected despite test files existing.",
                                stdout_excerpt=res.stdout[:2000],
                                stderr_excerpt=res.stderr[:2000],
                            )
                        )
                    else:
                        if res.exit_code != 0 and t_fail == 0:
                            failed_tests += 1
                            py_failed += 1
                        py_checks.append(
                            AuditCheckRecord(
                                check_id="python_unit_tests",
                                category="unit_tests",
                                ecosystem="python",
                                command=cmd,
                                status="PASSED" if res.exit_code == 0 else "FAILED",
                                exit_code=res.exit_code,
                                duration_seconds=round(time.perf_counter() - t0, 2),
                                passed_count=t_pass,
                                failed_count=max(t_fail, 1 if res.exit_code != 0 else 0),
                                skipped_count=t_skip,
                                summary=f"pytest: {t_pass} passed, {t_fail} failed, {t_skip} skipped (exit={res.exit_code}).",
                                stdout_excerpt=res.stdout[:2500],
                                stderr_excerpt=res.stderr[:2500],
                            )
                        )
        else:
            py_checks.append(
                AuditCheckRecord(
                    check_id="python_unit_tests",
                    category="unit_tests",
                    ecosystem="python",
                    status="NOT_TESTED",
                    summary="No Python test files discovered in repository.",
                    reason="Zero Python test files found; syntax check ran instead.",
                )
            )

        # 1c. Python Ruff lint (full config if configured, else critical E9/F63/F7/F82 only — never style nitpicks)
        has_ruff_cfg = "ruff.toml" in file_set or ".ruff.toml" in file_set or (
            "pyproject.toml" in contents and "[tool.ruff]" in contents["pyproject.toml"]
        )
        has_mypy_cfg = "mypy.ini" in file_set or ".mypy.ini" in file_set or (
            "pyproject.toml" in contents and "[tool.mypy]" in contents["pyproject.toml"]
        )
        ruff_cmd = "ruff check ." if has_ruff_cfg else "ruff check --select E9,F63,F7,F82 ."
        t0 = time.perf_counter()
        ruff_res = await sandbox.execute_command(workspace_id, ruff_cmd, timeout=60)
        ruff_out = (ruff_res.stdout + "\n" + ruff_res.stderr).strip()
        if _is_missing_tool_output(ruff_out):
            py_checks.append(
                AuditCheckRecord(
                    check_id="python_ruff_lint",
                    category="lint",
                    ecosystem="python",
                    command=ruff_cmd,
                    status="BLOCKED" if has_ruff_cfg else "NOT_TESTED",
                    reason="ruff binary unavailable in sandbox.",
                    summary="Ruff linter unavailable in sandbox.",
                )
            )
        else:
            commands_run.append(ruff_cmd)
            outputs.append(f"$ {ruff_cmd} (exit={ruff_res.exit_code})\n{ruff_out or 'Clean.'}")
            lint_passed = ruff_res.exit_code == 0 if lint_passed is None else (lint_passed and ruff_res.exit_code == 0)
            py_checks.append(
                AuditCheckRecord(
                    check_id="python_ruff_lint",
                    category="lint",
                    ecosystem="python",
                    command=ruff_cmd,
                    status="PASSED" if ruff_res.exit_code == 0 else "FAILED",
                    exit_code=ruff_res.exit_code,
                    duration_seconds=round(time.perf_counter() - t0, 2),
                    passed_count=1 if ruff_res.exit_code == 0 else 0,
                    failed_count=0 if ruff_res.exit_code == 0 else 1,
                    summary="Ruff static lint clean." if ruff_res.exit_code == 0 else "Ruff reported lint/AST errors.",
                    stdout_excerpt=ruff_res.stdout[:2000],
                    stderr_excerpt=ruff_res.stderr[:2000],
                )
            )

        if has_mypy_cfg:
            t0 = time.perf_counter()
            mypy_res = await sandbox.execute_command(workspace_id, "mypy .", timeout=90)
            mypy_out = (mypy_res.stdout + "\n" + mypy_res.stderr).strip()
            if _is_missing_tool_output(mypy_out):
                py_checks.append(
                    AuditCheckRecord(
                        check_id="python_mypy_typecheck",
                        category="typecheck",
                        ecosystem="python",
                        command="mypy .",
                        status="BLOCKED",
                        reason="mypy unavailable in sandbox.",
                        summary="mypy configured in repo but unavailable in sandbox.",
                    )
                )
            else:
                commands_run.append("mypy .")
                outputs.append(f"$ mypy . (exit={mypy_res.exit_code})\n{mypy_out or 'Clean.'}")
                typecheck_passed = mypy_res.exit_code == 0 if typecheck_passed is None else (typecheck_passed and mypy_res.exit_code == 0)
                py_checks.append(
                    AuditCheckRecord(
                        check_id="python_mypy_typecheck",
                        category="typecheck",
                        ecosystem="python",
                        command="mypy .",
                        status="PASSED" if mypy_res.exit_code == 0 else "FAILED",
                        exit_code=mypy_res.exit_code,
                        duration_seconds=round(time.perf_counter() - t0, 2),
                        passed_count=1 if mypy_res.exit_code == 0 else 0,
                        failed_count=0 if mypy_res.exit_code == 0 else 1,
                        summary="mypy static typecheck passed." if mypy_res.exit_code == 0 else "mypy reported type errors.",
                        stdout_excerpt=mypy_res.stdout[:2000],
                        stderr_excerpt=mypy_res.stderr[:2000],
                    )
                )

        checks.extend(py_checks)
        language_results["python"] = {
            "test_files": py_test_files,
            "passed_tests": py_passed,
            "failed_tests": py_failed,
            "skipped_tests": py_skipped,
            "checks": [c.model_dump() for c in py_checks],
        }

    # =========================================================================
    # 2. NODE.JS / TYPESCRIPT ECOSYSTEM CHECKS
    # =========================================================================
    if has_js_or_ts:
        node_checks: List[AuditCheckRecord] = []
        node_passed = node_failed = node_skipped = 0
        pkg_raw = contents.get("package.json", "")
        pkg_scripts: Dict[str, Any] = {}
        declared_node_deps: Set[str] = set()
        if has_pkg_json and pkg_raw:
            try:
                pkg_obj = json.loads(pkg_raw)
                pkg_scripts = pkg_obj.get("scripts", {}) or {}
                declared_node_deps = _declared_node_dependencies(pkg_raw)
            except Exception:
                pkg_scripts = {}

        has_node_modules = any(f.startswith("node_modules/") or "/node_modules/" in f for f in files)
        test_script = str(pkg_scripts.get("test", ""))
        has_real_js_test = bool(test_script) and "no test specified" not in test_script.lower()
        node_test_targets = [f for f in js_test_files if f.endswith((".js", ".mjs", ".cjs"))]

        if has_real_js_test:
            # Check if script uses external framework (jest/vitest/mocha) without node_modules in offline sandbox
            uses_ext_runner = any(tok in test_script.lower() for tok in ("jest", "vitest", "mocha", "playwright", "cypress", "tsx", "ts-node"))
            if uses_ext_runner and not has_node_modules and not allow_net:
                node_checks.append(
                    AuditCheckRecord(
                        check_id="node_unit_tests",
                        category="unit_tests",
                        ecosystem="node",
                        command="npm test",
                        status="BLOCKED",
                        summary=f"npm test ('{test_script}') requires node_modules which are not installed in offline sandbox.",
                        reason="External npm test dependencies unavailable because node_modules is absent and SANDBOX_ALLOW_NETWORK=false.",
                    )
                )
            else:
                t0 = time.perf_counter()
                cmd = "npm test"
                res = await sandbox.execute_command(workspace_id, cmd, timeout=180)
                combined = (res.stdout + "\n" + res.stderr).strip()
                missing_npm = _extract_missing_node_module(combined) if res.exit_code != 0 else None
                if res.exit_code != 0 and (
                    _is_missing_tool_output(combined)
                    or (missing_npm and (missing_npm in declared_node_deps or not missing_npm.startswith(".")))
                ):
                    node_checks.append(
                        AuditCheckRecord(
                            check_id="node_unit_tests",
                            category="unit_tests",
                            ecosystem="node",
                            command=cmd,
                            status="BLOCKED",
                            exit_code=res.exit_code,
                            duration_seconds=round(time.perf_counter() - t0, 2),
                            summary=f"npm test blocked by missing runtime/dependency ({missing_npm or 'tool missing'}).",
                            reason=f"Missing external dependency or tool in offline sandbox: {missing_npm or combined[:200]}",
                            stdout_excerpt=res.stdout[:2000],
                            stderr_excerpt=res.stderr[:2000],
                        )
                    )
                else:
                    commands_run.append(cmd)
                    outputs.append(f"$ {cmd} (exit={res.exit_code})\n{combined}")
                    j_tot, j_pass, j_fail, j_skip = _parse_js_test_output(combined)
                    if res.exit_code != 0 and j_fail == 0:
                        j_fail = 1
                        j_tot = max(j_tot, 1)
                    total_tests += j_tot
                    passed_tests += j_pass
                    failed_tests += j_fail
                    skipped_tests += j_skip
                    node_passed += j_pass
                    node_failed += j_fail
                    node_skipped += j_skip
                    node_checks.append(
                        AuditCheckRecord(
                            check_id="node_unit_tests",
                            category="unit_tests",
                            ecosystem="node",
                            command=cmd,
                            status="PASSED" if (res.exit_code == 0 and (j_tot > 0 or not js_test_files)) else "FAILED",
                            exit_code=res.exit_code,
                            duration_seconds=round(time.perf_counter() - t0, 2),
                            passed_count=j_pass,
                            failed_count=j_fail,
                            skipped_count=j_skip,
                            summary=f"npm test: {j_pass} passed, {j_fail} failed (exit={res.exit_code}).",
                            stdout_excerpt=res.stdout[:2000],
                            stderr_excerpt=res.stderr[:2000],
                        )
                    )
        elif node_test_targets:
            t0 = time.perf_counter()
            cmd = "node --test " + " ".join(node_test_targets[:20])
            res = await sandbox.execute_command(workspace_id, cmd, timeout=180)
            combined = (res.stdout + "\n" + res.stderr).strip()
            if _is_missing_tool_output(combined):
                node_checks.append(
                    AuditCheckRecord(
                        check_id="node_unit_tests",
                        category="unit_tests",
                        ecosystem="node",
                        command=cmd,
                        status="BLOCKED",
                        reason="Node runtime unavailable in sandbox.",
                        summary="Node binary unavailable in sandbox.",
                    )
                )
            else:
                missing_npm = _extract_missing_node_module(combined) if res.exit_code != 0 else None
                if res.exit_code != 0 and missing_npm and not missing_npm.startswith("."):
                    node_checks.append(
                        AuditCheckRecord(
                            check_id="node_unit_tests",
                            category="unit_tests",
                            ecosystem="node",
                            command=cmd,
                            status="BLOCKED",
                            exit_code=res.exit_code,
                            duration_seconds=round(time.perf_counter() - t0, 2),
                            summary=f"node --test blocked by missing external package '{missing_npm}'.",
                            reason=f"External npm dependency '{missing_npm}' missing in offline sandbox.",
                            stderr_excerpt=combined[:1500],
                        )
                    )
                else:
                    commands_run.append(cmd)
                    outputs.append(f"$ {cmd} (exit={res.exit_code})\n{combined}")
                    j_tot, j_pass, j_fail, j_skip = _parse_js_test_output(combined)
                    if res.exit_code != 0 and j_fail == 0:
                        j_fail = 1
                        j_tot = max(j_tot, 1)
                    total_tests += j_tot
                    passed_tests += j_pass
                    failed_tests += j_fail
                    skipped_tests += j_skip
                    node_passed += j_pass
                    node_failed += j_fail
                    node_skipped += j_skip
                    node_checks.append(
                        AuditCheckRecord(
                            check_id="node_unit_tests",
                            category="unit_tests",
                            ecosystem="node",
                            command=cmd,
                            status="PASSED" if (res.exit_code == 0 and j_tot > 0) else "FAILED",
                            exit_code=res.exit_code,
                            duration_seconds=round(time.perf_counter() - t0, 2),
                            passed_count=j_pass,
                            failed_count=j_fail,
                            skipped_count=j_skip,
                            summary=f"node --test: {j_pass} passed, {j_fail} failed (exit={res.exit_code}).",
                            stdout_excerpt=res.stdout[:2000],
                            stderr_excerpt=res.stderr[:2000],
                        )
                    )
        else:
            node_checks.append(
                AuditCheckRecord(
                    check_id="node_unit_tests",
                    category="unit_tests",
                    ecosystem="node",
                    status="NOT_TESTED",
                    summary="No Node/JS/TS test runner or test files configured.",
                    reason="No test script in package.json and no JS/TS test files discovered.",
                )
            )

        # 2b. TypeScript tsc check
        if has_tsconfig:
            t0 = time.perf_counter()
            cmd = "tsc --noEmit"
            tsc_res = await sandbox.execute_command(workspace_id, cmd, timeout=120)
            tsc_out = (tsc_res.stdout + "\n" + tsc_res.stderr).strip()
            if _is_missing_tool_output(tsc_out):
                cmd = "npx tsc --noEmit"
                tsc_res = await sandbox.execute_command(workspace_id, cmd, timeout=120)
                tsc_out = (tsc_res.stdout + "\n" + tsc_res.stderr).strip()
            if _is_missing_tool_output(tsc_out):
                node_checks.append(
                    AuditCheckRecord(
                        check_id="typescript_typecheck",
                        category="typecheck",
                        ecosystem="typescript",
                        command=cmd,
                        status="BLOCKED",
                        reason="TypeScript compiler unavailable in sandbox.",
                        summary="tsc unavailable in sandbox.",
                    )
                )
            else:
                commands_run.append(cmd)
                outputs.append(f"$ {cmd} (exit={tsc_res.exit_code})\n{tsc_out or 'TypeScript check passed.'}")
                only_missing_deps = (
                    tsc_res.exit_code != 0
                    and not has_node_modules
                    and "TS2307" in tsc_out
                    and all("TS2307" in ln or not re.search(r"error TS\d+:", ln) for ln in tsc_out.splitlines() if "error TS" in ln)
                )
                if only_missing_deps:
                    node_checks.append(
                        AuditCheckRecord(
                            check_id="typescript_typecheck",
                            category="typecheck",
                            ecosystem="typescript",
                            command=cmd,
                            status="BLOCKED",
                            exit_code=tsc_res.exit_code,
                            duration_seconds=round(time.perf_counter() - t0, 2),
                            summary="TypeScript check blocked by missing node_modules type packages (TS2307).",
                            reason="External npm type definitions unavailable in offline sandbox.",
                            stdout_excerpt=tsc_out[:2000],
                        )
                    )
                else:
                    typecheck_passed = (tsc_res.exit_code == 0) if typecheck_passed is None else (typecheck_passed and tsc_res.exit_code == 0)
                    node_checks.append(
                        AuditCheckRecord(
                            check_id="typescript_typecheck",
                            category="typecheck",
                            ecosystem="typescript",
                            command=cmd,
                            status="PASSED" if tsc_res.exit_code == 0 else "FAILED",
                            exit_code=tsc_res.exit_code,
                            duration_seconds=round(time.perf_counter() - t0, 2),
                            passed_count=1 if tsc_res.exit_code == 0 else 0,
                            failed_count=0 if tsc_res.exit_code == 0 else 1,
                            summary="TypeScript typecheck passed." if tsc_res.exit_code == 0 else "TypeScript compiler reported type errors.",
                            stdout_excerpt=tsc_out[:2500],
                        )
                    )

        # 2c. JS syntax check (`node --check`)
        js_files = [
            f for f in files
            if f.endswith((".js", ".mjs", ".cjs"))
            and "node_modules/" not in f
            and not f.startswith("node_modules")
        ]
        if js_files:
            syn_ok = 0
            syn_bad = 0
            syn_blocked = False
            for js_file in js_files[:25]:
                chk_cmd = f"node --check {js_file}"
                chk_res = await sandbox.execute_command(workspace_id, chk_cmd, timeout=30)
                chk_out = (chk_res.stdout + "\n" + chk_res.stderr).strip()
                if _is_missing_tool_output(chk_out):
                    syn_blocked = True
                    break
                commands_run.append(chk_cmd)
                outputs.append(f"$ {chk_cmd} (exit={chk_res.exit_code})\n{chk_out or 'Syntax OK.'}")
                if chk_res.exit_code != 0:
                    syn_bad += 1
                else:
                    syn_ok += 1
            node_checks.append(
                AuditCheckRecord(
                    check_id="node_syntax_check",
                    category="build",
                    ecosystem="node",
                    command="node --check",
                    status="BLOCKED" if syn_blocked else ("FAILED" if syn_bad else "PASSED"),
                    passed_count=syn_ok,
                    failed_count=syn_bad,
                    summary=f"Node syntax checked {syn_ok + syn_bad} file(s): {syn_bad} error(s)." if not syn_blocked else "Node binary unavailable in sandbox.",
                    reason="node binary missing in sandbox." if syn_blocked else None,
                )
            )

        # 2d. Node lint / build scripts
        if "lint" in pkg_scripts:
            if not has_node_modules and not allow_net:
                node_checks.append(
                    AuditCheckRecord(
                        check_id="node_lint",
                        category="lint",
                        ecosystem="node",
                        command="npm run lint",
                        status="BLOCKED",
                        summary="npm run lint blocked because node_modules is not installed in offline sandbox.",
                        reason="node_modules absent and SANDBOX_ALLOW_NETWORK=false.",
                    )
                )
            else:
                l_res = await sandbox.execute_command(workspace_id, "npm run lint", timeout=120)
                l_out = (l_res.stdout + "\n" + l_res.stderr).strip()
                if _is_missing_tool_output(l_out):
                    node_checks.append(
                        AuditCheckRecord(
                            check_id="node_lint",
                            category="lint",
                            ecosystem="node",
                            command="npm run lint",
                            status="BLOCKED",
                            reason="Lint executable unavailable in sandbox.",
                            summary="npm run lint tool unavailable.",
                        )
                    )
                else:
                    commands_run.append("npm run lint")
                    outputs.append(f"$ npm run lint (exit={l_res.exit_code})\n{l_out or 'Clean.'}")
                    lint_passed = (l_res.exit_code == 0) if lint_passed is None else (lint_passed and l_res.exit_code == 0)
                    node_checks.append(
                        AuditCheckRecord(
                            check_id="node_lint",
                            category="lint",
                            ecosystem="node",
                            command="npm run lint",
                            status="PASSED" if l_res.exit_code == 0 else "FAILED",
                            exit_code=l_res.exit_code,
                            passed_count=1 if l_res.exit_code == 0 else 0,
                            failed_count=0 if l_res.exit_code == 0 else 1,
                            summary="JS/TS lint passed." if l_res.exit_code == 0 else "JS/TS lint failed.",
                            stdout_excerpt=l_out[:2000],
                        )
                    )

        checks.extend(node_checks)
        language_results["node"] = {
            "test_files": js_test_files,
            "passed_tests": node_passed,
            "failed_tests": node_failed,
            "skipped_tests": node_skipped,
            "checks": [c.model_dump() for c in node_checks],
        }

    # Determine overall audit check verdict honestly:
    # - FAILED if any check status == FAILED
    # - BLOCKED if no check FAILED, >=1 check BLOCKED, and either unit tests were blocked or no test suite passed
    # - NOT_TESTED if 0 test suites ran & 0 failed & 0 blocked
    # - PASSED only when >=1 check passed and 0 failed (and if unit tests were blocked, NEVER claim PASSED!)
    has_failed = any(c.status == "FAILED" for c in checks)
    has_blocked = any(c.status == "BLOCKED" for c in checks)
    unit_test_checks = [c for c in checks if c.category == "unit_tests"]
    any_unit_passed = any(c.status == "PASSED" for c in unit_test_checks)
    all_unit_not_tested = bool(unit_test_checks) and all(c.status == "NOT_TESTED" for c in unit_test_checks)

    if has_failed:
        overall_status = "FAILED"
        overall_passed = False
    elif has_blocked:
        overall_status = "BLOCKED"
        overall_passed = False
    elif unit_test_checks and all_unit_not_tested and not any_unit_passed:
        overall_status = "NOT_TESTED"
        overall_passed = False
    elif any(c.status == "PASSED" for c in checks):
        overall_status = "PASSED"
        overall_passed = True
    else:
        overall_status = "NOT_TESTED"
        overall_passed = False

    raw_output = "\n\n".join(outputs)[:24000]
    repair_analysis = None if overall_passed else (
        f"Audit technical verification status={overall_status}. "
        f"Failed={sum(1 for c in checks if c.status == 'FAILED')}, "
        f"Blocked={sum(1 for c in checks if c.status == 'BLOCKED')}, "
        f"NotTested={sum(1 for c in checks if c.status == 'NOT_TESTED')}."
        + (f"\nOutput excerpt:\n{raw_output[-3500:]}" if raw_output else "")
    )

    testing_result = TestingResult(
        passed=overall_passed,
        overall_status=overall_status,
        total_tests=total_tests,
        passed_tests=passed_tests,
        failed_tests=failed_tests,
        skipped_tests=skipped_tests,
        commands_run=commands_run,
        discovered_test_files=discovered_test_files,
        lint_passed=lint_passed,
        typecheck_passed=typecheck_passed,
        test_cases=test_cases,
        checks=checks,
        language_results=language_results,
        raw_output=raw_output,
        repair_needed=has_failed,
        repair_analysis=repair_analysis,
    )
    return testing_result, static_findings
