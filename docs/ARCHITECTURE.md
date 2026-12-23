# AegisCode — System Architecture

## 1. Service Boundaries & Topology

AegisCode separates user interaction, API orchestration, durable execution, and untrusted repository computation across four distinct boundaries:

1. **Web Client (`apps/web` — Next.js 15 App Router):**
   - Renders landing, auth, onboarding, dashboard, repository browser, task creation & inspection, approval center, pull requests, agent telemetry, history, and governance settings.
   - Communicates exclusively via HTTPS JSON + authenticated Server-Sent Events (`/api/tasks/{id}/events/stream`) to FastAPI (`NEXT_PUBLIC_API_URL`). Zero secrets or direct database credentials exist in the browser bundle.
2. **Control Plane API (`services/api/` — FastAPI):**
   - Handles authentication (`bcrypt` + JWT with unique `jti`), token revocation (`revoked_tokens`), verified Google OAuth, strict tenant RBAC (`require_org_role`), GitHub App & PAT synchronization, HMAC webhook verification + replay checks (`webhook_deliveries`), task queueing, approval transitions, and readiness telemetry (`/health`, `/ready`).
   - Does **not** run long-lived workflows on HTTP requests (`RUN_EMBEDDED_WORKER=false` in production).
3. **Durable Background Worker (`services/worker/main.py`):**
   - Polls MongoDB (`tasks`) and atomically acquires claims using `find_one_and_update` on `QUEUED`, `CREATED`, or stale-lease in-progress tasks (`locked_by=None` or `heartbeat_at < stale_threshold`).
   - Emits periodic heartbeats (`HEARTBEAT_INTERVAL_SECONDS=5`) and releases locks cleanly on completion, pause (`WAITING_FOR_PLAN_APPROVAL` / `WAITING_FOR_APPROVAL`), or crash recovery.
4. **Isolated Execution Sandbox (`sandbox/` — E2B in Production):**
   - Ephemeral remote micro-VMs (`E2BSandboxProvider`) with network disabled by default (`allow_internet=False`) and zero host/control-plane credentials mounted.
   - All codebase files are hydrated into the sandbox via authenticated backend API archive download (`GitHubAppClient.download_archive_files`) without injecting GitHub tokens into sandbox `git` config or environment variables.
   - `SANDBOX_PROVIDER=e2b` is strictly enforced in production (`ENVIRONMENT=production` fails closed on misconfiguration).

---

## 2. Validated Workflow State Machine

Both standard engineering tasks (`engineering_task`) and Full Repository Health Audits (`full_repository_health_audit` in `audit_only` or `audit_and_fix` mode) enforce `VALID_TRANSITIONS`. In `audit_only`, coding/repair/branch/PR stages are omitted so zero repository mutations occur.

```
CREATED -> QUEUED -> REPOSITORY_ANALYSIS -> PLANNING
  |-- (requires plan approval) --> WAITING_FOR_PLAN_APPROVAL -- (approve) --> IMPLEMENTATION
  '-- (direct) -------------------------------------------------------------> IMPLEMENTATION

IMPLEMENTATION -> TESTING
  |-- (test failure & repair_count < max_repairs) --> REPAIRING -> TESTING
  '-- (tests pass or skipped for docs_only) -------> SECURITY_REVIEW -> CODE_REVIEW

CODE_REVIEW
  |-- (requires execution approval) --> WAITING_FOR_APPROVAL -- (approve) --> CREATING_BRANCH
  '-- (auto-approved low risk) ---------------------------------------------> CREATING_BRANCH

CREATING_BRANCH -> COMMITTING -> CREATING_PULL_REQUEST -> COMPLETED
```

Terminal states reachable on cancellation, policy block, or exhausted failures:
- `COMPLETED` (immutable)
- `FAILED` (recoverable via `retry` -> `QUEUED`)
- `BLOCKED` (security/policy block; recoverable via `retry` -> `QUEUED`)
- `CANCELLED` (user or reviewer rejection; recoverable via `retry` -> `QUEUED`)

---

## 3. Conditional 8-Agent Roster & Checkpointing

`SupervisorAgent` classifies every task (`docs_only`, `small_bug_fix`, `new_feature`, `security_or_auth`, `high_risk_infra`) and constructs a minimal agent roster:
- **Docs-only:** `Researcher -> Planner (minimal) -> Coder -> Reviewer` (no unnecessary test loops)
- **Small bug fix:** `Researcher -> Planner -> Coder -> Tester -> (Repair if failing) -> Reviewer`
- **New feature:** Full team including `SecurityAgent`
- **Auth / Security / High-Risk Infra:** Mandatory pre-implementation `SecurityAgent.audit_plan`, strict plan approval when configured, and mandatory post-coding `SecurityAgent` + execution approval gate.

All intermediate plans, research, diffs (`staged_files` + `deleted_files` in `task_artifacts`), test results, security audits, peer reviews, `AgentRun`, `ToolCall`, `TaskStep`, and `UsageRecord` documents persist in MongoDB so workflow resume after human approval (`IMPLEMENTATION` or `CREATING_BRANCH`) reconstructs exact state cleanly even after worker restarts.

---

## 4. Coding Runtime & LLM Gateway Architecture

- **Primary Coding Runtime (`OpenHandsCoderRuntime`):** Uses `openhands-sdk` (`LLM`, `Agent`, `Conversation`, typed `Action` + `SandboxObservation` subclasses) with 6 sandbox-bridged tools (`SandboxListTool`, `SandboxReadTool`, `SandboxWriteTool`, `SandboxDeleteTool`, `SandboxSearchTool`, `SandboxCommandTool`). No OpenHands default host shell tool is exposed.
- **Secondary Coding Runtime (`ModelGatewayCoderRuntime`):** Structured JSON edit/command loop directly over `ModelGateway`, configurable via `CODER_RUNTIME=model_gateway`.
- **LLM Gateway (`integrations/llm/gateway.py`):** Handles provider dispatch (`groq`, `openai`, `gemini`, `anthropic`), `Retry-After` & exponential backoff on `429`/`502`/`503`/`504`/timeouts, fallback failover across configured providers, per-task token budgets, Pydantic schema validation, and USD cost accounting via `MODEL_PRICING_PER_1M`.

---

## 5. Database Schema (MongoDB Atlas)

### Core 19 Platform Collections
- `users`, `organizations`, `memberships` (unique tenant/user constraints)
- `github_installations` (unique `(organization_id, installation_id)`, Fernet `enc:v1:` `access_token`)
- `repositories` (unique `(organization_id, full_name)`)
- `tasks`, `task_steps`, `task_events`, `task_artifacts`
- `agent_runs`, `tool_calls`, `usage_records`
- `approvals`, `pull_requests`, `audit_logs`
- `workspace_policies`, `agent_configs`
- `revoked_tokens` (TTL index on `expires_at`)
- `webhook_deliveries` (unique `delivery_id` + 7-day TTL index on `received_at`)

### Repository Health Audit Collections (8 Collections — Total: 27)
- `repository_audits`, `repository_audit_files`, `audit_findings`, `audit_root_causes`
- `audit_repair_plans`, `audit_repair_executions`, `audit_verification_results`, `audit_summaries`
