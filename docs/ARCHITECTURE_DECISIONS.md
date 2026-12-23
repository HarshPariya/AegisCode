# AegisCode — Architecture Decision Records (ADRs)

This document records the core architectural decisions for **AegisCode — AI Software Engineer**, including the mandatory evaluation and selection of the primary coding agent runtime.

---

## ADR-001: Primary Coding Agent Runtime — OpenHands SDK (`openhands-sdk`) vs. Claude Code (`claude-agent-sdk`)

### Context
Phase 3 requires evaluating **Claude Code** and **OpenHands** as the coding agent runtime and selecting one primary runtime based on official SDK availability, licensing, commercial usage terms, pricing, authentication model, LLM provider flexibility, and production deployment compatibility (Render Worker + isolated E2B cloud micro-VMs).

### Candidates Evaluated

#### Option A: Claude Code (`claude-agent-sdk`)
- **Official Interface:** Python package `claude-agent-sdk` (wraps the Claude Code CLI/engine subprocess over `stdio`) and TypeScript `@anthropic-ai/claude-code`.
- **Licensing & Usage Terms:** Governed by Anthropic Commercial Terms of Service. End-user `claude.ai` consumer/Pro/Max subscriptions **cannot** be routed or proxied for third-party multi-tenant SaaS execution; programmatic SaaS use requires an official Anthropic API key (`ANTHROPIC_API_KEY`) or enterprise cloud billing via Amazon Bedrock, Google Vertex AI, or Microsoft Azure AI Foundry.
- **LLM Provider Lock-in:** Restricted exclusively to Anthropic Claude models. Does not natively execute against Groq (`llama-3.3-70b-versatile`, `openai/gpt-oss-20b`), OpenAI, or Google Gemini APIs without third-party proxy translation.
- **Production Deployment Compatibility:** Each active session spawns a bundled CLI subprocess inside the worker host (~1 CPU and 1+ GiB RAM per active session) that assumes local workspace tool access unless containerized per session. On Render Starter/Standard workers (memory-constrained) and E2B micro-VM remote sandboxes, running a heavy local subprocess per task creates memory pressure and forces filesystem/shell bridging back to E2B.

#### Option B: OpenHands (`openhands-sdk`)
- **Official Interface:** Official PyPI package `openhands-sdk` (MIT License), providing strongly-typed Pydantic `Action`, `Observation`, `ToolExecutor`, `ToolDefinition`, `LLM`, `Agent`, and `Conversation` primitives.
- **Licensing & Usage Terms:** **MIT License** — permissive open-source license with zero commercial SaaS restrictions or seat-licensing ambiguity.
- **Authentication & Pricing:** Uses standard server-side LLM API credentials (`CODER_RUNTIME_API_KEY` or `MODEL_API_KEY`) directly against official model provider APIs; zero separate SDK runtime fee beyond underlying LLM API token billing.
- **LLM Provider Independence:** Model-agnostic via LiteLLM / configurable provider strings (`groq/...`, `gemini/...`, `openai/...`, `anthropic/...`), aligning directly with AegisCode's configurable `ModelGateway` and existing Groq primary + Gemini fallback credentials.
- **Production Deployment Compatibility:** Pure-Python `py3-none-any` package (`Python >= 3.12`) with clean decoupling between the LLM reasoning loop (`Agent`/`Conversation`) and execution tools (`ToolExecutor`). Every file read, file write, diff, and test/lint command can be bound via custom `ToolDefinition` executors straight to AegisCode's isolated `SandboxProvider` (E2B micro-VM in production, Docker in local dev), ensuring zero untrusted code executes inside the Render API or Worker container.

### Decision
**Select OpenHands (`openhands-sdk`) as the primary coding runtime (`CODER_RUNTIME=openhands`), wrapped behind an internal `CoderRuntime` interface (`runtimes/base.py`, `runtimes/openhands_runtime.py`).**

### Rationale & Safeguards
1. **Commercial & Licensing Clarity:** MIT-licensed SDK avoids consumer-subscription terms violations and supports commercial multi-tenant SaaS hosting.
2. **Multi-Provider Support:** Works seamlessly with Groq, Gemini, OpenAI, and Anthropic using server-side API keys, with automatic fallback to AegisCode's `ModelGateway` on provider failure or timeout.
3. **Strong Sandbox Isolation:** OpenHands `ToolDefinition` / `ToolExecutor` binds directly to `E2BSandboxProvider` / `LocalDockerSandbox`, guaranteeing customer repository code never touches the Render worker host.
4. **Honest Telemetry:** Every OpenHands conversation turn and tool invocation emits real token usage (`input_tokens`, `output_tokens`), latency, and tool arguments/results persisted to MongoDB `agent_runs`, `tool_calls`, and `usage_records`.
5. **Fallback / Extensibility:** The `CoderRuntime` abstraction keeps runtime selection configurable via `CODER_RUNTIME` (`openhands` primary, with deterministic tool-loop fallback using `ModelGateway` only if configured provider doesn't support LiteLLM routing, never fabricating edits).

---

## ADR-002: Control Plane & Execution Separation (Render API + Render Worker + E2B Micro-VMs)

- **Context:** Running untrusted repository tests/builds or long-running workflows inside FastAPI HTTP handlers causes request timeouts, host compromise, and race conditions across multiple web workers (`--workers 2`).
- **Decision:**
  1. FastAPI (`services/api`) acts purely as the authenticated control plane: creates `CREATED`/`QUEUED` tasks in MongoDB, serves status/diffs/SSE, manages GitHub OAuth/App/Webhooks, and records human approvals.
  2. Standalone Durable Worker (`services/worker/main.py`) polls MongoDB atomically via `find_one_and_update` with lease locking (`locked_by`, `heartbeat_at`), stale-lease recovery, and bounded retries. Embedded worker in API is disabled in production (`RUN_EMBEDDED_WORKER=false`) and opt-in only for single-process local dev.
  3. All untrusted code cloning, file inspection, edits, linting, and testing execute inside **E2B Cloud Micro-VMs** (`SANDBOX_PROVIDER=e2b`) in production. Production fails **closed** (`SecurityBlockError`) if E2B credentials/runtime are unavailable.
- **Consequences:** Tasks survive browser closure, API restarts, and worker crashes; zero customer code executes on API or Worker hosts.

---

## ADR-003: Zero-Credential Sandbox Git Strategy

- **Context:** Embedding a GitHub PAT or installation token inside `git clone https://x-access-token:...` inside a customer sandbox exposes that token to untrusted `pytest` / `npm test` scripts via `.git/config` or `git remote -v`.
- **Decision:**
  - The control plane / worker host downloads the repository archive (or clones in host memory/temp outside sandbox and strips `.git` credentials) and populates the sandbox working tree **without any GitHub credentials inside the sandbox**.
  - Inside the sandbox, git is initialized locally from the base snapshot purely for generating clean unified diffs (`git diff`) and running tests safely with `SANDBOX_ALLOW_INTERNET=false` by default.
  - Once verified and approved, the **control plane** reads the verified diff/modified/deleted files from the sandbox and creates the task branch, commit, and Pull Request via authenticated HTTPS GitHub REST API (`GitHub Git Database API` + `Pulls API`) — detecting stale base branches and preventing duplicate branches/PRs via idempotency keys.
- **Consequences:** Untrusted code running in the sandbox can never exfiltrate GitHub App keys or user PAT tokens.

---

## ADR-004: Database Architecture (MongoDB Atlas + Motor + Schema Indexes)

- **Context:** AegisCode requires durable state persistence for multi-tenant workspaces, tasks, steps, events, agent runs, tool calls, approvals, pull requests, usage records, revoked tokens, webhook deliveries, and audit logs.
- **Decision:** Retain MongoDB Atlas with `motor` async driver, enforce strict `organization_id` scoping on all tenant collections, encrypt sensitive stored credentials (`github_installations.access_token`) at rest using Fernet (AES-128-CBC + HMAC-SHA256) derived from `ENCRYPTION_KEY` / `SECRET_KEY`, and create explicit indexes on startup via `ensure_indexes()`.

---

## ADR-005: Frontend Architecture & Theme Preservation (Next.js 15 App Router + TypeScript)

- **Context:** Preserve the existing AegisCode dark-cyan developer identity (`#080b11` background, `#0d1321` surface, `#1e2d45` border, `#06b6d4` brand cyan, Inter + JetBrains Mono, Aegis shield icon) while transforming routes and removing fake UI data.
- **Decision:** Implement all 14 required App Router routes (`/`, `/login`, `/signup`, `/onboarding`, `/dashboard`, `/repositories`, `/tasks`, `/tasks/new`, `/tasks/[id]`, `/approvals`, `/pull-requests`, `/history`, `/agents`, `/settings`), strictly backed by real backend endpoints, surfacing explicit loading, empty, and failure states without fabricated fallbacks.
