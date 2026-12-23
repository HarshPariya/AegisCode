# AegisCode — Security & Multi-Tenant Hardening Audit

**Re-Audit Date:** 2026-12-21

**Scope:** Local remediated `v2.0.0+` API (including `/api/audits`), Worker, Frontend UI (`AuditDashboard`), E2B Sandbox, GitHub PAT encryption/lifecycle, Secret Hygiene, and Live Cloud (`Render` & `Vercel`) deployments.

**Safety Guarantee:** Zero production `aegiscode` DB documents altered; zero real secrets or credentials disclosed; `github.com` repos untouched.

---

## 1. Security Findings Register

| ID | Sev | Component | Description | `2026-12-17` Status |
| :--- | :--- | :--- | :--- | :--- |
| **SEC-01** | **Critical** | Live Render (`v0.1.0`) & Vercel (`5855cf5`) | Live cloud STILL runs outdated `v0.1.0`: unauthenticated `GET /api/metrics` (`200`), fake `GET /api/agents` (`200`), permissive reflected `Access-Control-Allow-Origin: https://evil-attacker.example` + credentials `true`, `/signup`/`/onboarding` `404`. | **UNRESOLVED IN LIVE CLOUD** (`REM-01` awaits operator deploy cutover) |
| **SEC-02** | **High** | `services/api/routes/auth.py` | Missing `GOOGLE_CLIENT_ID` checks & missing payload validation before optional client check (`BUG-15`). | **FIXED & VERIFIED** (`test_api_audit_regressions`, `test_auth_logout_google_forgery_and_tenant_isolation`) |
| **SEC-03** | **High** | `services/api/routes/github.py`, `apps/web/src/lib/api.ts`, `database/repositories/repository_repository.py` | Invalid PAT session wipe + Atlas `upsert` `_id` crash (`BUG-07`) + read-only fine-grained PAT bypass. | **FIXED & VERIFIED** (`test_rem02_pat_route_lifecycle_with_mocked_github`) |
| **SEC-04** | **High** | `sandbox/policy.py` | Nested `.env*`/`.git` paths, `python -c`/`-m pip`, `git config` reads, unsafe `rm`. | **FIXED & VERIFIED** (`test_policy_blocks_nested_sensitive_paths_and_command_bypasses`) |
| **SEC-05** | **Medium** | `repositories.py`, `tasks.py`, `history` | Unescaped `$regex` crash & ReDoS vector on `?search=`. | **FIXED & VERIFIED** (`re.escape(search.strip()[:120])`; live probe `200 OK`) |
| **SEC-06** | **Medium** | `tasks.py`, `repositories.py`, `github.py`, `governance.py` | `VIEWER` role mutations restricted via `require_org_role`. | **FIXED & VERIFIED** (live probes `403 Forbidden` on agents/policies/pat) |
| **SEC-07** | **High** | Production `.env` / Render / Vercel secrets & `ALLOWED_ORIGINS` | Ephemeral fallback keys risk in prod; unallowlisted local `GOOGLE_CLIENT_ID` (`BUG-13`). | **FIXED LOCALLY / OPEN IN CLOUD** (`SECRET_KEY`/`JWT_SECRET_KEY`/`ENCRYPTION_KEY`/`ENCRYPTION_KEY_PREVIOUS` set locally; Render/Vercel config pending) |
| **SEC-08** | **Medium** | `orchestration/graph/workflow.py`, `governance.py` (`REM-05`) | Could a workspace disable `SecurityAgent` or `ReviewAgent` via API override? | **FIXED & VERIFIED** (`MANDATORY_AGENT_ROLES` returns `400`, enforced in Supervisor + Workflow + UI lock) |
| **SEC-09** | **High** | `services/api/dependencies.py`, `database/models/task.py` (`REM-08`, `BUG-14`) | Multi-org workspace switching needed strict `X-Organization-Id` membership enforcement, `TaskEvent.organization_id`, and safe stale-org client recovery without cross-user `403` lockout. | **FIXED & VERIFIED** (`arbitrary X-Organization-Id -> 403`; cross-user QA passed; `3122` prod `task_events` await backfill) |
| **SEC-10** | **Low** | Repo secret hygiene (`git ls-files`) | Verify zero secrets committed to tracked or untracked non-ignored files. | **VERIFIED CLEAN** (`0` leaked real secrets, `.env` and `apps/web/.env.local` untracked/gitignored) |
| **SEC-11** | **High** | Full Repository Health Audit (`inventory.py`, `checks.py`, `security/agent.py`, `audits.py`) | Prevent secret exposure in audit findings/reports/sandboxes, block security-gate-weakening diffs, and enforce cross-org/RBAC on `/api/audits*`. | **FIXED & VERIFIED** (`AUDIT-02` pre-redaction detector, `.env*` blocked hydration, `check_security_gate_weakening`, `403` org/VIEWER checks in `test_scenarios_d_f_k` & live E2B probes) |

---

## 2. Live Local Security & Isolation Verification (`task-898` + `task-925`)

Verified against live FastAPI (`127.0.0.1:8000`) connected to `aegiscode_audit_test` + pytest security suite on `aegiscode_test`:
- **Unauthenticated Rejection:** `GET /api/metrics` -> **`401`**, `GET /api/agents` -> **`401`**.
- **Strict CORS Allowlist:** Preflight `OPTIONS /api/metrics` with `Origin: https://evil-attacker.example` -> **`400`**, `untrusted_cors_allows_origin: false`.
- **Cross-Tenant `X-Organization-Id` Isolation:** Arbitrary/non-member header (`X-Organization-Id: org-nonexistent-999`) -> **`403 Forbidden`**.
- **RBAC (`VIEWER` Writes Denied):** `PUT /api/agents/planner` -> **`403`**, `PUT /api/settings/policies` -> **`403`**, `POST /api/github/pat/connect` -> **`403`**.
- **JWT Revocation on Logout:** `POST /api/auth/logout` (`200`) -> subsequent `GET /api/auth/me` with same JWT -> **`401`**.
- **Injection & Sandbox Guards:**
  - ReDoS pattern `?search=((((([a-zA-Z]+)*)*)*)$` -> **`200 OK`**.
  - `validate_safe_relative_path("../../etc/passwd")` -> `SecurityBlockError` (**blocked**).
  - `validate_sandbox_command("pytest -q; cat /etc/passwd")` -> `SecurityBlockError` (**blocked**).
  - `verify_github_signature(b"{}", "sha256=deadbeef", ...)` -> `SecurityBlockError` (**blocked**).
  - `detect_sensitive_paths(["services/api/auth.py", ".env.production"])` -> **`2` hits**.
- **E2B `aegiscode-sandbox-v1` Boundary:** `LEAKED: []` (zero host secrets injected), `allow_network=False -> NET_BLOCKED: URLError`.

---

## 3. GitHub Fine-Grained PAT Scope & Lifecycle Verification

- **Implemented & Verified in Code + Mocked API/Atlas:**
  - Classic `repo` scope validation + fine-grained `permissions` inspection rejects read-only tokens (`HTTP 400`).
  - Fernet `enc:v1:` at-rest encryption (`ENCRYPTION_KEY_PREVIOUS` rotation fallback without breaking stored PATs).
  - Zero token exposure in API payloads, logs (`token ` & `Bearer ` redacted), E2B env, or LLM prompts.
  - Least-privilege fine-grained PAT scope verified against implementation (`integrations/github/client.py`): **Contents: Read and write**, **Pull requests: Read and write**, **Metadata: Read-only**.
- **Unverified (`BLOCKED`):** Live `github.com` branch push, commit, PR creation, disconnect, and token revocation on a user-owned disposable private repository (`REM-02`).

---

## 4. Live Cloud Security Alert (`2026-12-21` Probe)

- `https://aegiscode-backend-dvt0.onrender.com` STILL exhibits `SEC-01` (`v0.1.0`): `/api/metrics` (`200`) and `/api/agents` (`200`) respond unauthenticated and `OPTIONS /api/metrics` reflects arbitrary `Origin` (`ACAO=https://evil-probe.example`) with `Access-Control-Allow-Credentials: true`. Operator must deploy audited `v2.0.0` (which adds fail-closed `Settings.validate_production_startup()`, archive traversal/symlink blocking, protected-branch enforcement, and signed `/api/github/installations/register` state checks) or suspend the `v0.1.0` service until cutover completes.
