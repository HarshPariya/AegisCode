# AegisCode — Production Deployment Guide

**Updated:** 2026-12-23

AegisCode is structured for decoupled production deployment across **Vercel** (Next.js frontend), **Render** (FastAPI API + separate Durable Worker), **MongoDB Atlas** (database), and **E2B** (isolated remote code sandboxes).

---

## 1. Service Topology

- **Frontend (`apps/web`):** Next.js 15 App Router deployed to Vercel (see [`apps/web/vercel.json`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/apps/web/vercel.json)).
- **Control Plane API (`aegiscode-api`):** Render Web Service (`uvicorn services.api.main:app --host 0.0.0.0 --port $PORT --workers 2`, `RUN_EMBEDDED_WORKER=false`) defined in [`render.yaml`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/render.yaml).
- **Durable Worker (`aegiscode-worker`):** Separate Render Background Worker (`python -m services.worker.main`) polling MongoDB via atomic `find_one_and_update` leases with 5s heartbeats and bounded `MAX_CRASH_RECOVERIES`.

Both API and Worker execute `Settings.validate_production_startup()` on boot when `ENVIRONMENT=production` and fail closed immediately if mandatory secrets, non-localhost HTTPS URLs, Atlas `MONGODB_URI`, E2B credentials, or `MODEL_API_KEY` are missing.

---

## 2. Database Setup (MongoDB Atlas)

1. Provision a MongoDB Atlas cluster with TLS and IP/network access configured for Render egress.
2. Set `MONGODB_URI` (`mongodb+srv://...`) and `MONGODB_DATABASE=aegiscode` on **both** `aegiscode-api` and `aegiscode-worker` (never use `localhost` in production).
3. Startup runs `ensure_indexes()` automatically across all 27 collections.
4. For upgrading legacy data cleanly, take a cluster backup snapshot first and run:
   ```powershell
   python -m scripts.migrate_db --reencrypt-tokens
   ```

---

## 3. Sandbox Isolation (E2B)

1. Configure `SANDBOX_PROVIDER=e2b`, valid `E2B_API_KEY`, `E2B_TEMPLATE=aegiscode-sandbox-v1`, and keep `SANDBOX_ALLOW_NETWORK=false`.
2. Custom template `aegiscode-sandbox-v1` is defined in [`sandbox/remote/build_template.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/sandbox/remote/build_template.py) with pinned `pytest==8.3.5`, `ruff==0.9.6`, `mypy==1.15.0`, Node, and `typescript@5.7.3`.
3. Production fails closed (`SecurityBlockError` / startup error) if `SANDBOX_PROVIDER` is not `"e2b"` or `E2B_API_KEY` is missing.

---

## 4. Production Secrets & Origin Checklist

Generate strong persistent keys before deploying (never commit `.env` or `.env.production`):
- `SECRET_KEY`: `python -c "import secrets; print(secrets.token_urlsafe(48))"`
- `JWT_SECRET_KEY`: `python -c "import secrets; print(secrets.token_urlsafe(48))"`
- `ENCRYPTION_KEY`: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`

Configure the exact variables below in cloud secret managers (see full matrix in [`docs/ENVIRONMENT_AUDIT.md`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/docs/ENVIRONMENT_AUDIT.md)):
- **Shared API + Worker:** `ENVIRONMENT=production`, `SECRET_KEY`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY` (plus `ENCRYPTION_KEY_PREVIOUS` if rotating prior keys), `MONGODB_URI`, `MONGODB_DATABASE=aegiscode`, `MODEL_PROVIDER`, `MODEL_NAME`, `MODEL_API_KEY`, `MODEL_FALLBACK_PROVIDER`, `MODEL_FALLBACK_NAME`, `MODEL_FALLBACK_API_KEY`, `CODER_RUNTIME=openhands`, `CODER_RUNTIME_TIMEOUT=300`, `SANDBOX_PROVIDER=e2b`, `E2B_API_KEY`, `E2B_TEMPLATE=aegiscode-sandbox-v1`, `SANDBOX_ALLOW_NETWORK=false`, `MAX_REPAIR_ATTEMPTS=3`, `MAX_CRASH_RECOVERIES=3`.
- **Render API Additional:** `BACKEND_URL` (`https://...`), `FRONTEND_URL` (`https://...`), `ALLOWED_ORIGINS` (exact origin list, never `*` or `localhost`), `RUN_EMBEDDED_WORKER=false`, plus GitHub App / Webhook / Google OAuth secrets if enabled.
- **Vercel Frontend (`apps/web` Root Directory):** `NEXT_PUBLIC_API_URL=https://aegiscode-backend-dvt0.onrender.com`, optional `NEXT_PUBLIC_GOOGLE_CLIENT_ID` (public only — never put `SECRET_KEY`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, or `MONGODB_URI` into Vercel env vars).

---

## 5. Verification Steps Post-Deploy

1. Confirm `GET <BACKEND_URL>/health` returns `200 OK` with `"version": "2.0.0"` and the deployed `git_sha`.
2. Confirm `GET <BACKEND_URL>/ready` returns `200 OK` with `"database.connected": true`, `"sandbox.ready": true`, and `"config_health.healthy": true`.
3. Confirm unauthenticated `GET <BACKEND_URL>/api/metrics` and `GET <BACKEND_URL>/api/agents` return `401 Unauthorized`, and untrusted `OPTIONS` preflight omits `Access-Control-Allow-Origin`.
4. Inspect Render `aegiscode-api` and `aegiscode-worker` logs to verify clean startup without secret leaks.
5. Run the live disposable-repository PAT test (`REM-02`) and full Repository Health Audit verification through the deployed Vercel UI.
