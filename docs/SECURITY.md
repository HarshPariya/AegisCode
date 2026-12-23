# AegisCode — Security Architecture & Controls

**Updated:** 2026-12-21

---

## 1. Fail-Closed Production Configuration & Startup

- `Settings.validate_production_startup()` blocks API (`services/api/main.py`) and Worker (`services/worker/main.py`) boot in `ENVIRONMENT=production` if any required secret (`SECRET_KEY`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, `MONGODB_URI`, `E2B_API_KEY`, `MODEL_API_KEY`) is missing, weak, or using localhost/dev defaults, if `RUN_EMBEDDED_WORKER=true`, if `SANDBOX_PROVIDER != "e2b"`, or if `ALLOWED_ORIGINS` is empty/wildcard/localhost.

## 2. Authentication, Sessions, OAuth & RBAC

- **Password Security:** Passwords require 8+ characters combining letters and digits (`validate_password_strength`), hashed cleanly with `bcrypt`.
- **JWT Session Tokens & Revocation:** Tokens carry unique `jti`, `iat`, `exp`, and `type="access"` claims signed with dedicated `JWT_SECRET_KEY` (`HS256`). `POST /api/auth/logout` records the token `jti` in `revoked_tokens` with an automatic TTL index matching `expires_at`; protected routes and SSE streams reject revoked or expired JWTs (`401`).
- **Google Sign-In Validation:** Backend verifies RSA signatures against Google's official JWKS keys (`https://www.googleapis.com/oauth2/v3/certs`), checks `iss`, `exp`, `aud == GOOGLE_CLIENT_ID`, and `email_verified`, or verifies access tokens with `aud` parity against Google `userinfo`/`tokeninfo`.
- **Multi-Tenant Isolation & RBAC:** Every workspace resource (`repositories`, `tasks`, `task_events`, `approvals`, `pull_requests`, `agent_configs`, `workspace_policies`, `usage_records`, `audit_logs`, and all 8 `repository_audit*` / `audit_*` collections across all 27 collections) scopes strictly by `organization_id` after verifying `Membership`. `VIEWER` accounts cannot mutate tasks, PATs, policies, agent configs, or approvals (`403`).

## 3. Secrets & Cryptography

- **Encryption at Rest:** Stored GitHub PATs/tokens in `github_installations.access_token` are encrypted with Fernet (`AES-128-CBC + HMAC-SHA256`, prefixed `enc:v1:`) using `ENCRYPTION_KEY`, with seamless key rotation via `ENCRYPTION_KEY_PREVIOUS` / `ENCRYPTION_FALLBACK_KEYS` (`MultiFernet`) and `python -m scripts.migrate_db --reencrypt-tokens`. Plaintext tokens are never returned by API serializers.
- **Secret Redaction:** `packages/shared/logging.py` strips GitHub tokens (`ghp_`, `github_pat_`, `gho_`, `ghs_`), Groq/OpenAI/Anthropic/Google API keys, Bearer JWTs, `Authorization: token ...`, and MongoDB credentials from logs, findings, command outputs, and SSE streams.
- **API & UI Integrity:** No unauthenticated `/api/metrics` or `/api/agents` endpoints; `/api/auth/config` never exposes secrets; `ALLOWED_ORIGINS` strictly validates exact origins with no wildcard reflection.

## 4. Sandbox Isolation, GitHub & Webhook Defenses

- **Remote E2B Isolation:** Production mandates `SANDBOX_PROVIDER=e2b` with `allow_internet=False` and zero control-plane/GitHub tokens mounted inside sandboxes.
- **Archive & Path Safety:** `GitHubAppClient.download_archive_with_manifest` normalizes paths via `posixpath` and rejects `..` traversal, symlinks (`S_ISLNK`), null bytes, absolute paths, and `.git/` entries before sandbox hydration; `validate_safe_relative_path` enforces the same boundary across file reads/writes/deletes.
- **Command & MCP Allowlists:** `validate_sandbox_command` restricts execution to vetted test/lint/diff commands (without blocking legitimate paths like `tests/env/...`) and rejects chaining, shell metacharacters, `curl`/`wget`/`pip`/`env`/`printenv`/`export`/`set`; `MCPGateway` enforces schema validation, workspace isolation, and role tool allowlists.
- **Protected Branches & App State Binding:** `commit_and_push_branch` refuses writes to `base_branch` or protected names (`main`, `master`, `production`, `prod`) and checks `expected_base_sha` against stale heads; `POST /api/github/installations/register` verifies HMAC-signed `state` (required in production) and blocks cross-organization `installation_id` hijacking (`403`).
- **Webhooks & Prompt Injection:** `/api/github/webhooks` requires constant-time HMAC-SHA256 `X-Hub-Signature-256` and deduplicates deliveries in `webhook_deliveries`; untrusted repository content is wrapped in `<UNTRUSTED_REPOSITORY_DATA>` tags and scanned by `SecurityAgent` (including security gate weakening checks on diffs).
