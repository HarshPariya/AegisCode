# AegisCode — Complete Environment Variable & Secret Configuration Audit (REM-03)

**Audit Date:** 2026-12-21

**Source Audited:** [`packages/config/settings.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/packages/config/settings.py), [`apps/web/next.config.js`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/apps/web/next.config.js), [`apps/web/src/lib/api.ts`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/apps/web/src/lib/api.ts), [`runtimes/openhands_runtime.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/runtimes/openhands_runtime.py), [`tests/conftest.py`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/tests/conftest.py), [`render.yaml`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/render.yaml), [`apps/web/vercel.json`](file:///c:/Users/harsh/Desktop/Codage-tasks/AegisCode/apps/web/vercel.json)

---

## 1. Fail-Closed Production Validation Behavior

When `ENVIRONMENT=production`, both the FastAPI lifespan (`services/api/main.py`) and Durable Worker (`services/worker/main.py`) execute `Settings.validate_production_startup()` at boot and `/ready` evaluates `Settings.check_production_config(strict_runtime=True)`. Startup fails closed (`RuntimeError`) before serving traffic or claiming tasks if any of the following hold:
- `SECRET_KEY` is missing, shorter than 32 characters, or equals `_DEV_DEFAULT_SECRET`.
- `JWT_SECRET_KEY` is missing or shorter than 32 characters (must not silently share `SECRET_KEY` in production).
- `ENCRYPTION_KEY` is missing (must not rely on HKDF derivation from `SECRET_KEY` in production).
- `RUN_EMBEDDED_WORKER=true` (API and worker must be separate processes).
- `FRONTEND_URL` or `BACKEND_URL` is missing or contains `localhost` / `127.0.0.1`.
- `ALLOWED_ORIGINS` / `cors_origins` is empty or contains wildcard `*`, `localhost`, or `127.0.0.1`.
- `MONGODB_URI` is missing or points to `localhost` / `127.0.0.1`.
- `SANDBOX_PROVIDER != "e2b"` or neither `E2B_API_KEY` nor `SANDBOX_API_KEY` is set.
- `MODEL_API_KEY` is empty.

---

## 2. Complete Configuration Matrix

### A. Application, HTTP, & Process Topology

| Variable | Req | Scope | Class | Dev Behavior | Production Behavior | Validation | Rotation / Compatibility |
|---|---|---|---|---|---|---|---|
| `ENVIRONMENT` | Opt (Dev) / Req (Prod) | API, Worker | Public | Defaults to `"development"` | Must be `"production"` on Render/cloud | `Literal["development","test","production"]` | Never force `"production"` into local dev `.env` |
| `LOG_LEVEL` | Opt | API, Worker | Public | `"INFO"` default | `"INFO"` recommended | `Literal["DEBUG","INFO","WARNING","ERROR"]` | Secret redaction runs at all log levels |
| `BACKEND_PORT` | Opt | API | Public | `8000` default | Render binds `$PORT` via CLI | Integer | No breaking compatibility constraints |
| `FRONTEND_PORT` | Opt | Web (local) | Public | `3000` default | Managed by Vercel | Integer | Local dev reference only |
| `BACKEND_URL` | Opt (Dev) / Req (Prod) | API, Web Build (`next.config.js` rewrites) | Public | `"http://localhost:8000"` | HTTPS API origin (`https://aegiscode-backend-dvt0.onrender.com`); no localhost fallback allowed | Checked non-localhost by `validate_production_startup()` | Used for GitHub callback defaults and Next.js proxy rewrites when set |
| `FRONTEND_URL` | Opt (Dev) / Req (Prod) | API | Public | `"http://localhost:3000"` | Exact HTTPS frontend origin (`https://aegis-code-tau.vercel.app`) | Checked non-localhost in `check_production_config()` | Used in CORS allowlist, `/api/github/callback`, and Google OAuth probe |
| `ALLOWED_ORIGINS` | Opt (Dev) / Req (Prod) | API | Public | Empty (`FRONTEND_URL` added automatically) | Comma-separated or JSON list of exact trusted HTTPS origins | Rejects `*` (`ValueError`); non-empty, no localhost in prod | Supports both JSON array and CSV strings cleanly |
| `RUN_EMBEDDED_WORKER` | Opt | API | Public | `false` default (`true` opt-in for single-process local dev) | Must be `false` (separate `aegiscode-worker` service runs tasks) | Enforced `False` in prod by `check_production_config()` | Prevents multi-worker duplicate lease contention |
| `RENDER_GIT_COMMIT` | Auto (Render) | API, Worker | Public | Unset (`None`) | Injected by Render at runtime | Exposed in `/health` & `/ready` as `git_sha` | Read directly via `os.environ` in `get_deployed_git_sha()` |

### B. Authentication, Signing & Encryption at Rest

| Variable | Req | Scope | Class | Dev Behavior | Production Behavior | Validation | Rotation / Compatibility |
|---|---|---|---|---|---|---|---|
| `SECRET_KEY` (alias `API_SECRET_KEY`) | Opt (Dev) / Req (Prod) | API, Worker | **Secret** | Dev default permitted locally | Mandatory 32+ char static random key; identically shared on API + Worker | Validator rejects `<32` chars and `_DEV_DEFAULT_SECRET` in prod | Rotating invalidates signed OAuth `state` tokens; rotate during quiet window |
| `JWT_SECRET_KEY` | Opt (Dev) / Req (Prod) | API | **Secret** | Falls back to `SECRET_KEY` if unset | Mandatory dedicated 32+ char signing secret | Checked `>=32` chars by `check_production_config()` | Rotating signs out existing JWT sessions cleanly (stateless + `revoked_tokens`) |
| `JWT_ALGORITHM` | Opt | API | Public | `"HS256"` | `"HS256"` | String passed to `python-jose` | Changing invalidates active JWTs |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Opt | API | Public | `1440` (24h) | `1440` or shorter per security policy | Integer minutes | Lowering applies to newly issued tokens |
| `ENCRYPTION_KEY` | Opt (Dev) / Req (Prod) | API, Worker | **Secret** | HKDF-SHA256 derived from `SECRET_KEY` when unset (or explicit Fernet key) | Mandatory persistent Fernet base64 key, identical on API and Worker | `Fernet(...)` key format checked in `crypto.py`; presence enforced in prod | Encrypted DB values store `enc:v1:<fernet>`. Rotate cleanly via `ENCRYPTION_KEY_PREVIOUS` |
| `ENCRYPTION_KEY_PREVIOUS` | Opt | API, Worker | **Secret** | Empty (`None`) | Previous primary Fernet key kept during key rotation | Decryption tries `MultiFernet([primary, previous, *fallbacks])` | Keep set across `python -m scripts.migrate_db --reencrypt-tokens` before retiring |
| `ENCRYPTION_FALLBACK_KEYS` | Opt | API, Worker | **Secret** | Empty | Comma-separated or JSON array of extra retired Fernet keys | Parsed cleanly into fallback decryptors | Retire after all `enc:v1:` rows re-encrypted (`needs_reencryption == False`) |

### C. Database Configuration

| Variable | Req | Scope | Class | Dev Behavior | Production Behavior | Validation | Rotation / Compatibility |
|---|---|---|---|---|---|---|---|
| `MONGODB_URI` | Opt (Dev) / Req (Prod) | API, Worker | **Secret** | `"mongodb://localhost:27017"` (or dev Atlas URI in `.env`) | Mandatory `mongodb+srv://...` production URI | Non-empty & non-localhost checked in `validate_production_startup()` | Rotate DB password on cluster and update API + Worker simultaneously |
| `MONGODB_DATABASE` | Opt | API, Worker | Public | `"aegiscode"` (overridden to `"aegiscode_test"` by tests) | `"aegiscode"` | Non-empty string | Keep consistent across API, Worker, and `scripts/migrate_db.py` |
| `MONGODB_MIN_POOL_SIZE` | Opt | API, Worker | Public | `5` | `5` | Integer | Tunable per cluster connection limits |
| `MONGODB_MAX_POOL_SIZE` | Opt | API, Worker | Public | `50` | `50` | Integer | Tunable per worker/API concurrency |
| `TEST_MONGODB_DATABASE` | Opt | Tests only | Public | Unset (`tests/conftest.py` defaults to `"aegiscode_test"`) | Not used in runtime | Read by `tests/conftest.py` | Keeps automated tests isolated from operational `aegiscode` |

### D. LLM Gateway & OpenHands Coding Runtime

| Variable | Req | Scope | Class | Dev Behavior | Production Behavior | Validation | Rotation / Compatibility |
|---|---|---|---|---|---|---|---|
| `MODEL_PROVIDER` | Opt | API, Worker | Public | `"groq"` (tests use `"mock"` in `test` env) | Supported provider (`groq`/`openai`/`gemini`/`anthropic`) | Dispatched in `ModelGateway` | Mock mode blocked outside tests / explicit injection |
| `MODEL_NAME` | Opt | API, Worker | Public | `"llama-3.3-70b-versatile"` | Configured primary model ID | Passed to provider API | Agent-specific `/agents` overrides take precedence at runtime |
| `MODEL_API_KEY` | Opt (Dev) / Req (Prod) | API, Worker | **Secret** | Empty unless live calls made | Mandatory provider API key | Non-empty enforced in `validate_production_startup()`; `/ready` checks readiness | Rotate directly via dashboard/secret manager |
| `MODEL_TEMPERATURE` | Opt | API, Worker | Public | `0.0` | `0.0` (deterministic coding/security) | Float clamped cleanly (`0.0`–`1.0` in agent overrides) | Per-agent DB override supported (`REM-05`) |
| `MODEL_MAX_TOKENS` | Opt | API, Worker | Public | `4096` | `4096` | Integer (`256`–`32768` in agent overrides) | Per-agent DB override supported |
| `MODEL_TIMEOUT_SECONDS` | Opt | API, Worker | Public | `60` | `60` | Integer | Bounded `15`–`900` in agent overrides |
| `MODEL_MAX_RETRIES` | Opt | API, Worker | Public | `3` | `3` | Integer | Applies backoff on transient 429/502/503/504 |
| `MODEL_RETRY_DELAY_SECONDS` | Opt | API, Worker | Public | `2.0` | `2.0` | Float | Immediate failover on daily RPD exhaustion (`BUG-12`) |
| `MODEL_MAX_TOKENS_PER_TASK` | Opt | Worker | Public | `100000` | `100000` | Integer budget ceiling | Workspace policy overrides up to ceiling |
| `MODEL_FALLBACK_PROVIDER` | Opt | API, Worker | Public | `None` | Recommended (`gemini` or secondary provider) | String | Enables automatic multi-provider failover |
| `MODEL_FALLBACK_API_KEY` | Opt | API, Worker | **Secret** | `None` | Recommended for high-TPM failover | Checked automatically when fallback provider used | Independent key rotation from primary |
| `MODEL_FALLBACK_NAME` | Opt | API, Worker | Public | `None` | Recommended (`gemini-2.5-flash` / `gemini-3.1-flash-lite-preview`) | String | Used when primary rate-limits or fails |
| `CODER_RUNTIME` | Opt | Worker | Public | `"openhands"` | `"openhands"` (ADR-001) or `"model_gateway"` | `Literal["openhands","model_gateway"]` | Automatic failover to `ModelGatewayCoderRuntime` on OpenHands 429/tool error |
| `CODER_RUNTIME_API_KEY` | Opt | Worker | **Secret** | `None` (falls back to `MODEL_API_KEY`) | Optional dedicated key for OpenHands | Resolved via `resolved_coder_api_key` | Rotates independently if set |
| `CODER_RUNTIME_MODEL` | Opt | Worker | Public | `None` (`MODEL_PROVIDER/MODEL_NAME`) | Optional provider/model pin (e.g. `gemini/...`) | Passed to OpenHands `LLM` | Overridden by `/agents` DB config for `coder` when pinned |
| `CODER_RUNTIME_TIMEOUT` | Opt | Worker | Public | `300` | `300` | Integer seconds | Must exceed average OpenHands session duration |
| `CODER_RUNTIME_MAX_RETRIES` | Opt | Worker | Public | `3` | `3` | Integer | Retry count for LiteLLM sessions |
| `OPENHANDS_SUPPRESS_BANNER` | Auto | Worker | Public | Set `"1"` by `openhands_runtime.py` | `"1"` | `os.environ.setdefault` | Prevents noisy CLI banner on worker logs |

### E. Sandbox Execution & Worker Guardrails

| Variable | Req | Scope | Class | Dev Behavior | Production Behavior | Validation | Rotation / Compatibility |
|---|---|---|---|---|---|---|---|
| `SANDBOX_PROVIDER` | Opt (Dev) / Req (Prod) | API (`/ready`), Worker | Public | `"local_process"` (`"local_docker"` optional) | Must be `"e2b"` (fail-closed) | `get_sandbox_provider()` & `validate_production_startup()` fail closed | Prevents arbitrary code execution on host |
| `E2B_API_KEY` | Opt (Dev) / Req (Prod) | API (`/ready`), Worker | **Secret** | Unset unless running E2B tests | Mandatory (`E2B_API_KEY` or `SANDBOX_API_KEY`) | Enforced by `E2BSandboxProvider` & startup check | Stored on API (`/ready` probe) + Worker |
| `SANDBOX_API_KEY` | Opt | API, Worker | **Secret** | Alias alternative to `E2B_API_KEY` | Accepted fallback if `E2B_API_KEY` unset | `resolved_sandbox_api_key` property | Prefer `E2B_API_KEY` in Render/docs |
| `E2B_TEMPLATE` | Opt | Worker | Public | `"base"` default in `Settings` (`render.yaml` & `.env.production.template` set `"aegiscode-sandbox-v1"`) | Set `"aegiscode-sandbox-v1"` | Template ID/alias in E2B | Reproducible builder in `sandbox/remote/build_template.py` |
| `SANDBOX_DOCKER_IMAGE` | Opt | Worker (dev) | Public | `"python:3.12-slim"` | Unused when `SANDBOX_PROVIDER=e2b` | String | Used only by `LocalDockerSandbox` |
| `SANDBOX_TIMEOUT_SECONDS` | Opt | Worker | Public | `300` | `300` | Integer seconds | E2B sandbox TTL scales `max(timeout*3, 900)` |
| `SANDBOX_MAX_MEMORY_MB` | Opt | Worker | Public | `2048` | `2048` | Integer MB | Docker/template resource cap |
| `SANDBOX_MAX_CPU_CORES` | Opt | Worker | Public | `2` | `2` | Integer vCPU | Docker/template CPU cap |
| `SANDBOX_ALLOW_NETWORK` (alias `SANDBOX_ALLOW_INTERNET`) | Opt | Worker | Public | `false` | Keep `false` (default airgapped sandbox) | Boolean | Only enabled if workspace policy explicitly allows |
| `REQUIRE_APPROVAL_FOR_COMMITS` | Opt | Worker | Public | `true` | `true` | Boolean | Default for newly seeded workspace policies |
| `REQUIRE_APPROVAL_FOR_PULL_REQUESTS` | Opt | Worker | Public | `true` | `true` | Boolean | Default for newly seeded workspace policies |
| `REQUIRE_APPROVAL_FOR_COMMANDS` | Opt | Worker | Public | `true` | `true` | Boolean | Default for newly seeded workspace policies |
| `MAX_REPAIR_ATTEMPTS` | Opt | Worker | Public | `3` | `3` | Integer | Strictly counts code repair loops (`Task.retry_count`), never crash recoveries |
| `MAX_CRASH_RECOVERIES` | Opt | Worker | Public | `3` | `3` | Integer | Strictly bounds stale-lease & shutdown recoveries (`Task.recovery_count`) |
| `MAX_TASK_DURATION_SECONDS` | Opt | Worker | Public | `1800` | `1800` | Integer seconds | Maximum task execution window |
| `MCP_ALLOWED_SERVERS` | Opt | API, Worker | Public | `""` | Comma-separated external MCP server IDs (empty = internal sandbox MCP only) | Enforced by `MCPGateway` allowlist check | Default empty prevents unintended external MCP calls |

### F. GitHub Integrations, Google OAuth, Telemetry & Frontend Public Vars

| Variable | Req | Scope | Class | Dev Behavior | Production Behavior | Validation | Rotation / Compatibility |
|---|---|---|---|---|---|---|---|
| `GITHUB_APP_ID` | Opt | API, Worker | Public | `None` (PAT flow works standalone) | Set when using GitHub App installation mode | Required with `GITHUB_PRIVATE_KEY` for App JWTs | Optional if using fine-grained PAT workflow |
| `GITHUB_APP_SLUG` | Opt | API | Public | `"aegiscode"` | Public GitHub App slug | String | Forms GitHub App install URL |
| `GITHUB_CLIENT_ID` | Opt | API | Public | `None` | Reserved optional GitHub OAuth client ID | String | Stored in `Settings` for GitHub OAuth App parity |
| `GITHUB_CLIENT_SECRET` | Opt | API | **Secret** | `None` | Reserved optional GitHub OAuth secret | String | Never exposed to frontend |
| `GITHUB_WEBHOOK_SECRET` | Opt (Req if webhooks enabled) | API | **Secret** | `None` | Mandatory if `/api/github/webhooks` enabled | Verified via HMAC-SHA256 constant-time check + replay defense | Rotate simultaneously in GitHub App settings & Render |
| `GITHUB_PRIVATE_KEY` | Opt (Req for App mode) | API, Worker | **Secret** | `None` | Multi-line PKCS#8 PEM (`\n` supported) | RS256 JWT signing in `GitHubAppClient` | Rotate in GitHub App & update API + Worker |
| `GITHUB_CALLBACK_URL` | Opt | API | Public | Defaults to `<BACKEND_URL>/api/github/callback` | Explicit HTTPS callback URL if overridden | URL string | Must match GitHub App callback config |
| `GITHUB_WEBHOOK_URL` | Opt | Docs/API | Public | `None` | Optional reference (`<BACKEND_URL>/api/github/webhooks`) | URL string | Informational config field |
| `GOOGLE_CLIENT_ID` | Opt | API | Public | `None` (email/password works without Google) | Set to authorized Web Client ID if Google Sign-In enabled | Live check in `/api/auth/config` + `aud` check on ID token | Must list production Vercel origin as Authorized JS Origin in Google Cloud |
| `GOOGLE_CLIENT_SECRET` | Opt | API | **Secret** | `None` | Optional OAuth client secret | Server-side only | Never exposed in `/api/auth/config` or `NEXT_PUBLIC_*` |
| `ERROR_TRACKING_DSN` | Opt | API, Worker | **Secret** | `None` | Optional Sentry/error tracking DSN | URL string | Never exposed in API responses |
| `ENABLE_OTEL` | Opt | API, Worker | Public | `false` | Optional `true` | Boolean | Enables OpenTelemetry export when configured |
| `OTEL_EXPORTER_ENDPOINT` (alias `OTEL_EXPORTER_OTLP_ENDPOINT`) | Opt | API, Worker | Public | `""` | Collector OTLP URL if `ENABLE_OTEL=true` | URL string | Standard OTLP alias supported |
| `OTEL_SERVICE_NAME` | Opt | API, Worker | Public | `"aegiscode-engine"` | `"aegiscode-engine"` | String | Tracer service tag |
| `NEXT_PUBLIC_API_URL` | Opt (Dev) / Rec (Prod) | Frontend (`apps/web`) | **Public** | Defaults to `http://localhost:8000` in browser on localhost | `https://aegiscode-backend-dvt0.onrender.com` (or empty `""` if using Vercel/Next.js rewrites) | Built into browser bundle; zero secrets permitted | Never falls back to localhost during production SSR |
| `NEXT_PUBLIC_GOOGLE_CLIENT_ID` | Opt | Frontend (`apps/web`) | **Public** | Auto-synced by `next.config.js` / `run_web.ps1` from root `.env` `GOOGLE_CLIENT_ID` if present | Public Google OAuth Web Client ID matching backend `GOOGLE_CLIENT_ID` | Public browser client ID; `/api/auth/config` dynamically validates state | Must stay in sync with backend `GOOGLE_CLIENT_ID` |
| `VERCEL_GIT_COMMIT_SHA` | Auto (Vercel) | Frontend/Settings | Public | Unset | Injected by Vercel if available | Fallback in `get_deployed_git_sha()` | No manual config required |
