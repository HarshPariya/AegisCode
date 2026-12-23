# AegisCode — Existing Project Audit

**Audit Date:** 2026-12-15

**Scope:** Full recursive inspection of frontend, backend API, worker, agent orchestration, LLM gateway, MCP/A2A layers, sandbox providers, GitHub integration, database models/repositories, tests, CI, deployment config, and `.env*` variable names.

---

## 1. Executive Summary

The existing AegisCode repository contains a partial earlier implementation built on Next.js 15 (App Router + Tailwind CSS dark cyan theme), FastAPI, MongoDB Motor, E2B/Docker/Local sandbox providers, and a basic Groq/OpenAI/Gemini gateway.

However, a deep file-by-file technical and security audit uncovered **critical gaps, stubbed/dishonest components, and cross-tenant security vulnerabilities** that prevent the existing codebase from functioning as a genuine, trustworthy, production-ready autonomous AI software engineer:

### Critical Findings

1. **Stubbed / Fake Agents:**
   - `agents/security/agent.py` (`SecurityAgent.audit_diff`) unconditionally returns `SecurityResult(passed=True, risk_level=LOW, findings=[])` without inspecting the diff, secrets, injection patterns, or dependencies.
   - `agents/reviewer/agent.py` (`ReviewAgent.review_changes`) unconditionally returns `ReviewResult(status="approved", findings=[])` without checking acceptance criteria, diff quality, or test evidence.
   - `agents/tester/agent.py` (`TestingAgent.run_tests`) treats `"not found"` in command output as `is_no_test = True` (`passed=True`), never parses structured test cases or skipped counts, never runs linters/typecheckers, and never populates `repair_analysis`.
   - `agents/researcher/agent.py` only passes up to 50 file paths to the LLM without actually reading file contents, inspecting manifests, or tracing code paths.
   - `agents/coder/agent.py` falls back to appending `# [AegisCode] ...` comments to files (`README.md`, `src/health.py`, or target files) when the ReAct loop produces no diff, bypasses `ModelGateway` with duplicated `httpx` calls, hardcodes `"openai/gpt-oss-120b"` overrides on Groq, and has no tool-calling loop for Gemini.
   - No dedicated `PlannerAgent` or `RepairAgent` exists; `orchestration/graph/workflow.py` runs a fixed linear pipeline regardless of task type (docs vs bug fix vs feature vs security-sensitive change).

2. **Fabricated Telemetry & Unenforced State Machine:**
   - `orchestration/graph/workflow.py` fabricates `tokens_consumed` (`+= 1450`, `+= 2200`, `+= 3850`, etc.) and `estimated_cost_usd` (`tokens * 0.000003`) instead of recording actual provider token counts.
   - `workflow.py` allows `git commit --allow-empty`, marks tasks `COMPLETED` when no code changes were produced or when no GitHub integration is configured, and embeds PAT/installation tokens directly into sandbox `git remote` URLs (`https://x-access-token:...`).
   - `orchestration/state/lifecycle.py` logs a warning on invalid transitions instead of enforcing transition rules (`WorkflowTransitionError`).
   - `services/api/main.py` (`/api/metrics`) fabricates `avg_duration = 24.5` and hardcoded token estimates when DB records lack counts, and `/api/agents` returns hardcoded fictional model names (`Aegis DeepReason v4`) and unimplemented tool names (`semgrep_scan`, `trufflehog_regex`).
   - `apps/web/src/lib/api.ts` and `apps/web/src/app/evaluations/page.tsx` inject fake fallback values (`12450` tokens, `$0.04`).

3. **Critical Security & Multi-Tenancy Vulnerabilities:**
   - `services/api/routes/auth.py` (`/api/auth/google`) falls back to `jwt.decode(..., options={"verify_signature": False})` and trusts client-supplied `req.email` — allowing authentication bypass as any email address.
   - `services/api/main.py` configures `CORSMiddleware` with `allow_origin_regex=r"https?://.*"` and `allow_credentials=True` (allows any website to issue credentialed requests).
   - `services/api/main.py` (`/api/metrics`) falls back to `task_repo.list(limit=200)` across all tenants when the current user has zero tasks.
   - `orchestration/graph/workflow.py` and `services/api/routes/tasks.py` fall back to querying `gh_install_repo.list(limit=50)` across all organizations if the current org has no PAT; `database/repositories/repository_repository.py` (`get_by_installation_id`) also falls back to cross-org lookup.
   - `services/api/routes/tasks.py` defines an unauthenticated `/api/tasks/{id}/events/stream` SSE endpoint that shadows the authenticated one in `services/api/routes/events.py`.
   - `services/api/routes/organizations.py` (`GET /api/organizations/{org_id}`) lacks membership authorization.
   - `services/api/main.py` (`POST /api/mcp/tools/call`) exposes arbitrary `workspace_id` command execution over HTTP without task/workspace ownership validation.
   - GitHub PAT tokens in `github_installations` are stored in plaintext in MongoDB.
   - `services/api/routes/github.py` calls `verify_github_signature(body_bytes, x_hub_signature_256)` missing the `secret` argument, and defines `_verify_state_token` without invoking it.
   - `sandbox/policy.py` matches command prefixes without word boundaries (`clean_cmd.startswith(prefix)`), and lacks argument inspection (`python -c`, git remote token theft).

4. **Missing / Obsolete Routes & Execution Architecture Issues:**
   - `services/api/main.py` embeds `DurableWorker` inside FastAPI lifespan (running across `--workers 2` on Render) AND `services/api/routes/tasks.py` spawns `BackgroundTasks` inside the API process, conflicting with the separate `aegiscode-worker` service in `render.yaml`.
   - Frontend lacks required routes: `/signup`, `/onboarding`, `/tasks/new`, and base branch selection on task creation. Settings execution policy toggles write only to browser `localStorage` and are never enforced by the backend.
   - `docs/` contains 6 contradictory/inflated "FINAL_PRODUCTION_*" reports plus redundant `scratch/` debug scripts.

---

## 2. File & Folder Classification

Classification legend:
- **KEEP** — necessary and working cleanly.
- **REFACTOR** — useful structure/design that needs security, correctness, or API updates.
- **REPLACE** — obsolete or stubbed implementation whose responsibility must be rebuilt properly.
- **REMOVE** — unnecessary, duplicate, misleading, or dead code/docs for the new product.

### Root & Configuration
| Path | Classification | Notes |
|------|----------------|-------|
| `.gitignore` | REFACTOR | Ensure `.aegiscode_backup/`, `.env*` (except templates), `scratch/`, `workspaces/` are excluded. |
| `.env` | KEEP | Local runtime secrets (audit only; never commit/print values). |
| `.env.example` | REPLACE | Align with actual standardized environment variables (Phase 12). |
| `.env.production.template` | REPLACE | Update for Vercel + Render API + Render Worker + E2B + OpenHands + GitHub App. |
| `requirements.txt` | REFACTOR | Add `openhands-sdk` (or pinned runtime deps), `slowapi`/`limits` or rate-limiter, `cryptography` checks, `pynacl`, remove unused bloat. |
| `package.json` | REFACTOR | Clean root dev scripts (`dev`, `dev:api`, `dev:worker`, `build`, `lint`, `test`). |
| `render.yaml` | REPLACE | Fix `BACKEND_URL` scheme, separate API (`RUN_EMBEDDED_WORKER=false`) and Worker (`services.worker.main`), add required env vars. |
| `vercel.json` | ADD | Add explicit Vercel configuration for `apps/web` if helpful/clean. |
| `ruff.toml` | KEEP | Clean Python 3.12+ Ruff lint config. |
| `run_api.ps1` | REFACTOR | Support configurable port & worker startup guidance. |
| `run_web.ps1` | KEEP | Clean Windows dev launcher for Next.js. |
| `run_api.bat` | REMOVE | Redundant legacy wrapper alongside `run_api.ps1`. |
| `.github/workflows/ci.yml` | REFACTOR | Run full lint, unit tests, integration tests, frontend typecheck & build. |
| `.agents/`, `.agent/`, `.gemini/`, `PROJECT_RULES.md`, `model_capabilities.yaml`, `adapters/`, `.gsd/` | KEEP | Workspace IDE/GSD tooling & Antigravity skills (`c:\Users\harsh\Desktop\Codage-tasks\AegisCode\.agents\skills`). Do not break IDE workspace skills. |
| `scratch/` | REMOVE | One-off debug/test scripts from prior iteration (backed up in `.aegiscode_backup/scratch/`). |
| `workspaces/` | REMOVE | Empty stale local sandbox directory (recreated dynamically on demand when `local_*` dev sandbox runs). |
| `VERSION` | KEEP | Application version marker (`0.1.0` -> updated as needed). |

### Backend Packages (`packages/`)
| Path | Classification | Notes |
|------|----------------|-------|
| `packages/config/settings.py` | REFACTOR | Add `CODER_RUNTIME*`, `ENCRYPTION_KEY`, `GITHUB_CALLBACK_URL`, `GITHUB_WEBHOOK_URL`, `ALLOWED_ORIGINS`, `RUN_EMBEDDED_WORKER`, `SANDBOX_API_KEY` alias; enforce production validation. |
| `packages/contracts/models.py` | REFACTOR | Expand `TaskCreateRequest` (`branch`, `acceptance_criteria`), `TestingResult` (`skipped_tests`, `commands_run`, `lint_passed`), `SecurityFinding`, `ReviewResult`, `AgentRunSummary`, `UsageSummary`, `WorkspacePolicyModel`. |
| `packages/shared/auth.py` | REFACTOR | Add `jti` claim, token revocation check support, strict `SECRET_KEY` enforcement in prod, password strength validation, Fernet/AES credential encryption helper. |
| `packages/shared/constants.py` | REFACTOR | Align `TaskStatus` lifecycle (`REPOSITORY_ANALYSIS`, `WAITING_FOR_PLAN_APPROVAL`, `CREATING_PULL_REQUEST`, etc.) and 8 `AgentRole`s (`supervisor`, `researcher`, `planner`, `coder`, `tester`, `repair`, `security`, `reviewer`). |
| `packages/shared/errors.py` | KEEP | Clean typed domain exceptions; add `RateLimitExceededError` / `ValidationError` if needed. |
| `packages/shared/logging.py` | REFACTOR | Apply `LOG_LEVEL` from settings and add automatic regex secret redaction filter (GitHub tokens, API keys, JWTs, MongoDB URIs, PEM blocks). |

### Database (`database/`)
| Path | Classification | Notes |
|------|----------------|-------|
| `database/connection.py` | REFACTOR | Add explicit MongoDB index initialization (`ensure_indexes()`), clean lifecycle, remove unverified manual `.env` fallback quirks. |
| `database/models/base.py` | KEEP | Clean `MongoBaseModel` with UUID & UTC timestamps. |
| `database/models/user.py` | KEEP | `User`, `Organization`, `Membership` models; add `WorkspacePolicy` / org settings fields. |
| `database/models/task.py` | REFACTOR | Complete `Task`, `TaskStep`, `TaskEvent`, `AgentRun`, `ToolCall`, plus `UsageRecord` and `AgentConfig` models. |
| `database/models/repository.py` | REFACTOR | Add encrypted token storage markers & branch metadata; fix cross-org lookup bug. |
| `database/models/approval.py` | REFACTOR | Support `approval_type` (`plan_approval` vs `execution_approval`), expiration/audit fields. |
| `database/models/pull_request.py` | REFACTOR | Store `commit_sha`, clean canonical `pr_number`, `html_url`, `head_branch`, `base_branch`. |
| `database/repositories/*` | REFACTOR | Fix cross-tenant fallback in `repository_repository.py`; add repositories for `agent_runs`, `tool_calls`, `task_steps`, `usage_records`, `agent_configs`, `revoked_tokens`, `webhook_deliveries`. |

### Integrations & Runtimes (`integrations/`, `mcp/`, `a2a/`, `sandbox/`)
| Path | Classification | Notes |
|------|----------------|-------|
| `integrations/llm/gateway.py` | REPLACE | Remove fabricated mock returns outside test doubles; add real provider token usage (`input_tokens`, `output_tokens`), cost lookup table, `anthropic` support, Gemini token counting, circuit/retry/rate-limit handling, and schema validation. |
| `integrations/github/client.py` | REFACTOR | Support base64/escaped PEM decoding, branches listing with pagination, Git Database API commits/trees/blobs (including file deletions), PR checks, stale base detection, webhook management. |
| `integrations/github/webhooks.py` | REFACTOR | Enforce signature verification, delivery ID replay protection, and real `pull_request` / `installation` state updates in MongoDB. |
| `mcp/gateway/server.py` | REPLACE | Convert to explicit scoped MCP tool gateway with strict JSON schema argument validation, path/command guards, per-task/user scope, and approved external MCP client registry (disabled unless allowlisted). |
| `a2a/agent_cards/aegis_cards.py` | REFACTOR | Update cards to reflect the actual 8 specialized agents (`supervisor`, `researcher`, `planner`, `coder`, `tester`, `repair`, `security`, `reviewer`). |
| `sandbox/__init__.py` | REFACTOR | Fail closed in production when `E2BSandboxProvider` (or configured remote micro-VM) is unavailable; remove dead `RemoteSandboxProvider` stub. |
| `sandbox/policy.py` | REFACTOR | Word-boundary command allowlist validation, argument/subcommand inspection (`python -c` block, git credential block), prompt-injection scanning utilities, SSRF URL validator. |
| `sandbox/remote/e2b_sandbox.py` | REFACTOR | Never mount GitHub PATs inside `.git/config`; support `SANDBOX_API_KEY` or `E2B_API_KEY`, network disabled by default (`allow_internet=False`), accurate unified diff parsing, CPU/memory/timeout limits, deterministic cleanup. |
| `sandbox/remote/remote_sandbox.py` | REMOVE | Unimplemented `NotImplementedError` stub. |
| `sandbox/local/docker_sandbox.py` | REFACTOR | Avoid `sh -c` shell invocation where possible; pass list args or strictly validated commands; enforce fail-closed in production. |
| `sandbox/local/process_sandbox.py` | REFACTOR | Keep strictly for local dev/unit tests only; tighten env isolation and unified diff calculation. |

### Agents & Orchestration (`agents/`, `orchestration/`)
| Path | Classification | Notes |
|------|----------------|-------|
| `agents/supervisor/agent.py` | REPLACE | Real feasibility assessment, task classification (docs-only, bugfix, feature, security/auth, high-risk infra), dynamic team selection, budget/timeout allocation, completion verification. |
| `agents/researcher/agent.py` | REPLACE | Active multi-step tool loop reading actual repo files, manifest/test discovery, dependency tracing, untrusted-data framing (`<UNTRUSTED_REPOSITORY_DATA>`). |
| `agents/planner/agent.py` | ADD | Dedicated Architecture & Planning Agent producing minimal actionable `TaskPlan`, impacted files, compatibility risks, and acceptance criteria. |
| `agents/coder/agent.py` | REPLACE | Powered by selected OpenHands runtime (`runtimes/openhands_runtime.py`) executing inside isolated sandbox; zero `# [AegisCode]` fake comment fallbacks! |
| `agents/tester/agent.py` | REPLACE | Runs real test suites + linters/typecheckers, parses actual pass/fail/skip counts & tracebacks, writes targeted regression tests, never treats `"not found"` as pass! |
| `agents/repair/agent.py` | ADD | Dedicated Repair Agent analyzing root cause of actual test/lint failures, producing targeted fixes, bounded retries (`MAX_REPAIR_ATTEMPTS`), and escalation when unresolvable. |
| `agents/security/agent.py` | REPLACE | Real SAST + secret/credential regex + AST inspection + dependency/permission check + prompt injection & SSRF scanner + LLM security audit on modified diffs. |
| `agents/reviewer/agent.py` | REPLACE | Independent Code Reviewer inspecting unified diff against acceptance criteria, unrelated changes, and verified test/security outputs. |
| `orchestration/state/lifecycle.py` | REPLACE | Strict validated state machine enforcing `VALID_TRANSITIONS` (raising `WorkflowTransitionError`), persisting `TaskEvent`s and transition reasons. |
| `orchestration/policies/risk_matrix.py` | REFACTOR | Enforce server-side `WorkspacePolicy`, environment flags, and sensitive-path / auth / infra / dependency triggers requiring human approval. |
| `orchestration/graph/state.py` | REFACTOR | Typed state covering all 8 agents, real token/cost counters, conditional routing flags, repair loop budget, and approval checkpoints. |
| `orchestration/graph/workflow.py` | REPLACE | Stateful conditional orchestration engine: dynamic agent selection, human plan approval when required, single controlled mutation owner, backend-only GitHub branch/commit/PR creation with idempotency, persisted `AgentRun`/`ToolCall`/`TaskStep`/`UsageRecord`, zero fabricated metrics, zero `--allow-empty` commits. |

### API & Worker Services (`services/`)
| Path | Classification | Notes |
|------|----------------|-------|
| `services/api/main.py` | REPLACE | Strict CORS allowlist (no wildcard regex with credentials), remove duplicate `/api/history`, remove unverified cross-tenant `/api/metrics` fallback, remove raw `/api/mcp/tools/call` bypass, update `/api/agents` & `/api/usage` to read real DB telemetry, wire rate limiting & graceful shutdown, make embedded worker opt-in (`RUN_EMBEDDED_WORKER`). |
| `services/api/dependencies.py` | REFACTOR | Verify token revocation (`jti`), enforce RBAC (`OrganizationRole`), tenant membership validation. |
| `services/api/routes/auth.py` | REPLACE | Fix Google OAuth signature/tokeninfo verification + `aud` check (no unverified JWT/email fallback!), add `/logout` token revocation, password validation, rate limiting. |
| `services/api/routes/github.py` | REFACTOR | Encrypt PAT tokens at rest, enforce CSRF state token verification on OAuth/App callback, fix `verify_github_signature(..., secret=...)`, handle webhook events & replay protection, support branch listing API. |
| `services/api/routes/tasks.py` | REPLACE | Remove duplicate unauthenticated SSE stream, add base branch selection, enqueue `QUEUED` tasks for durable worker (no host `BackgroundTasks` workflow execution), enforce RBAC, real `agent_runs` / `steps` / `events` endpoints. |
| `services/api/routes/approvals.py` | REFACTOR | Remove `/api/approvals/simulate`, support plan approval + execution approval resumption (`WAITING_FOR_PLAN_APPROVAL` -> `IMPLEMENTATION`, `WAITING_FOR_APPROVAL` -> `CREATING_BRANCH`), enforce RBAC. |
| `services/api/routes/repositories.py` | REFACTOR | Add `GET /api/repositories/{id}/branches`, tenant checks, pagination. |
| `services/api/routes/organizations.py` | REFACTOR | Enforce membership check on `GET /api/organizations/{org_id}`, add workspace policy & settings endpoints (`GET/PUT /api/settings/policies`, `GET /api/usage`). |
| `services/api/routes/pull_requests.py` | REFACTOR | Include `commit_sha`, `base_branch`, `head_branch`, sync support. |
| `services/api/routes/events.py` | KEEP | Secure authenticated SSE event stream (ensure it isn't shadowed!). |
| `services/worker/main.py` | REFACTOR | Atomic lease claiming across updated lifecycle states, configurable lease/heartbeat, graceful shutdown, stale-lease recovery, clean cancellation checks during execution. |

### Frontend (`apps/web/`)
| Path | Classification | Notes |
|------|----------------|-------|
| `apps/web/src/app/layout.tsx` & `globals.css` & `tailwind.config.js` | KEEP | Preserve AegisCode dark-cyan developer theme, typography, logo, and tokens. |
| `apps/web/next.config.js` | REFACTOR | Clean production API URL handling without localhost leaks in prod. |
| `apps/web/src/lib/api.ts` | REPLACE | Remove hardcoded `aegiscode-api.onrender.com` and fake `12450` token fallbacks; surface honest errors; add typed APIs for `/signup`, `/logout`, branches, agent runs, workspace policies, usage, and SSE. |
| `apps/web/src/components/AuthGuard.tsx` | REFACTOR | Allow public `/`, `/login`, `/signup`; route unauthenticated users to `/login`. |
| `apps/web/src/components/Navigation.tsx` | REFACTOR | Update nav items cleanly for the new product (remove `/evaluations`, link `/tasks/new`, `/agents`, `/settings`, `/history`, `/pull-requests`, `/approvals`, `/repositories`, `/dashboard`), ensure zero overflow on 390px-1440px. |
| `apps/web/src/components/Footer.tsx` | REFACTOR | Reflect actual runtime & sandbox health from `/ready` truthfully. |
| `apps/web/src/app/page.tsx` | REFACTOR | Keep visual identity; update copy to accurately describe AegisCode — AI Software Engineer (8 agents, OpenHands runtime, E2B sandbox, conditional routing, real PRs). |
| `apps/web/src/app/login/page.tsx` | REFACTOR | Clean login UX linking to `/signup` and `/onboarding`. |
| `apps/web/src/app/signup/page.tsx` | ADD | Dedicated registration page redirecting to `/onboarding`. |
| `apps/web/src/app/onboarding/page.tsx` | ADD | Guided workspace + GitHub App/PAT setup wizard. |
| `apps/web/src/app/dashboard/page.tsx` | REFACTOR | Show active/completed/failed tasks, open PRs, recent agent runs, repo connections, and real usage metrics (no fake placeholders). |
| `apps/web/src/app/repositories/page.tsx` | REFACTOR | Repository & branch inspection, pagination/sync, GitHub App & PAT connection flows. |
| `apps/web/src/app/tasks/page.tsx` | REFACTOR | Link to `/tasks/new`, real filters across new statuses, real repo names. |
| `apps/web/src/app/tasks/new/page.tsx` | ADD | Dedicated task creation route with repo + base branch selector, task description, acceptance criteria, constraints, and policy selection. |
| `apps/web/src/app/tasks/[id]/page.tsx` | REFACTOR | Display task description, repo & base/working branch, workflow state, dynamic agent timeline, execution events, implementation plan, changed files & unified diff, structured test cases/logs, security findings, review findings, approval controls, and real PR link. |
| `apps/web/src/app/approvals/page.tsx` | REFACTOR | Support both plan approvals and execution/PR approvals with diff/plan preview and real resume/reject feedback. |
| `apps/web/src/app/pull-requests/page.tsx` | REFACTOR | Show real PR number, branch, commit SHA, state, sync button. |
| `apps/web/src/app/history/page.tsx` | REFACTOR | Task & audit history with accurate repo names, commits, PRs, and filters. |
| `apps/web/src/app/agents/page.tsx` | REPLACE | Real agent configuration & actual MongoDB `agent_runs` telemetry (success rate, tokens, duration, recent runs, editable server-persisted config/model selection) — remove fictional `Aegis DeepReason v4` & fake tools! |
| `apps/web/src/app/settings/page.tsx` | REPLACE | Real backend-persisted workspace settings, policy toggles, GitHub management, security/session management (logout/revoke), and real `usage_records` consumption! |
| `apps/web/src/app/evaluations/page.tsx` | REMOVE | Obsolete page with fake hardcoded `12450` tokens / `$0.04` values; replaced by `/agents` telemetry + `/settings` usage. |
| `apps/web/src/app/activity/page.tsx` | REMOVE | Legacy redirect stub to `/history?tab=audit`. |
| `apps/web/src/app/workspace/page.tsx` | REMOVE | Redundant/buggy page displaying `active_tasks` as `"Open PRs"`; consolidated into `/onboarding` and `/settings`. |

### Tests & Documentation (`tests/`, `docs/`)
| Path | Classification | Notes |
|------|----------------|-------|
| `tests/unit/*`, `tests/integration/*`, `tests/e2e/*` | REFACTOR | Expand with comprehensive security, Google OAuth verification, RBAC, tenant isolation, webhook replay, LLM retry/fallback, tool validation, sandbox isolation, state machine, repair loop, idempotency, prompt injection, and workflow scenario tests. |
| `docs/FINAL_PRODUCTION_*`, `docs/PRODUCTION_*` (6 files) | REMOVE | Outdated/contradictory reports containing inaccurate `PASS` claims for stubbed agents. |
| `docs/DESIGN.md`, `docs/EVALUATION.md`, `docs/A2A.md`, `docs/MCP.md`, `docs/OBSERVABILITY.md`, `docs/AGENTS.md`, `docs/API.md`, `docs/DECISIONS.md`, `docs/THREAT_MODEL.md` | REPLACE | Consolidate into the canonical Phase 16 documentation suite (`README.md`, `PROJECT_AUDIT.md`, `ARCHITECTURE.md`, `ARCHITECTURE_DECISIONS.md`, `IMPLEMENTATION_PLAN.md`, `CLEANUP_PLAN.md`, `SECURITY.md`, `ENVIRONMENT_AUDIT.md`, `DEPLOYMENT.md`, `TESTING.md`, `PRODUCTION_READINESS_REPORT.md`). |
