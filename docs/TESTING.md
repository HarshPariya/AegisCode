# AegisCode — Testing & Quality Verification Guide

**Updated:** 2026-12-21

---

## 1. Automated Backend Lint, Typecheck & Compilation

```powershell
python -m ruff check agents/ database/ integrations/ orchestration/ packages/ runtimes/ sandbox/ scripts/ services/ tests/
python -m mypy --ignore-missing-imports agents database integrations orchestration packages runtimes sandbox scripts services
python -m compileall -q agents database integrations orchestration packages runtimes sandbox scripts services
```

---

## 2. Backend Automated Test Suite (`aegiscode_test`)

[`tests/conftest.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/tests/conftest.py) automatically isolates test runs onto `ENVIRONMENT=test` and `MONGODB_DATABASE=aegiscode_test` (`TEST_MONGODB_DATABASE` override supported) so operational `aegiscode` records are never touched.

```powershell
python -m pytest tests/unit tests/integration tests/e2e -v --tb=short
```

Coverage across all test suites (**67 tests total**):
- **Unit Suites (`tests/unit/`):** Auth/JWT/RBAC (`test_auth.py`), MongoDB CRUD & tenant isolation (`test_database.py`), durable lease locking & crash recovery (`test_durable_worker.py`), GitHub unconfigured & HMAC webhook tests (`test_github.py`), security/SSRF/path-traversal/MCP/state-machine/OAuth/LLM failover (`test_security_and_policy.py`), Full Repository Health Audit inventory/checks/root-cause grouping/secret redaction/E2B stdout (`test_repo_audit.py`), and `REM-01`..`REM-08` + startup fail-closed + archive traversal/symlink + runtime override propagation (`test_rem_fixes.py`).
- **Integration Suites (`tests/integration/`):** Health/readiness/RBAC/audit regressions (`test_api.py`), multi-org `X-Organization-Id`/PAT lifecycle/shutdown recovery/JWT expiry/GitHub state forgery (`test_rem_api_and_workflow.py`), Full Repository Health Audit Scenarios A–K (`test_repo_audit_scenarios.py`), and conditional workflow routing, repair loops, approvals, cancellation, and no-change completion (`test_workflow.py`).
- **E2E API + Worker + Sandbox Suite (`tests/e2e/`):** Full lifecycle verification from signup -> task creation -> worker claim -> approval pause/resume -> PR persistence (`test_full_system.py`).

---

## 3. Frontend TypeScript, Lint, Production Build & Browser QA

```powershell
Push-Location apps\web
npx tsc --noEmit
npm run lint
npm run build
Pop-Location
```

Playwright headless Chromium QA verifies all 14 routes (`/`, `/login`, `/signup`, `/onboarding`, `/dashboard`, `/repositories`, `/tasks`, `/tasks/new`, `/tasks/[id]`, `/approvals`, `/pull-requests`, `/history`, `/agents`, `/settings`) across `390px`, `768px`, `1024px`, and `1440px` viewports (`scrollWidth <= innerWidth`, zero unhandled page errors, interactive auth/repo-error/audit/diff/report/approval flows).

---

## 4. Database Migration Verification (Non-Destructive)

Always verify cluster backup and `ENCRYPTION_KEY` / `ENCRYPTION_KEY_PREVIOUS` before executing against any environment:

```powershell
python -m scripts.migrate_db --reencrypt-tokens
```
