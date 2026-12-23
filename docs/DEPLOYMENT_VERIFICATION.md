# AegisCode — Deployment Verification & Cutover Runbook

**Verification Date:** 2026-12-21

**Audited Source Version:** `2.0.0` (`VERSION=2.0.0`, `apps/web/package.json=2.0.0`, `package.json=2.0.0`) on branch `main` (base commit `HEAD` `5855cf50662dbe4c22e5337400bad891840f05e5`, remediated local tree + Full Repository Health Audit uncommitted pending review & push)

**Target Deployments:**
- Frontend (`Vercel`): `https://aegis-code-tau.vercel.app/`
- Backend API (`Render` Web Service): `https://aegiscode-backend-dvt0.onrender.com`
- Background Worker (`Render` Worker Service): `aegiscode-worker` (defined in [`render.yaml`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/render.yaml))

---

## 1. Live Cloud Probe Comparison (`2026-12-17T11:29–11:30Z`)

Re-executed directly against live production URLs via `probe_cloud_deployments.py` (`task-792`) and follow-up `/` + `/health` check:

| Check / Endpoint | Live Cloud Observed (`2026-12-17`) | Expected (`v2.0.0+` Local Source) | Cloud Status |
| :--- | :--- | :--- | :--- |
| **`GET /` & `GET /health`** | `200 OK`, `"version": "0.1.0"`, `"AegisCode Enterprise Engine API"` | `200 OK`, `"version": "2.0.0"`, `"git_sha": "<deployed-sha>"` | **FAIL (Stale `v0.1.0`)** |
| **`GET /ready`** | `200 OK` (`database: connected`, `sandbox_provider: E2BSandboxProvider`, `docker_available: false`) | `200 OK` (`version: "2.0.0"`, `coder_runtime: "openhands"`, `sandbox.provider: "e2b"`) | **STALE SCHEMA** |
| **`GET /api/metrics` (unauth)** | `200 OK` (exposes `total_tasks: 134`, `tokens_consumed: 1376899`) | `401 Unauthorized` | **FAIL (Live Security Exposure)** |
| **`GET /api/agents` (unauth)** | `200 OK` (serves `6` legacy hardcoded entries) | `401 Unauthorized` | **FAIL (Live Fake Data)** |
| **`OPTIONS /api/metrics` (`Origin: https://evil-attacker.example`)** | `200 OK`, reflects `Access-Control-Allow-Origin: https://evil-attacker.example` + `Allow-Credentials: true` | `400 Bad Request`, `Access-Control-Allow-Origin` omitted | **FAIL (Live CORS Vulnerability)** |
| **Vercel Routes (`/signup`, `/onboarding`)** | **`404`** (redirecting `/login?redirect=...`); **`3` React `#418` pageErrors** | `200 OK` on `/signup`, client redirect on protected routes, `0` `#418` errors | **FAIL (Stale `v0.1.0`)** |
| **Vercel API Origin (`apiOriginsContacted`)** | Calls `https://aegiscode-backend-dvt0.onrender.com` | Matches `NEXT_PUBLIC_API_URL=https://aegiscode-backend-dvt0.onrender.com` | **MATCHES HOSTNAME** |

---

## 2. Deployment Manifest, Infrastructure & CI Audit

| Artifact | Status | Verified Configuration |
| :--- | :--- | :--- |
| **[`render.yaml`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/render.yaml)** | **VERIFIED** | Defines `aegiscode-api` (`uvicorn services.api.main:app --host 0.0.0.0 --port $PORT --workers 2`, `RUN_EMBEDDED_WORKER="false"`, `E2B_TEMPLATE=aegiscode-sandbox-v1`, `MAX_CRASH_RECOVERIES="3"`, `CODER_RUNTIME_TIMEOUT="300"`) and separate `aegiscode-worker` (`python -m services.worker.main`). Secret/cluster keys marked `sync: false`. |
| **[`apps/web/vercel.json`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/apps/web/vercel.json)** | **VERIFIED** | Next.js framework build (`npm run build`, `.next`) + security headers (`X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`). Root Directory must remain `apps/web` in Vercel Dashboard. |
| **[`.github/workflows/ci.yml`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/.github/workflows/ci.yml)** | **VERIFIED (`BUG-16` fixed)** | Runs `ruff check` + `pytest tests/unit tests/integration tests/e2e -v` with dedicated `mongo:7` service container, `MONGODB_URI`, `MONGODB_DATABASE=aegiscode_test`, `PYTHONPATH="."`, plus frontend `tsc`/`lint`/`build`. Validated with `yaml.safe_load`. |
| **[`.env.production.template`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/.env.production.template)** | **VERIFIED** | Lists all API/worker & Vercel variables cleanly; notes optional GitHub App & Google OAuth fields can remain blank for PAT-only + password auth. |
| **Custom E2B Template** | **PUBLISHED & VERIFIED** | Template **`aegiscode-sandbox-v1`** (`template_id=gyqshuhvrr6d4shq1bb0`, `build_id=271cb253-bfe9-4dd0-9e2c-77e36aba8c9a`): Python `3.11.6`, `pytest 8.3.5`, `ruff 0.9.6`, `mypy 1.15.0`, Node `v20.9.0`, `tsc 5.7.3`, `ripgrep 13.0.0`, `git 2.39.5`. Verified with real Python & Node test suites under `allow_network=False`. |

---

## 3. Production Environment Variable Matrix (Operator Checklist — Names Only)

- **Render `aegiscode-api` & `aegiscode-worker` (identical values for shared secrets):**
  - `ENVIRONMENT=production`
  - `RUN_EMBEDDED_WORKER=false`
  - `SECRET_KEY`, `JWT_SECRET_KEY` (static 32+ char URL-safe secrets, never generated per-process)
  - `ENCRYPTION_KEY` (static Fernet key; if migrating older encrypted PATs derived before cutover, set `ENCRYPTION_KEY_PREVIOUS` until re-encrypted)
  - `MONGODB_URI`, `MONGODB_DATABASE=aegiscode`
  - `MODEL_PROVIDER=groq`, `MODEL_NAME=openai/gpt-oss-20b`, `MODEL_API_KEY` (note: check Groq RPD quota tier!)
  - `MODEL_FALLBACK_PROVIDER=gemini`, `MODEL_FALLBACK_NAME=gemini-3.1-flash-lite-preview`, `MODEL_FALLBACK_API_KEY`
  - `CODER_RUNTIME=openhands`, `CODER_RUNTIME_TIMEOUT=300`, `SANDBOX_PROVIDER=e2b`, `E2B_API_KEY`, `E2B_TEMPLATE=aegiscode-sandbox-v1`, `SANDBOX_ALLOW_NETWORK=false`, `MAX_CRASH_RECOVERIES=3`
  - `FRONTEND_URL=https://aegis-code-tau.vercel.app`, `BACKEND_URL=https://aegiscode-backend-dvt0.onrender.com`, `ALLOWED_ORIGINS=["https://aegis-code-tau.vercel.app"]`
  - Optional: `GOOGLE_CLIENT_ID` & `GOOGLE_CLIENT_SECRET` (leave blank to cleanly disable Google Sign-In; if set, add `https://aegis-code-tau.vercel.app` and `http://localhost:3000` in Google Cloud Console Authorized JavaScript Origins). Do **NOT** require `GITHUB_APP_ID` for PAT mode.
- **Vercel (`apps/web` Root Directory):**
  - `NEXT_PUBLIC_API_URL=https://aegiscode-backend-dvt0.onrender.com`
  - Optional: `NEXT_PUBLIC_GOOGLE_CLIENT_ID` (leave unset unless `GOOGLE_CLIENT_ID` + authorized origins are configured).

---

## 4. Production Cutover, Database Migration & Rollback Runbook

1. **Pre-Cutover Atlas Backup:** Verify MongoDB Atlas automated snapshot exists for production database `aegiscode` (`19` collections, `134` tasks, `3122` legacy `task_events` untouched by this audit).
2. **Additive Non-Destructive Database Migration:** Run locally or via Render one-off shell pointing `MONGODB_DATABASE=aegiscode` (only after verifying exact cluster, backup snapshot, and `ENCRYPTION_KEY` / `ENCRYPTION_KEY_PREVIOUS` compatibility):
   ```bash
   python -m scripts.migrate_db
   ```
   Backfills `recovery_count: 0`, `pending_recovery: false`, `failure_reason: null`, and `task_type: "engineering_task"` on legacy tasks (`134`), backfills `organization_id` onto legacy `task_events` (`3122`), re-encrypts any fallback-encrypted `github_installations` PATs safely, and ensures tenant/recovery/audit indexes across all `27` collections (including `repository_audits`, `repository_audit_files`, `audit_findings`, `audit_root_causes`, `audit_repair_plans`, `audit_repair_executions`, `audit_verification_results`, `audit_summaries`).
3. **Commit & Push Audited Source:** Verify `.env` still has `ENVIRONMENT=development` locally, ensure `.env`, `apps/web/.env.local`, `.aegiscode_backup/`, `scratch/`, and `workspaces/` are NOT committed, commit `v2.0.0+` changes on `main` after operator review, push to GitHub, and verify GitHub Actions CI passes cleanly (`67/67` backend tests + Next.js build).
4. **Deploy Render (`aegiscode-api` + `aegiscode-worker`) & Vercel (`apps/web`):** Apply environment variables, trigger fresh deploys on both Render services and Vercel (preserving existing URLs `aegis-code-tau.vercel.app` and `aegiscode-backend-dvt0.onrender.com`), wait for live builds to report the exact pushed Git commit SHA.
5. **Post-Cutover Live Security & Functional Acceptance:**
   - Confirm `GET /health` & `GET /ready` report `version: "2.0.0"` and matching `git_sha`.
   - Confirm unauthenticated `/api/metrics` and `/api/agents` return `401`, untrusted CORS origin rejected.
   - Run Playwright against `https://aegis-code-tau.vercel.app/` (`/login`, `/signup`, `/onboarding`, `/dashboard`, `/tasks`, etc.).
   - Execute live `REM-02` disposable `github.com` private repository PR test + inspect live Render worker logs (`REM-04`) -> disconnect & revoke test PAT.
6. **Rollback Procedure:** If cutover regresses cleanly before DB writes: revert `main` / redeploy previous verified release tag on Render & Vercel while keeping Atlas snapshot restore available. **Do NOT roll back to insecure `v0.1.0` commit `5855cf5`** without firewall/auth restriction (open `/api/metrics` & wildcard CORS exposure). Keep `ENCRYPTION_KEY_PREVIOUS` intact whenever rolling keys.
