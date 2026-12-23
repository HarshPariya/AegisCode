# AegisCode — Safe Cleanup Plan

**Backup Location (gitignored):** `.aegiscode_backup/`
Before deleting or replacing any files, backups of `.env`, `apps/web/.env.local`, `.env.example`, `.env.production.template`, `render.yaml`, `package.json`, `requirements.txt`, `scratch/`, `docs/`, and deprecated frontend pages were created in `.aegiscode_backup/`.

---

## Items Scheduled for Removal (`REMOVE`)

1. **`scratch/`** (all 11 prior ad-hoc debug scripts: `check_github_pr.py`, `check_mongodb_evidence.py`, `cleanup_fake_prs.py`, `inspect_task.py`, `production_audit.py`, `test_approval_resumption.py`, `test_concurrent_load.py`, `test_e2e_workflow.py`, `test_git_push_verified.py`, `test_llm_sandbox_config.py`, `test_real_task.py`) — replaced by structured tests in `tests/`.
2. **`workspaces/`** — stale empty local workspace directory (created dynamically by dev sandbox only when needed).
3. **`run_api.bat`** — redundant legacy script superseded by `run_api.ps1`.
4. **`sandbox/remote/remote_sandbox.py`** — unimplemented `NotImplementedError` stub (`RemoteSandboxProvider`).
5. **Obsolete Frontend Routes:**
   - `apps/web/src/app/evaluations/page.tsx` — obsolete page displaying hardcoded fallback values (`12450` tokens, `$0.04`).
   - `apps/web/src/app/activity/page.tsx` — legacy redirect stub to `/history?tab=audit`.
   - `apps/web/src/app/workspace/page.tsx` — obsolete duplicate workspace page displaying `active_tasks` as `"Open PRs"`, superseded by `/onboarding` and `/settings`.
6. **Obsolete / Contradictory Docs (`docs/`):**
   - `docs/FINAL_PRODUCTION_READINESS_REPORT.md`
   - `docs/FINAL_PRODUCTION_RELEASE_REPORT.md`
   - `docs/FINAL_PRODUCTION_RELEASE_VERIFICATION.md`
   - `docs/FINAL_RELEASE_GATE_REPORT.md`
   - `docs/PRODUCTION_AUDIT_REPORT.md`
   - `docs/PRODUCTION_RELEASE_VERIFIED_REPORT.md`
   - `docs/DECISIONS.md` (superseded by `docs/ARCHITECTURE_DECISIONS.md`)
   - `docs/DESIGN.md`, `docs/EVALUATION.md`, `docs/A2A.md`, `docs/MCP.md`, `docs/OBSERVABILITY.md`, `docs/THREAT_MODEL.md`, `docs/AGENTS.md`, `docs/API.md` (consolidated into the canonical Phase 16 documentation suite: `README.md`, `ARCHITECTURE.md`, `ARCHITECTURE_DECISIONS.md`, `SECURITY.md`, `DEPLOYMENT.md`, `TESTING.md`, `PRODUCTION_READINESS_REPORT.md`, `ENVIRONMENT_AUDIT.md`, `PROJECT_AUDIT.md`, `IMPLEMENTATION_PLAN.md`, `CLEANUP_PLAN.md`).
7. **Dead / Unsafe API Routes (inside `services/api/`):**
   - Duplicate `/api/history` in `services/api/main.py`
   - Unauthenticated `/api/tasks/{id}/events/stream` in `services/api/routes/tasks.py`
   - Fake `/api/approvals/simulate` in `services/api/routes/approvals.py`
   - Unrestricted `POST /api/mcp/tools/call` HTTP shell bypass in `services/api/main.py`
   - Cross-tenant fallback queries in `main.py`, `workflow.py`, `tasks.py`, and `repository_repository.py`.

---

## Items Preserved (`KEEP` / `REFACTOR`)
- Dark-cyan visual design tokens (`tailwind.config.js`, `globals.css`, `public/` brand icons & manifest).
- Working MongoDB Motor async base layer (`database/connection.py`, `database/models/base.py`, `database/repositories/base.py`).
- Bcrypt password hashing & JWT core (`packages/shared/auth.py`).
- `E2BSandboxProvider` and `LocalDockerSandbox` core drivers (`sandbox/`).
- `DurableWorker` atomic MongoDB lease-locking pattern (`services/worker/main.py`).
- `GitHubAppClient` core JWT + paginated repository listing (`integrations/github/client.py`).
- Workspace IDE/GSD support files (`.agents/`, `.agent/`, `.gemini/`, `PROJECT_RULES.md`, `model_capabilities.yaml`, `adapters/`, `.gsd/`).
