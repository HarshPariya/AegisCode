"""Complete Repository Inventory, Classification, Dependency Graph & Bounded Context Selection."""
from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from database.models.audit import RepositoryAuditFile
from packages.contracts.models import AuditInventorySummary, EcosystemInventory
from packages.shared.logging import get_logger, redact_secrets
from sandbox.interface.base import SandboxProvider
from sandbox.policy import scan_for_prompt_injection, validate_safe_relative_path

logger = get_logger("aegiscode.audit.inventory")

_BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".svgz",
    ".pdf", ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".lib",
    ".pyc", ".pyo", ".pyd", ".class", ".jar", ".war", ".whl",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".sqlite", ".db", ".pack", ".idx",
}

_EXCLUDED_DIR_REASONS = {
    "node_modules": "dependency_directory",
    ".venv": "dependency_directory",
    "venv": "dependency_directory",
    "env": "dependency_directory",
    "__pycache__": "generated_or_cache",
    ".pytest_cache": "generated_or_cache",
    ".mypy_cache": "generated_or_cache",
    ".ruff_cache": "generated_or_cache",
    ".git": "git_metadata",
    ".next": "build_output",
    "dist": "build_output",
    "build": "build_output",
    "out": "build_output",
    "target": "build_output",
    "coverage": "build_output",
    ".turbo": "build_output",
    "vendor": "vendored_library",
    "third_party": "vendored_library",
}

_SOURCE_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs", ".c", ".cpp", ".h", ".hpp", ".sql",
}

_CONFIG_EXTS = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env.example"}

_MANIFEST_NAMES = {
    "package.json", "pyproject.toml", "requirements.txt", "requirements-dev.txt",
    "setup.py", "setup.cfg", "pipfile", "cargo.toml", "go.mod", "pom.xml",
    "build.gradle", "gemfile", "composer.json",
}

_LOCKFILE_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
    "pipfile.lock", "uv.lock", "cargo.lock", "go.sum",
}

_ENTRYPOINT_NAMES = {
    "main.py", "app.py", "server.py", "wsgi.py", "asgi.py", "manage.py", "cli.py",
    "index.ts", "index.js", "server.ts", "server.js", "app.ts", "app.js", "main.ts", "main.js",
}


@dataclass
class InventoryBuildOutput:
    summary: AuditInventorySummary
    files: List[RepositoryAuditFile]
    inspected_contents: Dict[str, str] = field(default_factory=dict)
    prompt_injection_warnings: List[str] = field(default_factory=list)
    blocked_sensitive_files: List[str] = field(default_factory=list)
    pre_redacted_secrets: List[Dict[str, Any]] = field(default_factory=list)
    import_graph: Dict[str, List[str]] = field(default_factory=dict)
    reverse_import_graph: Dict[str, List[str]] = field(default_factory=dict)


def _collect_pre_redacted_secrets(fpath: str, raw_content: str) -> List[Dict[str, Any]]:
    """Detect credential/key literals before redaction without ever storing raw secret values."""
    if fpath.endswith((".md", ".txt", ".rst")):
        return []
    low = fpath.lower()
    base = low.rsplit("/", 1)[-1]
    is_test = (
        base.startswith("test_")
        or base.endswith(("_test.py", ".test.js", ".test.ts", ".spec.js", ".spec.ts"))
        or "/tests/" in low
        or low.startswith("tests/")
    )
    if is_test and ("test_security" in low or "SecurityBlockError" in raw_content):
        return []

    hits: List[Dict[str, Any]] = []
    for ln_no, line in enumerate(raw_content.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//", "/*", "*")):
            continue
        if "re.compile(" in line or "_SECRET_PATTERNS" in raw_content[:800]:
            continue
        if redact_secrets(line) != line or ("-----BEGIN " in stripped and "PRIVATE KEY-----" in stripped):
            if any(tok in line for tok in ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_")):
                title = "Hardcoded GitHub Credential"
            elif "PRIVATE KEY" in stripped:
                title = "Committed Private Cryptographic Key"
            else:
                title = "Hardcoded Cloud/API Secret"
            hits.append(
                {
                    "file_path": fpath,
                    "line_no": ln_no,
                    "severity": "Critical",
                    "title": title,
                    "redacted_excerpt": redact_secrets(stripped)[:120],
                }
            )
    return hits


def _detect_ecosystem(file_path: str) -> str:
    low = file_path.lower()
    base = low.rsplit("/", 1)[-1]
    if low.endswith(".py") or base in ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "pytest.ini", "ruff.toml", "mypy.ini", "poetry.lock", "uv.lock"):
        return "python"
    if low.endswith((".ts", ".tsx")) or base.startswith("tsconfig") or base.endswith("tsconfig.json"):
        return "typescript"
    if low.endswith((".js", ".jsx", ".mjs", ".cjs")) or base in ("package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", ".eslintrc.json", ".eslintrc.js", "next.config.js", "next.config.mjs"):
        return "node"
    if low.endswith(".go") or base in ("go.mod", "go.sum"):
        return "go"
    if low.endswith(".rs") or base in ("cargo.toml", "cargo.lock"):
        return "rust"
    return "general"


def classify_file_path(file_path: str) -> Tuple[str, Optional[str]]:
    """Classify a repository relative path into role category and optional exclusion reason."""
    norm = file_path.replace("\\", "/").lstrip("/")
    low = norm.lower()
    parts = [p for p in low.split("/") if p]
    base = parts[-1] if parts else low
    _, ext = os.path.splitext(base)

    for seg in parts[:-1]:
        if seg in _EXCLUDED_DIR_REASONS:
            return "excluded", _EXCLUDED_DIR_REASONS[seg]

    if base in _EXCLUDED_DIR_REASONS:
        return "excluded", _EXCLUDED_DIR_REASONS[base]

    if base.startswith(".env") and base not in (".env.example", ".env.production.template", ".env.test.example"):
        return "excluded", "blocked_secret_file"

    if ext in _BINARY_EXTS:
        return "excluded", "binary_asset"

    if base.endswith((".min.js", ".min.css", ".bundle.js", ".map")):
        return "excluded", "generated_or_minified"

    if base in _LOCKFILE_NAMES:
        return "lockfile", None

    if base in _MANIFEST_NAMES or base.startswith("requirements") and base.endswith(".txt"):
        return "manifest", None

    if ".github/workflows/" in low or ".gitlab-ci" in base or ".circleci/" in low or base == "jenkinsfile":
        return "ci_cd", None

    if base.startswith("dockerfile") or "docker-compose" in base or base in ("render.yaml", "vercel.json", "procfile") or ext == ".tf" or any(p in ("terraform", "k8s", "helm", "deploy") for p in parts[:-1]):
        return "infra_deploy", None

    if any(p in ("migrations", "alembic") for p in parts[:-1]) or base in ("schema.sql", "schema.prisma", "alembic.ini") or "migration" in base or "database/models" in low:
        return "schema_migration", None

    if base.startswith(("openapi", "swagger")) or ext in (".graphql", ".gql", ".proto"):
        return "api_definition", None

    if (
        base.startswith("test_")
        or base.endswith(("_test.py", ".test.js", ".spec.js", ".test.mjs", ".spec.mjs", ".test.cjs", ".spec.cjs", ".test.ts", ".spec.ts", ".test.tsx", ".spec.tsx"))
        or base in ("conftest.py", "pytest.ini")
        or any(p in ("tests", "test", "__tests__", "e2e") for p in parts[:-1])
    ):
        return "test", None

    if any(tok in low for tok in ("auth", "oauth", "jwt", "rbac", "permission", "security", "crypto")):
        if ext in _SOURCE_EXTS or ext in _CONFIG_EXTS:
            return "auth_authz", None

    if any(tok in low for tok in ("worker", "celery", "queue", "cron", "consumer")) and ext in _SOURCE_EXTS:
        return "worker", None

    if any(p in ("routes", "routers", "controllers", "endpoints") for p in parts[:-1]) and ext in _SOURCE_EXTS:
        return "api_definition", None

    if base in _ENTRYPOINT_NAMES or (len(parts) <= 2 and base in ("main.py", "app.py", "server.py", "index.ts", "index.js")):
        return "entrypoint", None

    if any(p in ("shared", "common", "utils", "lib", "helpers", "core") for p in parts[:-1]) and ext in _SOURCE_EXTS:
        return "shared_module", None

    if base in ("ruff.toml", ".ruff.toml", "mypy.ini", ".mypy.ini", "tsconfig.json", "jest.config.js", "jest.config.ts", "vitest.config.ts", ".eslintrc.json") or ext in _CONFIG_EXTS:
        return "config", None

    if ext in (".md", ".rst", ".txt") or base.startswith("readme"):
        return "docs", None

    if ext in _SOURCE_EXTS:
        return "source", None

    if base.startswith(".env") and base not in (".env.example", ".env.production.template", ".env.test.example"):
        return "excluded", "blocked_secret_file"

    return "config", None


def _compute_priority_score(file_path: str, category: str) -> int:
    weights = {
        "manifest": 100,
        "ci_cd": 95,
        "auth_authz": 92,
        "entrypoint": 90,
        "api_definition": 86,
        "schema_migration": 84,
        "worker": 82,
        "config": 78,
        "shared_module": 75,
        "source": 70,
        "test": 65,
        "infra_deploy": 60,
        "docs": 40,
        "lockfile": 30,
        "excluded": 0,
    }
    base = weights.get(category, 50)
    depth_penalty = min(15, file_path.count("/") * 2)
    return max(0, base - depth_penalty)


def _extract_python_imports(content: str) -> List[str]:
    imports: List[str] = []
    try:
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imports.append(node.module)
    except SyntaxError:
        pass
    return list(dict.fromkeys(imports))


_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+[^'"]*?\s+from\s+['"]([^'"]+)['"]|require\(\s*['"]([^'"]+)['"]\s*\))"""
)


def _extract_js_imports(content: str) -> List[str]:
    found: List[str] = []
    for m in _JS_IMPORT_RE.finditer(content):
        mod = m.group(1) or m.group(2)
        if mod:
            found.append(mod)
    return list(dict.fromkeys(found))


def _resolve_local_import_targets(
    source_path: str, raw_imports: List[str], known_files: Set[str]
) -> List[str]:
    targets: List[str] = []
    src_dir = source_path.rsplit("/", 1)[0] if "/" in source_path else ""
    for imp in raw_imports:
        if imp.startswith("."):
            rel = os.path.normpath(os.path.join(src_dir, imp)).replace("\\", "/")
            for cand in (
                rel,
                f"{rel}.ts", f"{rel}.tsx", f"{rel}.js", f"{rel}.jsx", f"{rel}.mjs",
                f"{rel}/index.ts", f"{rel}/index.js", f"{rel}.py", f"{rel}/__init__.py",
            ):
                clean = cand.lstrip("./")
                if clean in known_files:
                    targets.append(clean)
                    break
        else:
            mod_path = imp.replace(".", "/")
            for cand in (f"{mod_path}.py", f"{mod_path}/__init__.py", f"{mod_path}.ts", f"{mod_path}.js"):
                if cand in known_files:
                    targets.append(cand)
                    break
    return list(dict.fromkeys(targets))


def _parse_ci_commands(yaml_text: str) -> List[str]:
    cmds: List[str] = []
    for line in yaml_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("run:"):
            cmd = stripped[4:].strip().strip("\"'")
            if cmd and not cmd.startswith("|") and not cmd.startswith(">"):
                cmds.append(cmd)
        elif any(stripped.startswith(prefix) for prefix in ("pytest", "python -m pytest", "python -m unittest", "ruff ", "mypy ", "npm ", "npx ", "yarn ", "pnpm ", "node ")):
            cmds.append(stripped)
    return list(dict.fromkeys(cmds))


async def build_repository_inventory(
    *,
    audit_id: str,
    task_id: str,
    organization_id: str,
    repository_id: str,
    sandbox: SandboxProvider,
    workspace_id: str,
    archive_manifest: Optional[List[Dict[str, Any]]] = None,
    blocked_sensitive_files: Optional[List[str]] = None,
    max_inspect_files: int = 120,
    max_inspect_bytes: int = 450_000,
) -> InventoryBuildOutput:
    """Discover all tracked files, classify, build dependency graph, and load bounded contents."""
    # 1. Discover tracked files inside sandbox without depth limits
    tracked_paths: Set[str] = set()
    git_res = await sandbox.execute_command(workspace_id, "git ls-files")
    if git_res.exit_code == 0 and git_res.stdout.strip():
        for ln in git_res.stdout.splitlines():
            p = ln.strip().strip('"').replace("\\", "/")
            if p:
                tracked_paths.add(p)

    try:
        sb_files = await sandbox.list_files(workspace_id)
        for p in sb_files:
            clean = p.strip().replace("\\", "/")
            if clean:
                tracked_paths.add(clean)
    except Exception as exc:
        logger.debug(f"sandbox.list_files fallback note: {exc}")

    manifest_by_path: Dict[str, Dict[str, Any]] = {}
    for entry in archive_manifest or []:
        fp = str(entry.get("file_path") or "").replace("\\", "/").lstrip("/")
        if fp:
            tracked_paths.add(fp)
            manifest_by_path[fp] = entry

    blocked_set = {p.replace("\\", "/").lstrip("/") for p in (blocked_sensitive_files or []) if p}
    tracked_paths.update(blocked_set)

    sorted_paths = sorted(tracked_paths)
    file_records_by_path: Dict[str, RepositoryAuditFile] = {}
    exclusion_reasons: Dict[str, int] = {}
    category_counts: Dict[str, int] = {}

    inspectable_candidates: List[Tuple[int, str]] = []

    for fpath in sorted_paths:
        cat, excl_reason = classify_file_path(fpath)
        eco = _detect_ecosystem(fpath)
        m_entry = manifest_by_path.get(fpath) or {}
        size_bytes = int(m_entry.get("size_bytes") or 0)
        if fpath in blocked_set:
            cat = "excluded"
            excl_reason = "blocked_secret_file"
        elif m_entry and not m_entry.get("hydratable", True) and not excl_reason:
            cat = "excluded"
            excl_reason = str(m_entry.get("reason") or "unreadable_archive_entry")

        if size_bytes > 512 * 1024 and not excl_reason:
            cat = "excluded"
            excl_reason = "oversized_file"

        category_counts[cat] = category_counts.get(cat, 0) + 1
        prio = _compute_priority_score(fpath, cat)

        if excl_reason:
            exclusion_reasons[excl_reason] = exclusion_reasons.get(excl_reason, 0) + 1
            rec = RepositoryAuditFile(
                organization_id=organization_id,
                audit_id=audit_id,
                task_id=task_id,
                repository_id=repository_id,
                file_path=fpath,
                category=cat,
                ecosystem=eco,
                size_bytes=size_bytes,
                inspection_status="unreadable" if excl_reason == "blocked_secret_file" else "excluded",
                exclusion_reason=None if excl_reason == "blocked_secret_file" else excl_reason,
                unreadable_reason=excl_reason if excl_reason == "blocked_secret_file" else None,
                priority_score=0,
                contains_sensitive_warning=(excl_reason == "blocked_secret_file"),
            )
        else:
            rec = RepositoryAuditFile(
                organization_id=organization_id,
                audit_id=audit_id,
                task_id=task_id,
                repository_id=repository_id,
                file_path=fpath,
                category=cat,
                ecosystem=eco,
                size_bytes=size_bytes,
                inspection_status="static_only",
                priority_score=prio,
            )
            if cat != "lockfile":
                inspectable_candidates.append((prio, fpath))

        file_records_by_path[fpath] = rec

    # Sort inspectable files by priority (descending), then path length & alphabetical
    inspectable_candidates.sort(key=lambda item: (-item[0], len(item[1]), item[1]))

    inspected_contents: Dict[str, str] = {}
    injection_warnings: List[str] = []
    pre_redacted_secrets: List[Dict[str, Any]] = []
    bytes_read = 0
    files_unreadable = len(blocked_set)
    bounded_truncated = False

    for _prio, fpath in inspectable_candidates:
        if len(inspected_contents) >= max_inspect_files or bytes_read >= max_inspect_bytes:
            bounded_truncated = True
            break
        rec = file_records_by_path[fpath]
        try:
            validate_safe_relative_path(fpath)
            raw_content = await sandbox.read_file(workspace_id, fpath)
        except Exception as exc:
            rec.inspection_status = "unreadable"
            rec.unreadable_reason = redact_secrets(str(exc))[:200]
            files_unreadable += 1
            continue

        content_bytes = len(raw_content.encode("utf-8", errors="replace"))
        if content_bytes > 512 * 1024:
            rec.inspection_status = "excluded"
            rec.exclusion_reason = "oversized_file"
            exclusion_reasons["oversized_file"] = exclusion_reasons.get("oversized_file", 0) + 1
            continue

        if bytes_read + content_bytes > max_inspect_bytes and len(inspected_contents) > 0:
            bounded_truncated = True
            break

        inj = scan_for_prompt_injection(raw_content)
        if inj:
            injection_warnings.append(f"Potential prompt-injection text in {fpath}: {inj[0]}")
            rec.contains_sensitive_warning = True

        pre_redacted_secrets.extend(_collect_pre_redacted_secrets(fpath, raw_content))
        redacted = redact_secrets(raw_content)
        inspected_contents[fpath] = redacted
        bytes_read += content_bytes
        rec.size_bytes = content_bytes
        rec.line_count = len(raw_content.splitlines())
        rec.inspection_status = "inspected"

    if len(inspectable_candidates) > len(inspected_contents):
        # Check if remaining non-unreadable inspectables were skipped due to budget
        uninspected = [
            fp for _p, fp in inspectable_candidates
            if file_records_by_path[fp].inspection_status == "static_only"
        ]
        if uninspected:
            bounded_truncated = True

    # Build import & reverse-import graph across inspected files
    known_set = set(file_records_by_path.keys())
    import_graph: Dict[str, List[str]] = {}
    reverse_graph: Dict[str, List[str]] = {}
    for fpath, content in inspected_contents.items():
        if fpath.endswith(".py"):
            raw_imps = _extract_python_imports(content)
        elif fpath.endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")):
            raw_imps = _extract_js_imports(content)
        else:
            raw_imps = []
        file_records_by_path[fpath].imports = raw_imps[:40]
        local_targets = _resolve_local_import_targets(fpath, raw_imps, known_set)
        import_graph[fpath] = local_targets
        for tgt in local_targets:
            reverse_graph.setdefault(tgt, []).append(fpath)

    for tgt, callers in reverse_graph.items():
        if tgt in file_records_by_path:
            file_records_by_path[tgt].imported_by_count = len(callers)

    # Detect languages, frameworks, runtimes, managers, commands, DB, integrations
    languages: Set[str] = set()
    frameworks: Set[str] = set()
    runtimes: Set[str] = set()
    dep_managers: Set[str] = set()
    test_frameworks: Set[str] = set()
    build_commands: List[str] = []
    lint_commands: List[str] = []
    typecheck_commands: List[str] = []
    test_commands: List[str] = []
    ci_commands: List[str] = []
    db_techs: Set[str] = set()
    integrations: Set[str] = set()
    ecosystems: Dict[str, EcosystemInventory] = {}

    for rec in file_records_by_path.values():
        if rec.category == "excluded":
            continue
        eco_name = rec.ecosystem
        if eco_name != "general":
            eco_obj = ecosystems.setdefault(eco_name, EcosystemInventory(ecosystem=eco_name))
            eco_obj.files_count += 1
            if rec.inspection_status == "inspected":
                eco_obj.inspected_files_count += 1
            if rec.category == "manifest":
                eco_obj.manifests.append(rec.file_path)
            elif rec.category == "lockfile":
                eco_obj.lockfiles.append(rec.file_path)
            elif rec.category == "test":
                eco_obj.test_files.append(rec.file_path)

        low = rec.file_path.lower()
        if low.endswith(".py"):
            languages.add("Python")
        elif low.endswith((".ts", ".tsx")):
            languages.add("TypeScript")
        elif low.endswith((".js", ".jsx", ".mjs", ".cjs")):
            languages.add("JavaScript")
        elif low.endswith(".go"):
            languages.add("Go")
        elif low.endswith(".rs"):
            languages.add("Rust")

    # Inspect manifests, configs & CI files for commands and tech stack
    for fpath, content in inspected_contents.items():
        base = fpath.rsplit("/", 1)[-1].lower()
        low_content = content.lower()

        if base == "package.json":
            dep_managers.add("npm")
            runtimes.add("Node.js")
            try:
                pkg = json.loads(content)
                deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
                if "typescript" in deps or "tsconfig.json" in known_set:
                    languages.add("TypeScript")
                if "next" in deps:
                    frameworks.add("Next.js")
                if "react" in deps:
                    frameworks.add("React")
                if "express" in deps:
                    frameworks.add("Express")
                if "fastify" in deps:
                    frameworks.add("Fastify")
                if "@nestjs/core" in deps:
                    frameworks.add("NestJS")
                if "jest" in deps:
                    test_frameworks.add("Jest")
                if "vitest" in deps:
                    test_frameworks.add("Vitest")
                if "playwright" in deps or "@playwright/test" in deps:
                    test_frameworks.add("Playwright")
                if "mongoose" in deps or "mongodb" in deps:
                    db_techs.add("MongoDB")
                if "pg" in deps or "prisma" in deps or "@prisma/client" in deps:
                    db_techs.add("PostgreSQL")
                scripts = pkg.get("scripts") or {}
                test_sc = str(scripts.get("test") or "")
                if test_sc and "no test specified" not in test_sc.lower():
                    cmd = "npm test"
                    test_commands.append(cmd)
                    if "node" in ecosystems:
                        ecosystems["node"].discovered_test_commands.append(cmd)
                if "lint" in scripts:
                    lint_commands.append("npm run lint")
                    if "node" in ecosystems:
                        ecosystems["node"].discovered_lint_commands.append("npm run lint")
                if "build" in scripts:
                    build_commands.append("npm run build")
                    if "node" in ecosystems:
                        ecosystems["node"].discovered_build_commands.append("npm run build")
                for tc_key in ("type-check", "typecheck"):
                    if tc_key in scripts:
                        typecheck_commands.append(f"npm run {tc_key}")
            except Exception:
                pass

        if base == "yarn.lock":
            dep_managers.add("yarn")
        if base == "pnpm-lock.yaml":
            dep_managers.add("pnpm")
        if base in ("requirements.txt", "requirements-dev.txt"):
            dep_managers.add("pip")
            runtimes.add("Python")
        if base == "pyproject.toml":
            runtimes.add("Python")
            if "poetry" in low_content:
                dep_managers.add("poetry")
            elif "uv" in low_content:
                dep_managers.add("uv")
            else:
                dep_managers.add("pip")
            if "[tool.ruff]" in low_content:
                lint_commands.append("ruff check .")
                if "python" in ecosystems:
                    ecosystems["python"].discovered_lint_commands.append("ruff check .")
            if "[tool.mypy]" in low_content:
                typecheck_commands.append("mypy .")
                if "python" in ecosystems:
                    ecosystems["python"].discovered_typecheck_commands.append("mypy .")
            if "[tool.pytest" in low_content:
                test_frameworks.add("pytest")
                test_commands.append("python -m pytest -v --tb=short")
                if "python" in ecosystems:
                    ecosystems["python"].discovered_test_commands.append("python -m pytest -v --tb=short")

        if base in ("ruff.toml", ".ruff.toml"):
            lint_commands.append("ruff check .")
            if "python" in ecosystems:
                ecosystems["python"].discovered_lint_commands.append("ruff check .")
        if base in ("mypy.ini", ".mypy.ini"):
            typecheck_commands.append("mypy .")
            if "python" in ecosystems:
                ecosystems["python"].discovered_typecheck_commands.append("mypy .")
        if base == "pytest.ini":
            test_frameworks.add("pytest")
            test_commands.append("python -m pytest -v --tb=short")
            if "python" in ecosystems:
                ecosystems["python"].discovered_test_commands.append("python -m pytest -v --tb=short")
        if base == "tsconfig.json" or fpath.lower().endswith("/tsconfig.json"):
            typecheck_commands.append("tsc --noEmit")
            if "typescript" in ecosystems:
                ecosystems["typescript"].discovered_typecheck_commands.append("tsc --noEmit")

        if ".github/workflows/" in fpath.lower():
            ci_commands.extend(_parse_ci_commands(content))

        # Framework / DB / integration signals
        if "fastapi" in low_content:
            frameworks.add("FastAPI")
        if "django" in low_content:
            frameworks.add("Django")
        if "flask" in low_content:
            frameworks.add("Flask")
        if "pytest" in low_content and fpath.endswith((".py", ".ini", ".toml", ".txt", ".yml", ".yaml")):
            test_frameworks.add("pytest")
        if "unittest" in low_content and fpath.endswith(".py"):
            test_frameworks.add("unittest")
        if "node:test" in low_content or "node --test" in low_content:
            test_frameworks.add("node:test")
        if "motor" in low_content or "pymongo" in low_content or "mongodb" in low_content:
            db_techs.add("MongoDB")
        if "sqlalchemy" in low_content or "psycopg" in low_content or "postgres" in low_content:
            db_techs.add("PostgreSQL")
        if "sqlite" in low_content:
            db_techs.add("SQLite")
        if "redis" in low_content:
            db_techs.add("Redis")
        if "api.github.com" in low_content or "octokit" in low_content:
            integrations.add("GitHub API")
        if "stripe" in low_content:
            integrations.add("Stripe")
        if "e2b" in low_content:
            integrations.add("E2B Sandbox")

    # Compute exact counts
    all_recs = list(file_records_by_path.values())
    total_tracked = len(all_recs)
    source_count = sum(
        1
        for r in all_recs
        if r.category in ("source", "entrypoint", "shared_module", "api_definition", "auth_authz", "worker", "schema_migration")
    )
    config_count = sum(1 for r in all_recs if r.category in ("config", "manifest", "lockfile", "ci_cd", "infra_deploy"))
    test_count = sum(1 for r in all_recs if r.category == "test")
    excluded_count = sum(1 for r in all_recs if r.inspection_status == "excluded")
    inspected_count = sum(1 for r in all_recs if r.inspection_status == "inspected")
    inspectable_count = max(0, total_tracked - excluded_count)

    content_cov = round((inspected_count / inspectable_count) * 100.0, 1) if inspectable_count > 0 else 100.0
    tracked_cov = round((inspected_count / total_tracked) * 100.0, 1) if total_tracked > 0 else 100.0

    notes: List[str] = []
    if bounded_truncated:
        notes.append(
            f"Bounded context limit reached: deeply inspected {inspected_count} of {inspectable_count} inspectable files "
            f"(coverage={content_cov}%). Remaining files received path/metadata classification only."
        )
    if excluded_count > 0:
        notes.append(f"Excluded {excluded_count} generated/binary/dependency/build files: {exclusion_reasons}")
    if blocked_set:
        notes.append(f"Blocked reading {len(blocked_set)} tracked secret/env file(s) to preserve secret isolation.")

    summary = AuditInventorySummary(
        total_tracked_files=total_tracked,
        source_files_discovered=source_count,
        config_files_discovered=config_count,
        test_files_discovered=test_count,
        inspectable_files_count=inspectable_count,
        files_actually_inspected=inspected_count,
        files_excluded=excluded_count,
        files_unreadable=files_unreadable,
        exclusion_reasons=exclusion_reasons,
        content_analysis_coverage_pct=content_cov,
        tracked_file_coverage_pct=tracked_cov,
        languages=sorted(languages),
        frameworks=sorted(frameworks),
        runtimes=sorted(runtimes),
        dependency_managers=sorted(dep_managers),
        test_frameworks=sorted(test_frameworks),
        build_commands=list(dict.fromkeys(build_commands)),
        lint_commands=list(dict.fromkeys(lint_commands)),
        typecheck_commands=list(dict.fromkeys(typecheck_commands)),
        test_commands=list(dict.fromkeys(test_commands)),
        ci_commands=list(dict.fromkeys(ci_commands)),
        database_technologies=sorted(db_techs),
        external_integrations=sorted(integrations),
        ecosystems=ecosystems,
        category_counts=category_counts,
        bounded_context_truncated=bounded_truncated,
        inspection_notes=notes,
    )

    return InventoryBuildOutput(
        summary=summary,
        files=all_recs,
        inspected_contents=inspected_contents,
        prompt_injection_warnings=injection_warnings,
        blocked_sensitive_files=sorted(blocked_set),
        pre_redacted_secrets=pre_redacted_secrets,
        import_graph=import_graph,
        reverse_import_graph=reverse_graph,
    )
