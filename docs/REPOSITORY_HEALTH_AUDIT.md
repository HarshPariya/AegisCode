# AegisCode — Full Repository Health Audit & Autonomous Root-Cause Repair

**Feature Status:** Implemented & Verified Locally + on Custom E2B Micro-VMs (`aegiscode-sandbox-v1`)

**Re-Audit Date:** 2026-12-21

---

## 1. Feature Overview & Operational Modes

The **Full Repository Health Audit** capability turns AegisCode into an end-to-end codebase auditing and root-cause repair engineer using the existing 8-agent orchestration runtime, GitHub PAT integration, E2B isolation, approval policies, MongoDB persistence, and dark-cyan Next.js frontend.

Users can choose `TaskType = "full_repository_health_audit"` in two explicitly separated modes:

| Mode | Identifier | File Mutations | Branch / Commit / PR | Primary Output |
| :--- | :--- | :--- | :--- | :--- |
| **Mode A — Audit Only** | `audit_only` | **Forbidden** (`CodingAgent` & `RepairAgent` excluded by `SupervisorAgent` routing) | **None** (`0` commits, `0` PRs) | Complete file inventory, real check results, root-cause findings, proposed repair plan, Markdown/JSON report |
| **Mode B — Audit and Fix** | `audit_and_fix` | Permitted after plan approval (only justified files) | Created only when justified repairs pass checks & review/PR gates | Everything in Audit Only + approved repairs, before/after verification results, inspected Git diff, Pull Request URL & Commit SHA |

---

## 2. Complete Repository Inventory & Honest Coverage Semantics

Implemented in [`orchestration/audit/inventory.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/orchestration/audit/inventory.py), [`integrations/github/client.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/integrations/github/client.py) (`download_archive_with_manifest`), and [`sandbox/remote/e2b_sandbox.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/sandbox/remote/e2b_sandbox.py) (`list_files`).

- **Tracked Tree Discovery:** Combines GitHub zipball archive manifests with `git ls-files` / depth-unbounded sandbox traversal (including dot-directories like `.github/workflows/` and `.eslintrc*`).
- **Role & Ecosystem Classification:** Categorizes files into `source`, `entrypoint`, `shared_module`, `config`, `manifest`, `lockfile`, `test`, `ci_cd`, `schema_migration`, `api_definition`, `auth_authz`, `worker`, `infra_deploy`, `documentation`, or `excluded`.
- **Transparent Exclusions:** Binary assets, generated/minified bundles, `.git` metadata, build outputs (`dist`, `build`, `.next`, `target`), `node_modules`/`.venv`/vendored directories, and oversized (`> 512 KB`) files are explicitly classified as excluded with concrete `exclusion_reason` counters rather than silently ignored.
- **Secret Isolation:** `.env*` secret files (except `.env.example` / `.env.production.template` / `.env.test.example`) are blocked from sandbox hydration (`blocked_secret_file`) and counted as unreadable (`files_unreadable`). Inline credentials/keys are detected by `_collect_pre_redacted_secrets` before calling `redact_secrets()` so raw secret values never enter LLM prompts, persisted findings, events, or Markdown reports.
- **Bounded Large-Repo Inspection:** Respects `max_inspect_files` and `max_inspect_bytes` budgets, prioritizing entrypoints, manifests, auth/security code, schemas, CI/CD configs, tests, and high-fan-in modules computed via Python/JS local import graphs. Computes truthful `content_analysis_coverage_pct` and `tracked_file_coverage_pct` (`bounded_context_truncated=True` whenever inspectable files remain uninspected).

---

## 3. Real Technical Audit & Ecosystem Checks

Implemented in [`orchestration/audit/checks.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/orchestration/audit/checks.py) and invoked via `TestingAgent.run_audit_checks`.

- **Python:** Bytecode syntax (`python -m compileall -q .`), `pytest -v --tb=short` (with `unittest discover` fallback if `pytest` is absent and `BLOCKED` if missing external dependencies prevent test collection), `ruff` lint, `mypy` typechecking, and Python AST / local-import checks.
- **Node / TypeScript:** `npm test` / `node --test`, `node --check` syntax checks on `.js`/`.mjs`/`.cjs`, `tsc --noEmit` when `tsconfig.json` is present, and `npm run lint`.
- **Static & Structural Checks:** Deterministic SAST rules (hardcoded credentials, private keys, `shell=True`, `os.system`/`os.popen`, `eval`/`exec`, `pickle.load`, `yaml.load` without `SafeLoader`, `verify=False`, SQL interpolation, `dangerouslySetInnerHTML`), JSON/TOML/YAML syntax & manifest validation, OpenAPI validation, lockfile presence checks, and SQL/Alembic migration revision/syntax checks.
- **No False Passes or Wrong Runners:** Python checks run only when Python files/manifests exist; Node checks run only when JS/TS files/manifests exist. Missing external dependencies under `SANDBOX_ALLOW_NETWORK=False` mark checks **`BLOCKED`**; zero discovered tests mark suites **`NOT_TESTED`** (never **`PASSED`**).

---

## 4. Root-Cause Grouping, Repair Loop & Clean Repository Rule

Implemented in [`orchestration/audit/analyzer.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/orchestration/audit/analyzer.py) and [`orchestration/audit/runner.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/orchestration/audit/runner.py).

- **Root-Cause Correlation:** Maps failing tests via tracebacks and import-graph call sites back to underlying source modules, grouping related symptoms into deduplicated `RootCause` records (`Critical`, `High`, `Medium`, `Low`, `Informational`) and separating `confirmed_defect`, `potential_risk`, `code_quality_recommendation`, and `unverified_suspicion`.
- **Approval & Security Gates:** High/Critical repairs or sensitive auth/security/config paths enforce workspace approval policies (`WAITING_FOR_PLAN_APPROVAL` before repair; `WAITING_FOR_APPROVAL` before PR/commit when required). `SecurityAgent.check_security_gate_weakening` blocks any diff that removes or weakens auth/RBAC/webhook/CSRF/TLS checks.
- **Verification Loop:** Records `baseline_audit` verification evidence, executes `CodingAgent` (OpenHands runtime in E2B with bounded `ModelGatewayCoderRuntime` quota failover), invokes `RepairAgent` if regression failures remain, re-runs post-repair security & peer review (`ReviewAgent`), and opens a PR only when justified diffs pass all gates.
- **Clean Repository Guarantee:** When `0` confirmed defects exist within the audited scope, AegisCode emits `"NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE."`, documents scope/coverage/untested limitations, never claims `"Your entire application is guaranteed to be bug-free."`, and creates zero commits or empty PRs.

---

## 5. Persistent Data Model & Authenticated API

### MongoDB Audit Collections (all `organization_id`-scoped & indexed)
- `repository_audits` (`RepositoryAudit`)
- `repository_audit_files` (`RepositoryAuditFile`)
- `audit_findings` (`AuditFinding`)
- `audit_root_causes` (`RootCause`)
- `audit_repair_plans` (`RepairPlan`)
- `audit_repair_executions` (`RepairExecution`)
- `audit_verification_results` (`VerificationResult`)
- `audit_summaries` (`AuditSummary`)

### API Endpoints ([`services/api/routes/audits.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/services/api/routes/audits.py))
- `POST /api/audits` — Launch audit task (supports `audit_mode`, `scope`, `branch`, `idempotency_key`; enforces membership, non-`VIEWER` RBAC, rate limits, and task creation caps).
- `GET /api/audits` — List organization-scoped audits.
- `GET /api/audits/{audit_id}` — Fetch full audit state, task telemetry, summary, root causes, repair plan/executions, before/after verifications, and approvals.
- `GET /api/audits/{audit_id}/files` — Paginated (`skip`, `limit`, `status`, `category`) file inventory.
- `GET /api/audits/{audit_id}/findings` — Filtered (`severity`, `nature`, `category`, `root_cause_id`) findings.
- `GET /api/audits/{audit_id}/report` — Downloadable Markdown (`format=markdown`) or JSON audit report.
- `POST /api/audits/{audit_id}/cancel` — Cancel active audit & sync task/audit state.

---

## 6. Known Limitations & Verified Test Evidence (`2026-12-21`)

- **Network-Isolated Sandboxes:** With `SANDBOX_ALLOW_NETWORK=False`, unvendored third-party packages not pre-installed in `aegiscode-sandbox-v1` cannot be installed at runtime; affected checks are reported transparently as `BLOCKED`.
- **Groq Free-Tier 8K TPM Ceiling:** Groq `openai/gpt-oss-20b` enforces an 8,000 TPM request limit on free/on-demand tier; oversized (`HTTP 413` / `429 "request too large"`) prompts immediately fail over to Gemini (`gemini-3.1-flash-lite-preview`), which succeeded cleanly inside OpenHands SDK `1.71.1` on real E2B tests.
- **GitHub REST Scope Here:** No live `github.com` CLI session or operator disposable remote repo was present (`gh auth` unauthenticated); commit/branch/PR behavior was verified against a live loopback GitHub REST HTTP server and mocked `GitHubAppClient` tests rather than external `github.com`.

### Fresh Verification Summary (Run After Final Code & UI Edits)
- **Lint / Typing / Bytecode:** `ruff check` (`0` errors), `mypy --ignore-missing-imports` (`0` errors across `102` source files), `compileall` (`0`).
- **Full Backend Suite (`pytest tests/unit tests/integration tests/e2e -v --tb=short`):** **`67/67 passed`** in `212.71s` (`tests/unit/test_repo_audit.py`: `6/6`; `tests/integration/test_repo_audit_scenarios.py` covering Scenarios A–K: `4/4`; plus `REM-01`..`08` & security regression coverage).
- **Live E2B + OpenHands/Gemini + Loopback GitHub REST Verification (Prior `2026-12-17..18` E2B run):** Passed against template `aegiscode-sandbox-v1` (`allow_network=False`) for clean polyglot Python+Node repo, grouped bug `pricing/tax.py` repair, unavailable dependencies (`BLOCKED`), and loopback PR `#101`.
- **Frontend (`apps/web`):** `npx tsc --noEmit` (`0`), `npm run lint` (`0` warnings/errors), `npm run build` (`16/16` routes), and Chromium Playwright QA (`2026-12-21`) across `390px`, `768px`, `1024px`, and `1440px` (`0` horizontal overflows across all 14 routes + deployed Vercel `/` & `/login`, `0` pageErrors, `navOverlapDetected=false`, `supervisorCardCount=1`).
