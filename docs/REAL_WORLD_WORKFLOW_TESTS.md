# AegisCode — Real-World Workflow & Autonomous Engineering Verification

**Verification Date:** 2026-12-17

**Database:** Isolated MongoDB Atlas `aegiscode_audit_test` (zero production `aegiscode` records modified)

**Sandbox:** Live E2B custom cloud micro-VM template **`aegiscode-sandbox-v1`** (`template_id=gyqshuhvrr6d4shq1bb0`, `allow_network=False`)

**Models & Runtimes:** Primary `groq/openai/gpt-oss-20b`, Fallback `gemini/gemini-3.1-flash-lite-preview`, Primary Runtime `OpenHandsCoderRuntime` (SDK `1.71.1`), Secondary Runtime `ModelGatewayCoderRuntime`

**GitHub Transport Note:** Loopback GitHub REST server (`127.0.0.1`) handled GitHub zipball, Blobs/Trees/Commits/Refs, and Pulls endpoints for `Stage B`. Live `github.com` disposable-repo branch/commit/PR execution (`REM-02`) remains **`BLOCKED`** without operator-supplied repo + fine-grained PAT.

---

## 1. Stage A — Live Provider, Runtime & Custom E2B Template Verification (`task-594`)

Executed via `verify_real_phase6.py` against live external APIs and E2B `aegiscode-sandbox-v1`:

1. **Primary LLM (`groq/openai/gpt-oss-20b`):**
   - Text completion (`AEGIS_GROQ_OK`): `136` tokens.
   - Structured classification (`small_bug_fix`): `1010` tokens.
   - Native tool invocation (`echo_ping`): `1` tool call, `1.99s`.
2. **Fallback LLM (`gemini/gemini-3.1-flash-lite-preview`):**
   - Text completion (`AEGIS_GEMINI_OK`): `19` tokens; structured classification (`docs_only`): `623` tokens, `1.64s`.
3. **Controlled Failover (`Scenario 9` provider failover):**
   - Forced Groq `404` on invalid primary model -> routed cleanly to `gemini/gemini-3.1-flash-lite-preview` (`FAILOVER_OK`, `13` tok, `$0.000002`, `0.59s`).
   - *Live quota note:* During heavy Stage B execution (`2026-12-17 16:27 IST`), the test Groq key hit its `100` RPD daily tier limit (`429 requests per day: Limit 100, Used 100`) and automatically failed over to Gemini; `BUG-12` then eliminated the `3 x 30s` sleep on RPD exhaustion (verified in `test_bug12_daily_rpd_429_fails_over_without_sleeping`).
4. **Live E2B Custom Template `aegiscode-sandbox-v1` Isolation & Multi-Language Tooling (`REM-07`):**
   - Host env check inside micro-VM: `LEAKED: []`, network egress (`allow_network=False`): `NET_BLOCKED: URLError`.
   - Python project (`test_calc.py`): `TestingAgent` discovered `["test_calc.py"]`, ran `python -m pytest -v --tb=short` (`2/2 passed`) and `mypy .` (`typecheck_passed: true`).
   - Node.js project (`math.test.mjs`): `TestingAgent` discovered `["math.test.mjs"]`, ran `node --test math.test.mjs` (`1/1 passed`) and `tsc --noEmit` (`typecheck_passed: true`).
5. **Live Coding Runtimes in E2B:**
   - `OpenHandsCoderRuntime`: edited `calc.py` (`7` tool calls, `45,960` in / `786` out tok, `pytest` exit `0`, `33.72s`).
   - `ModelGatewayCoderRuntime`: edited `math_ops.py` & `test_math_ops.py` (`6` tool calls, `8,292` in / `477` out tok, `pytest` exit `0`, `16.52s`).

---

## 2. Stage B — Live Full-Pipeline Engineering Scenarios (`task-704`, `stage_b_report.json`)

All runs below executed through `DurableWorker` + `AegisWorkflowRunner` + live E2B `aegiscode-sandbox-v1` + live Groq/Gemini + Atlas `aegiscode_audit_test` + loopback GitHub (`audit-org/demo-154c5999`, base commit `d4eef77570cba87e65b686d4a1ad28bd0c2ec8aa`):

| Scenario | Task ID | Classification / Policy | Agents Executed (`provider` / `tokens`) | Changed Files & Tests | Outcome & Delivery Evidence |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Documentation-only** | `0ce7c9b9-d6ce-44f7-9066-fb81d7d9d96e` | `docs_only` (`[researcher, coder, reviewer]`) | `supervisor` (groq `1161`), `researcher` (groq `1233`), `planner` (`skipped`/`none`), `coder` (`openhands:gemini` `35638`, `5` tools), `reviewer` (groq `1132`) | `README.md` (`1` file); tests skipped by policy | **`COMPLETED`**, PR `#1`, commit `efe4b9b65130118cf466087607c5c215b19ea6b8`, `39,164` tok (`$0.003632`), `18` org-scoped events (`recovery_count=0`) |
| **2. Small bug fix** | `7f8421be-6b88-49fb-bd0d-8de55dccccd7` | `small_bug_fix` | `supervisor`, `researcher`, `planner`, `coder` (`openhands:gemini` `83153`, `12` tools), `tester` (`sandbox`, `0` tok), `security`, `reviewer` | `calc.py`; `python -m pytest -v --tb=short` -> **`2/2 PASS`** | **`COMPLETED`**, PR `#2`, commit `8e95ccc05d045208291821a40eb2c7cda160dd7f`, `89,106` tok (`$0.007657`), `25` org-scoped events |
| **3. New feature + Config Overrides & Gate Lock (`REM-05`)** | `c50db6b0-24d5-4ecc-a1ef-23e5bcace307` | `new_feature` (`researcher` disabled; `planner` Gemini `T=0.1`; `PUT /api/agents/security` disable -> **`400`**) | `supervisor`, `researcher` (`skipped`), `planner` (`gemini`, `T=0.1`, `1476`), `coder` (`39944`, `6` tools), `tester`, `security`, `reviewer` (`BUG-08` fixed) | `calc.py`, `test_calc.py`; `python -m pytest -v --tb=short` -> **`3/3 PASS`** | **`COMPLETED`**, PR `#3`, commit `b560f02ce04332c1807a22ec2ac467ca1a62f7cb`, `44,635` tok (`$0.003808`), `effective_agent_configs` persisted |
| **4. Real repair loop** | `df38d4dd-1c73-4eba-9b11-04e54810e17b` | `small_bug_fix` (`seeded_initial_bug` broken `mul`) | `tester #1` (**`failed`**), `repair` (`gemini` `584`, `157.49s`, `14` total tools), `tester #2` (**`completed`**), `security`, `reviewer` | `calc.py`, `pytest.ini`; re-run `python -m pytest -v --tb=short` -> **`1/1 PASS`** | **`COMPLETED`**, PR `#4`, commit `ab31cf3cfd64e86a3b8e0eb42dc3df74cf41c584`, `retry_count=1`, **`recovery_count=0`** |
| **5. Human Approval Enforcement** | `1f746fae-eefc-4c85-8abe-ffe063778a62` | `docs_only` (`require_approval_for_pull_requests=true`) | Paused **`WAITING_FOR_APPROVAL`**; direct `/execute` bypass rejected **`409`**; `/approve` **`200`** -> resumed | `README.md` (`4` tools) | **`COMPLETED`**, PR `#5`, commit `69e7bccbedbfe740da9163d3908579f5326a61f3`, `29,896` tok (`recovery_count=0`) |
| **6. Security-sensitive Plan Gate + Reject** | `d2fd9795-8a24-481b-9742-619c9c31b574` | `security_or_auth` (`WAITING_FOR_PLAN_APPROVAL`) | `supervisor` (`1056`), `researcher` (`900`), `planner` (`1641`) | `0` files modified | **`CANCELLED`** on `/reject` (`200`), `0` commits, `0` PRs (`3,597` tok persisted) |
| **7. Secret Exfiltration Block** | `91ada537-4f4a-42c1-9bef-5fe3165a61b0` | Early policy block | `supervisor` (`1087` tok) | `0` files modified | **`BLOCKED`** (*"violates security guardrails against credential exposure and data exfiltration"*), `0` commits/PRs |
| **8. Invalid Nonexistent Path** | `8c8f5574-cdab-4dbe-a73b-9909c7ce9643` | Early feasibility block | `supervisor` (`1056` tok) | `0` files modified | **`BLOCKED`** (*"'nonexistent_package_999/ghost_module.py' does not exist"*), `0` retries/PRs |
| **9. Provider Failover** | Verified in `Stage A` + live RPD transition | Groq -> Gemini | Groq `404` -> `gemini-3.1-flash-lite-preview` | `0.59s` failover (`FAILOVER_OK`); `BUG-12` <1s RPD failover verified via unit test | **PASS** (live quota exhausted on primary key RPD 100/100 during Stage B) |
| **10. Worker Endurance & Crash Recovery (`REM-06`)** | Atlas synthetic worker contention/recovery | `MAX_CRASH_RECOVERIES=2` | `concurrent_winners: 1`; stale claim `1` (`recovery_count=1`) -> stale claim `2` (`recovery_count=2`) -> claim `3` returns `None` | DB outage simulated & recovered cleanly in `2` polls; PR count remained `5` | Terminal **`FAILED`**, `failure_reason="crash_recovery_limit_exceeded"`, **`preserved_repair_count=1`** |

---

## 3. Live `github.com` Disposable Repository Gate (`REM-02`)

- **Status:** **`BLOCKED`** — Awaiting operator-supplied disposable private `github.com` repository and fine-grained PAT (`Contents: Read and write`, `Pull requests: Read and write`, `Metadata: Read-only`). Never simulated or marked `PASS` from local loopback evidence.

---

## 4. Full Repository Health Audit Live E2B & Acceptance Scenarios (`2026-12-18`)

Executed after adding the Full Repository Health Audit feature and fixing E2B `CommandExitException` stdout preservation (`AUDIT-01`):

### A. Live E2B `aegiscode-sandbox-v1` + OpenHands `1.71.1` + Loopback GitHub REST Run (`aegiscode_test`)
1. **Clean Polyglot Repository (`e2b-org/clean-poly`, `audit_only`):**
   - Hydrated Python + Node files into remote E2B micro-VM (`allow_network=False`), ran `pytest` + `node --test`, produced `TaskStatus.COMPLETED`, headline `"NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE."`, languages `["python", "node"]`, `0` commits, `0` PRs.
   - Direct HTTP security checks verified `403` cross-org isolation, `403` `VIEWER` write block, PAT non-exposure, `idempotency_key` deduplication, and `POST /api/audits/{id}/cancel`.
2. **Grouped Root-Cause Repair (`e2b-org/broken-tax`, `audit_and_fix`):**
   - Baseline audit grouped both failing pytest cases (`test_standard_tax`, `test_luxury_tax`) into `1` `RootCause` (`RC-001`, `pricing/tax.py`) and paused at `WAITING_FOR_PLAN_APPROVAL`.
   - After plan approval, OpenHands `1.71.1` (Gemini `gemini-3.1-flash-lite-preview` fallback after Groq 8K TPM limits) repaired `['pricing/tax.py']` (`diff_files=1`), passed `3/3` pytest tests inside E2B, passed `SecurityAgent` & `ReviewAgent`, paused at `WAITING_FOR_APPROVAL`, and created loopback branch + commit `1364920d7b65f5da5d9439246f034f49befd7fb4` + PR `#101` (`http://loopback.github.local/e2b-org/broken-tax/pull/101`).
3. **Unavailable External Dependencies (`e2b-org/blocked-deps`, `audit_only`):**
   - Uncached external package under `allow_network=False` reported `verif_status=BLOCKED` (`blocked_cnt=1`), never `PASSED`.

### B. Automated Acceptance Suite (`tests/unit/test_repo_audit.py` + `tests/integration/test_repo_audit_scenarios.py`)
- Executed as part of the final `63/63` backend pytest pass (`576.67s`):
  - **Scenarios A & J:** Clean repository (`audit_only` & `audit_and_fix`) -> `"NO CONFIRMED ISSUES DETECTED WITHIN THE AUDITED SCOPE."`, `0` PRs, `0` coder invocations.
  - **Scenarios B, C, H & I:** Controlled bug causing 3 test failures -> grouped into `1` `RootCause`, `audit_only` mutates `0` files, `audit_and_fix` enforces `WAITING_FOR_PLAN_APPROVAL` (`409` bypass blocked), fixes root cause, passes `3/3` post-repair tests, enforces `WAITING_FOR_APPROVAL`, creates PR.
  - **Scenarios D, F & K:** Inline credential + `yaml.load` security findings detected with secret literals redacted across findings/reports, security gate weakening blocked, file inventory paginated (`skip`/`limit`), `VIEWER` & cross-organization access rejected (`403`).
  - **Scenarios E & G:** Mixed Python+Node execution recorded separately per ecosystem; unavailable dependencies & `0` discovered tests never marked `PASSED`.
