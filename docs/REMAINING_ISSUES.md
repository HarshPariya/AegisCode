# AegisCode — Remaining Issues, Operator Actions & Release Gates

**Updated:** 2026-12-21 (Final Pre-Deploy Audit, Security & Typing Fixes, and Browser Re-Verification)

**Overall Release Status:** **`BLOCKED`** (solely due to unexecuted live cloud cutover `REM-01`/`03`/`04` and unexecuted live `github.com` disposable-repo PR test `REM-02`, both awaiting operator approval and cloud/GitHub credentials).

---

## 1. Mandatory Production Blockers (Requiring Operator Action)

### 1. `REM-01` [CRITICAL BLOCKER] — Deploy Audited `v2.0.0+` Release to Render & Vercel
- **Why Unfinished:** GitHub push credentials and Render/Vercel dashboard logins are unavailable from this local sandbox (`gh` logged out, `vercel` logged out, `render` CLI absent), and operator approval is required before pushing to `main`, running production DB migrations, or deploying. Re-probed on `2026-12-21`: live `https://aegiscode-backend-dvt0.onrender.com` still serves insecure `v0.1.0` (`GET /api/metrics` `200`, `GET /api/agents` `200`, `OPTIONS /api/metrics` reflects `ACAO=https://evil-probe.example` with `ACAC=true`).
- **Blocks Production?** **Yes** — live `v0.1.0` leaks `/api/metrics`, serves fake `/api/agents`, reflects untrusted CORS origins with credentials, and lacks `/signup` & `/onboarding`.
- **Exact Operator Action:**
  1. Stage & commit the audited `v2.0.0+` changes on `main` (confirming `.gitignore` excludes `.env`, `.env.local`, `.aegiscode_backup/`, `scratch/`, `workspaces/`).
  2. Push `main` to `origin` and confirm `.github/workflows/ci.yml` passes.
  3. Trigger deployment of **`aegiscode-api`** (Web Service) and **`aegiscode-worker`** (Background Worker) from [`render.yaml`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/render.yaml), and trigger fresh Vercel production build with Root Directory **`apps/web`**. (Alternatively suspend/restrict the stale `v0.1.0` Render service immediately until cutover completes.)
- **How to Verify:** `GET /health` and `GET /ready` return `version: "2.0.0"` and the exact pushed `git_sha`; `GET /api/metrics` and `GET /api/agents` return `401` unauthenticated; untrusted CORS origin is rejected; Playwright against `https://aegis-code-tau.vercel.app/` renders `/signup`, `/onboarding`, `/dashboard`, `/agents`, `/settings` with `0` console/page/hydration errors.

### 2. `REM-02` [CRITICAL BLOCKER] — Live `github.com` Disposable Repository + Fine-Grained PAT PR Gate
- **Why Unfinished:** No disposable private GitHub.com repository or user-owned fine-grained PAT was provided in this environment. Loopback REST PR delivery and invalid-PAT `401->400` rejection were verified, which cannot replace live `github.com` acceptance.
- **Blocks Production?** **Yes** — mandatory production release gate (`REM-02` & Phase 11).
- **Exact Operator Action & Where:**
  1. Create a disposable private repository on `github.com` (never use `HarshPariya/AegisCode`).
  2. Generate a GitHub Fine-Grained PAT scoped strictly to that disposable repository with minimum permissions:
     - **`Contents: Read and write`**
     - **`Pull requests: Read and write`**
     - **`Metadata: Read-only`**
  3. After `REM-01` & `REM-03` deploy, sign in at `https://aegis-code-tau.vercel.app/`, open **`/onboarding`** (or **`/repositories`**), paste the fine-grained PAT into the PAT connection form, verify real repository discovery, create a small coding task, approve if prompted, inspect the real `github.com` Pull Request + branch + commit SHA, then click Disconnect on `/repositories` and revoke the PAT in GitHub Developer Settings.
- **How to Verify:** Confirm real GitHub branch & open Pull Request URL on `github.com`, matching commit SHA in `/tasks/[id]`, and confirm subsequent GitHub sync/tasks fail cleanly with a `400` diagnostic after PAT disconnection/revocation. Do not merge the test PR.

### 3. `REM-03` [CRITICAL BLOCKER — CLOUD ENV & MIGRATION] — Configure Persistent Cloud Secrets, Google OAuth Origins & Production DB Migration
- **Why Unfinished:** Render and Vercel environment dashboards and MongoDB Atlas backup console are external to local CLI access. Local `.env` & `apps/web/.env.local` are configured safely for dev/test (`GOOGLE_CLIENT_ID` cleared locally because `193411691654-...` returned `403 origin not allowed` on `http://localhost:3000` and `GOOGLE_CLIENT_SECRET` was blank).
- **Blocks Production?** **Yes** — ephemeral fallback secrets would break JWT sessions and encrypted PATs across Render worker/API instances, and production `aegiscode` still holds `134` legacy tasks & `3122` `task_events` without `organization_id`.
- **Exact Operator Action & Where:**
  1. **MongoDB Atlas (`aegiscode`):** Verify backup snapshot availability, then run additive migration `MONGODB_DATABASE=aegiscode python -m scripts.migrate_db`.
  2. **Render Dashboard (`aegiscode-api` AND `aegiscode-worker` identical crypto keys):** Set `ENVIRONMENT=production`, `RUN_EMBEDDED_WORKER=false`, static `SECRET_KEY`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY` (plus `ENCRYPTION_KEY_PREVIOUS` if prior encrypted PATs exist), `MONGODB_URI`, `MONGODB_DATABASE=aegiscode`, `MODEL_API_KEY`, `MODEL_FALLBACK_API_KEY`, `E2B_API_KEY`, `E2B_TEMPLATE=aegiscode-sandbox-v1`, `MAX_CRASH_RECOVERIES=3`, `CODER_RUNTIME=openhands`, `CODER_RUNTIME_TIMEOUT=300`, `FRONTEND_URL=https://aegis-code-tau.vercel.app`, `BACKEND_URL=https://aegiscode-backend-dvt0.onrender.com`, `ALLOWED_ORIGINS=["https://aegis-code-tau.vercel.app"]`. Keep `GITHUB_APP_ID` blank unless enabling App mode; keep `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` blank unless configuring authorized origins below.
  3. **Vercel Dashboard (`apps/web` Project Settings):** Set `NEXT_PUBLIC_API_URL=https://aegiscode-backend-dvt0.onrender.com` and clear `NEXT_PUBLIC_GOOGLE_CLIENT_ID` unless Google OAuth is active.
  4. *(Optional — only if re-enabling Google Sign-In)* **Google Cloud Console -> APIs & Services -> Credentials:** Add exact Authorized JavaScript Origins (`https://aegis-code-tau.vercel.app` and `http://localhost:3000` if dev SSO desired) and set both `GOOGLE_CLIENT_ID` + `GOOGLE_CLIENT_SECRET` on Render and `NEXT_PUBLIC_GOOGLE_CLIENT_ID` on Vercel.
- **How to Verify:** `/ready` reports healthy database/runtime/E2B status; `python -m scripts.migrate_db` prints `0` missing-org events; login tokens & stored PATs survive Render restarts.

### 4. `REM-04` [CRITICAL BLOCKER — CLOUD VERIFICATION] — Inspect Live Render Worker Logs & Recovery Behavior
- **Why Unfinished:** Render background worker (`aegiscode-worker`) is not yet deployed on Render (`REM-01`). Local/Atlas worker endurance (`5`-worker / concurrent contention, stale lease reclaim, `recovery_count` exhaustion -> `FAILED`, `SIGTERM` recovery, DB disconnect recovery) passed in isolated `aegiscode_audit_test`.
- **Blocks Production?** **Yes** — live deployed worker execution must be confirmed before release sign-off.
- **Exact Operator Action & Where:** In Render Dashboard -> **`aegiscode-worker`** -> Logs, monitor startup after `REM-01` deploy (`Starting DurableWorker`, `e2b` template `aegiscode-sandbox-v1`, polling `MONGODB_DATABASE=aegiscode`), trigger one disposable task on the disposable test repo, verify heartbeats and single-worker claim, and test one safe non-disruptive staging task interruption if validating live Render crash recovery.
- **How to Verify:** Live Render worker logs confirm matching release SHA, zero duplicate task claims, clean heartbeat updates, and completed task telemetry in MongoDB Atlas.

---

## 2. Non-Blocking Operational Improvement

- **Groq Tier Daily & TPM Quotas (`openai/gpt-oss-20b` `100` RPD / `8,000` TPM):** During intensive verification, the configured test `MODEL_API_KEY` hit Groq's `100` RPD daily tier limit and `8,000` TPM per-request ceiling (`HTTP 413` / `429 "request too large"` in OpenHands loops). `BUG-12` + `AUDIT-03` updated `ModelGateway` so both RPD `429` and oversized `413`/`429` payloads fail over immediately (`<1s`) to Gemini (`gemini-3.1-flash-lite-preview`), which succeeded cleanly inside OpenHands SDK `1.71.1` on E2B. **Recommendation:** Upgrade Groq tier / rotate quota-backed `MODEL_API_KEY` on Render before onboarding beta traffic.

---

## 3. Remediated & Verified Locally (`2026-12-17` — No Longer Blocking Codebase)

- **`REM-05`:** Workspace `/agents` overrides (`provider`, `model`, `temperature`, `max_tokens`, `timeout`, optional agent toggling) enforced in `AegisWorkflowRunner`, mandatory gates (`supervisor`, `coder`, `security`, `reviewer`) locked, `effective_agent_configs` persisted & visible in `/tasks/[id]` -> **VERIFIED**.
- **`REM-06`:** Independent `Task.recovery_count`, `MAX_CRASH_RECOVERIES`, PR/commit idempotency, and graceful cancellation recovery (`pending_recovery=True`) -> **VERIFIED ON ATLAS**.
- **`REM-07`:** Custom E2B template `aegiscode-sandbox-v1` (`gyqshuhvrr6d4shq1bb0`) with `pytest`, `ruff`, `mypy`, Node 20, `tsc`, zero-test rejection -> **VERIFIED ON LIVE E2B**.
- **`REM-08`:** Multi-org workspace switcher, strict `X-Organization-Id` membership enforcement (`403` + `BUG-14` cross-user stale-org recovery), `TaskEvent.organization_id`, SSE `?org_id=`, tenant indexes -> **VERIFIED**.
- **`2026-12-21` Pre-Deploy Audit & Hardening Delta:** Enforced fail-closed production startup checks (`Settings.validate_production_startup()` in `services/api/main.py` & `services/worker/main.py` + strict `/ready` `config_health`), fixed early-cancellation `AgentTaskState.workspace_id` crash bug, hardened zipball path traversal & symlink blocking, protected-branch enforcement (`main`/`master`/`production`/`prod`), signed `state` & cross-org hijack checks on `/api/github/installations/register`, refined sandbox path/command filter (`tests/env/...`), eliminated all `64` `mypy` errors (`0` issues across `102` source files), fixed `Navigation.tsx` workspace-pill clipping & duplicate `Supervisor`/`Repair` stepper cards, and verified `67/67` backend pytest tests (`212.71s`), `ruff` `0`, `compileall` `0`, Next.js `tsc`/`lint`/`16/16` build, and 14-route/4-viewport Chromium Playwright QA.
