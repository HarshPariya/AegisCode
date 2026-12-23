# AegisCode — Master Implementation Plan

## Objective
Transform AegisCode into a production-ready **AI Software Engineer** platform capable of end-to-end repository analysis, conditional multi-agent planning/coding/testing/repair/security/review, human-in-the-loop governance, and verified GitHub Pull Request creation.

---

## Phase 1 — Audit, Backup & Safe Cleanup
1. Archive existing `.env*`, `render.yaml`, manifests, `scratch/`, obsolete `docs/`, and obsolete frontend pages to gitignored `.aegiscode_backup/`.
2. Remove `scratch/`, empty `workspaces/`, `sandbox/remote/remote_sandbox.py`, `run_api.bat`, obsolete frontend pages (`/evaluations`, `/activity`, `/workspace`), and superseded reports in `docs/`.
3. Remove duplicate endpoints (`/api/history` in `main.py`, `/api/tasks/{id}/events/stream` in `tasks.py`, `/api/approvals/simulate`, `/api/mcp/tools/call` direct shell bypass).

## Phase 2 — Security, Config, Crypto & Database Foundation
1. **Settings & Env (`packages/config/settings.py`)**: Standardize config for app, MongoDB, LLM primary/fallback, OpenHands coder runtime, E2B sandbox, GitHub App/OAuth/Webhook, encryption key, CORS `ALLOWED_ORIGINS`, and `RUN_EMBEDDED_WORKER`.
2. **Crypto & Auth (`packages/shared/auth.py`)**: Add `jti` claims, password complexity validation, token revocation support (`revoked_tokens`), and authenticated-encryption helpers (`encrypt_secret` / `decrypt_secret`) for stored GitHub tokens.
3. **Logging & Guardrails (`packages/shared/logging.py`, `sandbox/policy.py`)**: Implement regex secret redaction across logs/SSE/tool outputs, prompt-injection detection (`<UNTRUSTED_REPOSITORY_DATA>` framing + heuristic warning flags), SSRF IP/domain blocking, and word-boundary command validation.
4. **Database Schema & Indexes (`database/models/`, `database/repositories/`, `database/connection.py`)**: Add/update collections (`users`, `organizations`, `memberships`, `workspace_policies`, `github_installations`, `repositories`, `tasks`, `task_steps`, `task_events`, `agent_runs`, `tool_calls`, `approvals`, `pull_requests`, `usage_records`, `audit_logs`, `agent_configs`, `revoked_tokens`, `webhook_deliveries`), ensure strict tenant scoping, and initialize indexes on startup.

## Phase 3 — LLM Gateway, OpenHands Coding Runtime & Sandbox Hardening
1. **LLM Gateway (`integrations/llm/gateway.py`)**:
   - Real API integration for Groq, OpenAI, Gemini, and Anthropic.
   - Real `input_tokens`, `output_tokens`, and pricing-table `cost_usd` calculation.
   - Exponential backoff on 429/timeouts, fast fail on 401/404, configurable fallback provider, per-task token budget enforcement, cancellation awareness, and strict Pydantic schema validation.
   - Zero fake production mocks; mock mode only available explicitly in unit tests when injected or `ENVIRONMENT=test` with `MODEL_PROVIDER=mock`.
2. **OpenHands Runtime (`runtimes/base.py`, `runtimes/openhands_runtime.py`)**:
   - Integrate official `openhands-sdk` (`LLM`, `Agent`, `Conversation`, `ToolDefinition`, `ToolExecutor`) wired strictly to AegisCode's `SandboxProvider` tools (`workspace_read_file`, `workspace_write_file`, `workspace_delete_file`, `workspace_list_files`, `workspace_search`, `terminal_execute_command`, `terminal_run_tests`) with JSON schema validation, policy checks, and persisted `ToolCall` telemetry.
3. **Sandbox Hardening (`sandbox/`)**:
   - Fail closed in production when `E2BSandboxProvider` (`E2B_API_KEY` / `SANDBOX_API_KEY`) is unavailable.
   - Network disabled by default (`SANDBOX_ALLOW_INTERNET=false`); never store GitHub tokens in `.git/config` inside sandbox.
   - Accurate per-file unified diff generation including added, modified, and deleted files.

## Phase 4 — Stateful 8-Agent Orchestration & Workflow Engine
1. **Validated Lifecycle (`orchestration/state/lifecycle.py`)**:
   - Full state lifecycle: `CREATED` -> `QUEUED` -> `REPOSITORY_ANALYSIS` -> `PLANNING` -> `WAITING_FOR_PLAN_APPROVAL` -> `IMPLEMENTATION` -> `TESTING` -> `REPAIRING` -> `SECURITY_REVIEW` -> `CODE_REVIEW` -> `WAITING_FOR_APPROVAL` -> `CREATING_BRANCH` -> `COMMITTING` -> `CREATING_PULL_REQUEST` -> `COMPLETED`, plus `FAILED`, `BLOCKED`, `CANCELLED`.
   - Enforce `VALID_TRANSITIONS` strictly (`WorkflowTransitionError` on invalid jumps) and record transition reason + actor.
2. **8 Specialized Agents (`agents/`)**:
   - `SupervisorAgent`: feasibility check, complexity/risk classification, conditional routing plan (docs-only, small bugfix, feature, dependency/auth, high-risk infra), budget allocation, final completion verification.
   - `ResearchAgent`: multi-step sandbox exploration reading files, manifests, test commands, and code paths (evidence-backed, untrusted-data framed).
   - `PlannerAgent`: concise implementation plan, impacted files, risks, and acceptance criteria.
   - `CoderAgent`: delegates to `OpenHandsRuntime` inside isolated sandbox; single mutation owner; zero `# [AegisCode]` fake comment fallbacks.
   - `TesterAgent`: detects and runs real test/lint/typecheck suites, adds targeted tests when needed, captures stdout/stderr/exit codes, parses passed/failed/skipped counts accurately (never marks `"not found"` as pass).
   - `RepairAgent`: diagnoses actual failures, targets minimal fixes, tracks bounded attempts (`MAX_REPAIR_ATTEMPTS`), escalates safely when exhausted.
   - `SecurityAgent`: real static/regex secret scan, injection/SSRF/path-traversal/unsafe-deserialization checks, dependency/permission risk review, prompt-injection detection, and LLM security review on actual diff.
   - `ReviewAgent`: independent diff evaluation against acceptance criteria, unrelated-change detection, and test/security evidence check.
3. **GitHub Engineering Workflow (`integrations/github/`)**:
   - Paginated repo & branch discovery, base branch SHA verification & stale-branch detection, idempotent task branch creation, full file tree commit (including deletions via Git Trees API), real PR creation returning verified PR number, URL, branch, and commit SHA.
   - Verified webhook HMAC-SHA256 validation + replay protection + PR state synchronization.

## Phase 5 — Backend API & Durable Worker
1. Refactor all FastAPI routes (`auth`, `organizations`, `repositories`, `tasks`, `approvals`, `pull_requests`, `github`, `events`, `agents`, `usage`, `settings`) with strict RBAC, rate limiting, tenant isolation, and real MongoDB telemetry.
2. Update `DurableWorker` (`services/worker/main.py`) for atomic claim, heartbeats, cancellation checking, stale-lease recovery, and clean graceful shutdown.

## Phase 6 — Frontend Transformation (`apps/web`)
1. Preserve visual design tokens, typography, and AegisCode shield identity.
2. Build/update all 14 required pages: `/`, `/login`, `/signup`, `/onboarding`, `/dashboard`, `/repositories`, `/tasks`, `/tasks/new`, `/tasks/[id]`, `/approvals`, `/pull-requests`, `/history`, `/agents`, `/settings`.
3. Remove all fake metrics, fake defaults, and non-functional toggles. Verify responsiveness from 390px to 1440px+.

## Phase 7 — Verification, Documentation & Deployment Config
1. Run Ruff lint, unit tests, mocked integration tests, real provider integration tests (MongoDB Atlas, Groq/Gemini LLM, E2B sandbox), TypeScript check, Next.js production build, and responsive/UI route verification.
2. Update `render.yaml`, `vercel.json`, `.env.example`, `.env.production.template`, `README.md`, and complete Phase 16 docs with honest gate statuses.
