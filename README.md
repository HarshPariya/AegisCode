# AegisCode — AI Software Engineer

**AegisCode** (`v2.0.0`) is a production-oriented autonomous AI software engineering and Full Repository Health Audit platform. Developers connect an authorized GitHub repository, choose a base branch, run read-only health audits (`audit_only`), autonomous repair audits (`audit_and_fix`), or targeted engineering tasks with acceptance criteria and guardrails, and review verified diffs and tests before Human-Approved GitHub Pull Request creation.

---

## Core Agent Workflow

1. **Authenticate & Connect GitHub:** Users register/sign in (`JWT + bcrypt` / verified Google OAuth), provision an isolated workspace organization, and connect a GitHub App installation or Fernet-encrypted Personal Access Token.
2. **Task Intake:** Developer selects an authorized repository, base branch (fetched live from GitHub), acceptance criteria, constraints, and approval policy (`standard`, `strict`, or `auto_approve_low_risk`).
3. **Conditional Multi-Agent Orchestration (`AegisWorkflowRunner`):**
   - **Supervisor Agent:** Classifies complexity and risk (`docs_only`, `small_bug_fix`, `new_feature`, `security_or_auth`, `high_risk_infra`), selects the minimal required agent team, allocates token/time budgets, and validates final evidence before GitHub mutation.
   - **Repository Researcher Agent:** Explores the sandboxed workspace read-only to identify languages, frameworks, dependencies, test commands, and prompt-injection warnings.
   - **Planner Agent:** Produces file-scoped steps, compatibility risks, and required test commands. Pauses at `WAITING_FOR_PLAN_APPROVAL` when policy requires.
   - **Coder Agent (`OpenHandsCoderRuntime` / `ModelGatewayCoderRuntime`):** Single controlled mutation owner operating strictly through `SandboxProvider` (E2B micro-VM in production; Docker/local workspace in dev) and scoped MCP tool allowlists.
   - **Tester Agent:** Runs `python -m pytest` (falling back cleanly to `python -m unittest discover` when `pytest` is absent or `compileall` when no test files exist), `ruff` (when configured), `npm test`, `tsc --noEmit`, and `npm run lint` inside the sandbox, capturing real exit codes and counts.
   - **Repair Agent:** Bounded retry loop (`max_repair_attempts`) that diagnoses real stderr/test failures and re-runs verification.
   - **Security Agent:** Scans diffs for leaked secrets, prompt injection, SSRF, command injection, unsafe deserialization, and path traversal. Fails closed into `BLOCKED`.
   - **Code Reviewer Agent:** Independently evaluates the unified diff against acceptance criteria and detects unrelated edits.
4. **Human Approval Gate (`WAITING_FOR_APPROVAL`):** Persists approval requests in MongoDB and resumes durable worker execution at `CREATING_BRANCH` upon approval (or cancels cleanly upon rejection).
5. **Verified GitHub Delivery:** Hydrates changes cleanly via GitHub Git Data API, verifies stale-base safety, forbids pushing directly to base branches, commits, opens an idempotent Pull Request, and persists the real PR number, URL, and commit SHA.

---

## Architecture Overview

| Layer | Technology | Entrypoint / Module |
|---|---|---|
| **Frontend** | Next.js 15 App Router, TypeScript, Tailwind CSS | `apps/web/` |
| **Control Plane API** | Python, FastAPI, Pydantic v2 | `services/api/main.py` |
| **Durable Worker** | Async MongoDB lease & heartbeat worker | `services/worker/main.py` |
| **Orchestration** | Validated state machine & conditional runner | `orchestration/` |
| **Coding Runtime** | Official `openhands-sdk` (primary ADR-001) + `ModelGateway` | `runtimes/` |
| **LLM Gateway** | Multi-provider (`groq`, `openai`, `gemini`, `anthropic`) | `integrations/llm/gateway.py` |
| **Sandbox Engine** | Fail-closed E2B micro-VM (prod), Docker / Local (dev) | `sandbox/` |
| **MCP Gateway** | Strict schema-validated tool gateway (`integrations/mcp/`) | `integrations/mcp/server.py` |
| **Database** | MongoDB Atlas via Motor (`tz_aware=True`, auto-indexes) | `database/` |
| **GitHub Integration** | GitHub App JWT/installations, encrypted PATs, HMAC webhooks | `integrations/github/` |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md) for deep technical details.

---

## Prerequisites

- **Python:** 3.12+ (developed/verified on 3.14; Render targets 3.12.7)
- **Node.js:** 20+ / 22+ and npm 10+
- **Database:** MongoDB Atlas cluster URI (or local MongoDB for dev)
- **LLM API Key:** Groq, OpenAI, Anthropic, or Gemini (`MODEL_API_KEY`)
- **Sandbox Provider (Production):** E2B account & `E2B_API_KEY` (Docker optional for local dev)
- **GitHub Connection:** GitHub App credentials OR scoped Personal Access Token

---

## Environment Configuration

Copy `.env.example` to `.env` (backend root) and configure `apps/web/.env.local` for frontend development:

```powershell
Copy-Item .env.example .env
```

Key categories (full audit in [docs/ENVIRONMENT_AUDIT.md](docs/ENVIRONMENT_AUDIT.md)):
- `ENVIRONMENT`, `SECRET_KEY`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, `ENCRYPTION_KEY_PREVIOUS`, `ALLOWED_ORIGINS`
- `MONGODB_URI`, `MONGODB_DATABASE` (27 indexed collections)
- `MODEL_PROVIDER`, `MODEL_NAME`, `MODEL_API_KEY`, `MODEL_FALLBACK_PROVIDER`, `MODEL_FALLBACK_NAME`, `MODEL_FALLBACK_API_KEY`
- `CODER_RUNTIME=openhands`, `CODER_RUNTIME_TIMEOUT`, `CODER_RUNTIME_MAX_RETRIES`, `MAX_CRASH_RECOVERIES`
- `SANDBOX_PROVIDER` (`e2b` in production; `local_process` / `local_docker` in dev), `E2B_API_KEY`, `SANDBOX_ALLOW_NETWORK=false`
- `GITHUB_APP_ID`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_PRIVATE_KEY`, `GITHUB_WEBHOOK_SECRET`
- `NEXT_PUBLIC_API_URL` (public only; never put secrets in `NEXT_PUBLIC_*`)

---

## Local Development

### 1. Install Dependencies

```powershell
python -m pip install -r requirements.txt
Push-Location apps\web; npm install; Pop-Location
```

### 2. Run API, Durable Worker & Frontend

**Recommended (Windows — Launches API, Worker & Frontend in persistent terminals):**

```powershell
.\start_aegiscode.ps1
# or via root npm scripts:
npm run dev:all
```

Or open three terminals manually from the repository root:

```powershell
# Terminal 1 — FastAPI Control Plane (or run .\run_api.ps1)
python -m uvicorn services.api.main:app --host 0.0.0.0 --port 8000 --reload

# Terminal 2 — Durable Background Worker (or run .\run_worker.ps1)
python -m services.worker.main

# Terminal 3 — Next.js Frontend (or run .\run_web.ps1)
Push-Location apps\web; npm run dev; Pop-Location
```

Helper scripts included: `.\start_aegiscode.ps1`, `.\run_api.ps1`, `.\run_worker.ps1`, and `.\run_web.ps1`. Health probes:
- `GET http://localhost:8000/health`
- `GET http://localhost:8000/ready`

---

## Tests & Quality Checks

```powershell
# Backend lint & typecheck
python -m ruff check agents/ database/ integrations/ orchestration/ packages/ runtimes/ sandbox/ scripts/ services/ tests/
python -m mypy --ignore-missing-imports agents database integrations orchestration packages runtimes sandbox scripts services

# Backend automated unit, integration, and E2E tests (aegiscode_test DB)
python -m pytest tests/unit tests/integration tests/e2e -v --tb=short

# Frontend TypeScript check, ESLint & production build
Push-Location apps\web; npx tsc --noEmit; npm run lint; npm run build; Pop-Location
```

---

## GitHub App, OpenHands Runtime & E2B Sandbox Setup

- **GitHub App:** Create an App in GitHub Developer Settings with `Contents: Read & Write` and `Pull requests: Read & Write`. Set Callback URL to `<FRONTEND_URL>/repositories` and Webhook URL to `<BACKEND_URL>/api/github/webhooks`. Configure `GITHUB_APP_ID`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_PRIVATE_KEY`, and `GITHUB_WEBHOOK_SECRET`. (Single-developer workspaces can also use an encrypted PAT via `/repositories` or `/onboarding`.)
- **Coding Runtime:** Powered by `openhands-sdk` (`CODER_RUNTIME=openhands`). Routes all tools cleanly through AegisCode's `SandboxProvider`. If operating under tight free-tier TPM quotas (e.g., 8k TPM), `CODER_RUNTIME=model_gateway` is also supported.
- **Sandbox (E2B):** Obtain an E2B API key, set `SANDBOX_PROVIDER=e2b`, `E2B_API_KEY`, and keep `SANDBOX_ALLOW_NETWORK=false`. Production fails closed if E2B isolation cannot be initialized.

---

## Deployment

Render (`render.yaml`) deploys `aegiscode-api` (`RUN_EMBEDDED_WORKER=false`) and `aegiscode-worker` separately alongside Vercel (`apps/web/vercel.json`) and MongoDB Atlas. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) and [docs/PRODUCTION_READINESS_REPORT.md](docs/PRODUCTION_READINESS_REPORT.md).
