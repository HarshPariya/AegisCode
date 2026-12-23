import axios, { AxiosError } from "axios";
import Cookies from "js-cookie";

const TOKEN_KEY = "aegis_token";
const ACTIVE_ORG_KEY = "aegis_active_org_id";

export function resolveApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL?.trim().replace(/\/+$/, "");
  if (configured) {
    if (typeof window !== "undefined") {
      const host = window.location.hostname;
      if (host === "127.0.0.1" && configured.startsWith("http://localhost:")) {
        return configured.replace("http://localhost:", "http://127.0.0.1:");
      }
      if (host === "localhost" && configured.startsWith("http://127.0.0.1:")) {
        return configured.replace("http://127.0.0.1:", "http://localhost:");
      }
    }
    return configured;
  }
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host === "localhost" || host === "127.0.0.1") {
      return `http://${host}:8000`;
    }
    // Same-origin fallback when Next.js backend rewrites are enabled in production
    return "";
  }
  return process.env.NODE_ENV === "production" ? "" : "http://localhost:8000";
}

export const API_BASE_URL = resolveApiBaseUrl();

export function getToken(): string | null {
  if (typeof window === "undefined") return null;
  const fromStorage = localStorage.getItem(TOKEN_KEY);
  if (fromStorage) return fromStorage;
  const fromCookie = Cookies.get(TOKEN_KEY);
  return fromCookie || null;
}

export function setToken(token: string): void {
  if (typeof window === "undefined") return;
  localStorage.setItem(TOKEN_KEY, token);
  Cookies.set(TOKEN_KEY, token, {
    expires: 1,
    sameSite: "lax",
    secure: window.location.protocol === "https:",
  });
}

export function clearToken(): void {
  if (typeof window === "undefined") return;
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(ACTIVE_ORG_KEY);
  Cookies.remove(TOKEN_KEY);
}

export function getActiveOrganizationId(): string | null {
  if (typeof window === "undefined") return null;
  const val = localStorage.getItem(ACTIVE_ORG_KEY);
  return val && val.trim() ? val.trim() : null;
}

export function setActiveOrganizationId(orgId: string | null): void {
  if (typeof window === "undefined") return;
  if (orgId && orgId.trim()) {
    localStorage.setItem(ACTIVE_ORG_KEY, orgId.trim());
  } else {
    localStorage.removeItem(ACTIVE_ORG_KEY);
  }
}

export function clearActiveOrganizationId(): void {
  if (typeof window === "undefined") return;
  localStorage.removeItem(ACTIVE_ORG_KEY);
}

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 45000,
  headers: {
    "Content-Type": "application/json",
  },
});

apiClient.interceptors.request.use((config) => {
  const token = getToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  const reqUrl = config.url || "";
  const isUnscopedAuth =
    reqUrl.includes("/api/auth/login") ||
    reqUrl.includes("/api/auth/register") ||
    reqUrl.includes("/api/auth/google") ||
    reqUrl.includes("/api/auth/config");
  const activeOrgId = getActiveOrganizationId();
  if (activeOrgId && !isUnscopedAuth) {
    config.headers["X-Organization-Id"] = activeOrgId;
  }
  return config;
});

apiClient.interceptors.response.use(
  (response) => response,
  async (
    error: AxiosError<{ detail?: string }> & {
      config?: { _retried?: boolean; _orgRetried?: boolean; method?: string; url?: string; headers?: Record<string, unknown> };
    }
  ) => {
    const cfg = error.config;
    const isTransientGet =
      cfg &&
      !cfg._retried &&
      (cfg.method || "get").toLowerCase() === "get" &&
      (!error.response || error.code === "ERR_NETWORK" || error.code === "ECONNABORTED");

    if (isTransientGet && cfg) {
      cfg._retried = true;
      await new Promise((r) => setTimeout(r, 700));
      return apiClient.request(cfg);
    }

    const detail = error.response?.data?.detail;
    if (
      error.response?.status === 403 &&
      typeof window !== "undefined" &&
      getActiveOrganizationId() &&
      typeof detail === "string" &&
      detail.toLowerCase().includes("do not belong")
    ) {
      clearActiveOrganizationId();
      if (cfg && !cfg._orgRetried && (cfg.method || "get").toLowerCase() === "get") {
        cfg._orgRetried = true;
        if (cfg.headers) {
          delete cfg.headers["X-Organization-Id"];
        }
        return apiClient.request(cfg);
      }
    }

    const reqUrl = cfg?.url || "";
    const isAuthAttempt =
      reqUrl.includes("/api/auth/login") ||
      reqUrl.includes("/api/auth/register") ||
      reqUrl.includes("/api/auth/google") ||
      reqUrl.includes("/api/github/");

    if (error.response?.status === 401 && !isAuthAttempt && typeof window !== "undefined") {
      clearToken();
      const path = window.location.pathname;
      if (path !== "/" && path !== "/login" && path !== "/signup") {
        window.location.href = `/login?redirect=${encodeURIComponent(path)}`;
      }
    }

    if (detail) {
      error.message = detail;
    } else if (!error.response) {
      const target = API_BASE_URL || "(same-origin /api)";
      error.message = `Cannot reach AegisCode API at ${target}. Ensure the FastAPI server is running or verify NEXT_PUBLIC_API_URL & CORS settings.`;
    }
    return Promise.reject(error);
  }
);

export interface UserProfile {
  id: string;
  email: string;
  username: string;
  full_name?: string | null;
  avatar_url?: string | null;
  github_username?: string | null;
  organization_id: string;
  organization_name?: string;
  role: string;
  is_active: boolean;
  created_at?: string | null;
}

export interface OrganizationItem {
  id: string;
  name: string;
  slug: string;
  owner_id: string;
  role?: string;
  created_at?: string | null;
}

export interface RepositoryItem {
  id: string;
  organization_id: string;
  github_repo_id?: number | null;
  github_installation_id?: number | null;
  full_name: string;
  name: string;
  owner_login?: string | null;
  default_branch: string;
  private: boolean;
  description?: string | null;
  language?: string | null;
  indexing_status: string;
  last_indexed_commit?: string | null;
  updated_at?: string;
}

export interface BranchItem {
  name: string;
  protected: boolean;
  sha?: string | null;
}

export interface PlanStep {
  step_number: number;
  title: string;
  description: string;
  assigned_agent: string;
  target_files: string[];
  status: string;
}

export interface TaskPlan {
  goal: string;
  summary: string;
  steps: PlanStep[];
  impacted_files: string[];
  acceptance_criteria: string[];
  required_tests: string[];
  compatibility_risks: string[];
  estimated_complexity: string;
  task_classification: string;
  selected_agents: string[];
  requires_plan_approval: boolean;
  requires_code_changes?: boolean;
  no_change_reason?: string | null;
  created_at?: string;
}

export interface ResearchResult {
  summary: string;
  suspected_root_cause: string;
  languages: string[];
  frameworks: string[];
  dependencies: string[];
  discovered_test_commands: string[];
  relevant_files: string[];
  related_tests: string[];
  code_paths: string[];
  risks: string[];
  prompt_injection_warnings: string[];
  confidence: number;
}

export interface FileDiff {
  file_path: string;
  status: "modified" | "added" | "deleted" | string;
  additions: number;
  deletions: number;
  patch: string;
}

export interface DiffSummary {
  files_changed: number;
  total_additions: number;
  total_deletions: number;
  files: FileDiff[];
}

export interface TestCaseResult {
  name: string;
  status: string;
  duration_seconds: number;
  failure_message?: string | null;
}

export interface AuditCheckRecord {
  check_id: string;
  category: string;
  ecosystem: string;
  command?: string | null;
  status: "PASSED" | "FAILED" | "BLOCKED" | "NOT_TESTED" | string;
  exit_code?: number | null;
  duration_seconds: number;
  passed_count: number;
  failed_count: number;
  skipped_count: number;
  summary: string;
  reason?: string | null;
  stdout_excerpt?: string;
  stderr_excerpt?: string;
}

export interface EcosystemInventory {
  ecosystem: string;
  files_count: number;
  inspected_files_count: number;
  manifests: string[];
  lockfiles: string[];
  test_files: string[];
  discovered_test_commands: string[];
  discovered_lint_commands: string[];
  discovered_typecheck_commands: string[];
  discovered_build_commands: string[];
  checks_executed: string[];
  checks_passed: string[];
  checks_failed: string[];
  checks_blocked: string[];
  checks_not_tested: string[];
}

export interface AuditInventorySummary {
  total_tracked_files: number;
  source_files_discovered: number;
  config_files_discovered: number;
  test_files_discovered: number;
  inspectable_files_count: number;
  files_actually_inspected: number;
  files_excluded: number;
  files_unreadable: number;
  exclusion_reasons: Record<string, number>;
  content_analysis_coverage_pct: number;
  tracked_file_coverage_pct: number;
  languages: string[];
  frameworks: string[];
  runtimes: string[];
  dependency_managers: string[];
  test_frameworks: string[];
  build_commands: string[];
  lint_commands: string[];
  typecheck_commands: string[];
  test_commands: string[];
  ci_commands: string[];
  database_technologies: string[];
  external_integrations: string[];
  ecosystems: Record<string, EcosystemInventory>;
  category_counts: Record<string, number>;
  bounded_context_truncated: boolean;
  inspection_notes: string[];
}

export interface RepositoryAuditFileItem {
  id: string;
  file_path: string;
  category: string;
  ecosystem: string;
  size_bytes: number;
  line_count?: number | null;
  inspection_status: "inspected" | "static_only" | "excluded" | "unreadable" | string;
  exclusion_reason?: string | null;
  unreadable_reason?: string | null;
  priority_score: number;
  imports: string[];
  imported_by_count: number;
  contains_sensitive_warning: boolean;
}

export interface AuditFindingItem {
  id: string;
  finding_id: string;
  root_cause_id?: string | null;
  severity: "Critical" | "High" | "Medium" | "Low" | "Informational" | string;
  nature: "confirmed_defect" | "potential_risk" | "code_quality_recommendation" | "unverified_suspicion" | string;
  category: string;
  title: string;
  affected_file: string;
  line_or_symbol?: string | null;
  observed_behavior: string;
  expected_behavior: string;
  reproduction_evidence: string;
  root_cause: string;
  related_dependencies_or_call_sites: string[];
  user_impact: string;
  confidence_level: number;
  recommended_fix: string;
  tests_needed: string[];
  status: string;
  source: string;
}

export interface RootCauseGroup {
  id: string;
  root_cause_id: string;
  title: string;
  severity: string;
  root_cause_explanation: string;
  primary_file: string;
  primary_symbol_or_line?: string | null;
  affected_files: string[];
  call_sites: string[];
  finding_ids: string[];
  symptom_count: number;
  recommended_fix: string;
  regression_tests_needed: string[];
  requires_human_approval: boolean;
  priority_rank: number;
  status: string;
}

export interface RepairPlanItem {
  id: string;
  audit_id: string;
  task_id: string;
  goal: string;
  summary: string;
  prioritized_root_cause_ids: string[];
  steps: PlanStep[];
  impacted_files: string[];
  regression_tests: string[];
  requires_human_approval: boolean;
  approval_reasons: string[];
  requires_code_changes: boolean;
  no_change_reason?: string | null;
  status: string;
}

export interface RepairExecutionItem {
  id: string;
  attempt_number: number;
  agent: string;
  runtime_used: string;
  provider_used: string;
  model_used: string;
  modified_files: string[];
  diff_summary?: DiffSummary | null;
  commands_executed: string[];
  pre_repair_failure_evidence: string;
  post_repair_output: string;
  status: string;
  summary: string;
  error?: string | null;
  executed_at: string;
}

export interface VerificationResultItem {
  id: string;
  phase: "baseline_audit" | "targeted_repair" | "final_regression" | string;
  overall_status: "PASSED" | "FAILED" | "BLOCKED" | "NOT_TESTED" | string;
  passed: boolean;
  total_tests: number;
  passed_tests: number;
  failed_tests: number;
  skipped_tests: number;
  lint_passed?: boolean | null;
  typecheck_passed?: boolean | null;
  checks: AuditCheckRecord[];
  language_results: Record<string, unknown>;
  commands_run: string[];
  raw_output: string;
  remaining_failures: string[];
  created_at: string;
}

export interface AuditSummaryItem {
  id: string;
  audit_id: string;
  task_id: string;
  repository_full_name: string;
  branch: string;
  base_commit?: string | null;
  audit_mode: "audit_only" | "audit_and_fix" | string;
  scope: string;
  headline: string;
  clean_within_scope: boolean;
  scope_and_limitations: string[];
  total_findings: number;
  confirmed_defects_count: number;
  findings_by_severity: Record<string, number>;
  root_causes_count: number;
  inventory_summary?: AuditInventorySummary | null;
  checks_executed_count: number;
  checks_passed_count: number;
  checks_failed_count: number;
  checks_blocked_count: number;
  checks_not_tested_count: number;
  security_findings_count: number;
  dependency_findings_count: number;
  configuration_findings_count: number;
  repairs_attempted: number;
  repairs_succeeded: number;
  remaining_failures_count: number;
  pull_request_url?: string | null;
  commit_sha?: string | null;
  markdown_report: string;
}

export interface RepositoryAuditItem {
  id: string;
  organization_id: string;
  task_id: string;
  repository_id: string;
  repository_full_name: string;
  branch: string;
  base_commit?: string | null;
  audit_mode: "audit_only" | "audit_and_fix" | string;
  scope: string;
  status: string;
  inventory?: AuditInventorySummary | null;
  checks: AuditCheckRecord[];
  selected_agents: string[];
  final_diff?: DiffSummary | null;
  pull_request_url?: string | null;
  pull_request_number?: number | null;
  commit_sha?: string | null;
  error_message?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AuditDetailResponse {
  audit: RepositoryAuditItem;
  summary: AuditSummaryItem | null;
  root_causes: RootCauseGroup[];
  findings: AuditFindingItem[];
  total_findings: number;
  repair_plan: RepairPlanItem | null;
  repair_executions: RepairExecutionItem[];
  verifications: VerificationResultItem[];
  approvals: ApprovalItem[];
  task: TaskItem | null;
}

export interface TestingResult {
  passed: boolean;
  overall_status?: string;
  total_tests: number;
  passed_tests: number;
  failed_tests: number;
  skipped_tests: number;
  commands_run: string[];
  lint_passed?: boolean | null;
  typecheck_passed?: boolean | null;
  tests_added: string[];
  test_cases: TestCaseResult[];
  checks?: AuditCheckRecord[];
  language_results?: Record<string, unknown>;
  raw_output: string;
  repair_needed: boolean;
  repair_analysis?: string | null;
}

export interface SecurityFinding {
  severity: string;
  category: string;
  description: string;
  location?: string | null;
  remediation?: string | null;
}

export interface SecurityResult {
  passed: boolean;
  risk_level: string;
  findings: SecurityFinding[];
  summary: string;
  secrets_detected: boolean;
  prompt_injection_detected: boolean;
  blocked: boolean;
}

export interface ReviewFinding {
  severity: string;
  category: string;
  comment: string;
  file_path?: string | null;
  line?: number | null;
}

export interface ReviewResult {
  status: string;
  summary: string;
  findings: ReviewFinding[];
  acceptance_criteria_met: boolean;
  unrelated_changes_detected: boolean;
}

export interface TaskItem {
  id: string;
  organization_id: string;
  repository_id: string;
  repository_full_name?: string | null;
  title: string;
  description: string;
  status: string;
  branch?: string | null;
  target_branch: string;
  working_branch?: string | null;
  base_commit?: string | null;
  commit_sha?: string | null;
  acceptance_criteria: string[];
  constraints: string[];
  execution_policy: string;
  task_type?: "engineering_task" | "full_repository_health_audit" | string;
  audit_mode?: "audit_only" | "audit_and_fix" | string | null;
  audit_id?: string | null;
  audit_scope?: string | null;
  task_classification?: string | null;
  selected_agents: string[];
  plan?: TaskPlan | null;
  research?: ResearchResult | null;
  diff?: DiffSummary | null;
  test_results?: TestingResult | null;
  security_results?: SecurityResult | null;
  review_results?: ReviewResult | null;
  pull_request_url?: string | null;
  pull_request_number?: number | null;
  pr_status?: string | null;
  merged_at?: string | null;
  error_message?: string | null;
  failure_reason?: string | null;
  retry_count: number;
  recovery_count?: number;
  effective_agent_configs?: Record<string, Record<string, unknown>>;
  tokens_consumed: number;
  estimated_cost_usd: number;
  user_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface TaskEventItem {
  id: string;
  task_id: string;
  run_id: string;
  type: string;
  actor: string;
  status: string;
  metadata: Record<string, unknown>;
  timestamp: string;
}

export interface AgentRunItem {
  id: string;
  task_id: string;
  agent: string;
  status: string;
  provider: string;
  model_name: string;
  runtime: string;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  duration_seconds: number;
  summary?: string | null;
  error?: string | null;
  created_at: string;
}

export interface ToolCallItem {
  id: string;
  task_id: string;
  run_id: string;
  agent: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  result?: Record<string, unknown> | null;
  error?: string | null;
  duration_seconds: number;
  risk_level: string;
  created_at: string;
}

export interface TaskStepItem {
  id: string;
  task_id: string;
  step_number: number;
  name: string;
  agent: string;
  status: string;
  started_at?: string | null;
  completed_at?: string | null;
  duration_seconds?: number | null;
}

export interface ApprovalItem {
  id: string;
  task_id: string;
  organization_id: string;
  approval_type: "plan_approval" | "execution_approval" | string;
  requested_by_agent: string;
  action: string;
  status: "pending" | "approved" | "rejected" | string;
  risk_level: string;
  reason: string;
  details: Record<string, unknown>;
  diff?: string | null;
  decision?: string | null;
  decision_note?: string | null;
  decided_at?: string | null;
  created_at: string;
}

export interface PullRequestItem {
  id: string;
  task_id: string;
  repository_id: string;
  repository_full_name?: string | null;
  pr_number?: number | null;
  github_pr_number?: number | null;
  html_url?: string | null;
  github_pr_url?: string | null;
  title: string;
  body: string;
  head_branch: string;
  base_branch: string;
  commit_sha?: string | null;
  state: string;
  status: string;
  files_changed: string[];
  diff_summary?: string | null;
  created_at: string;
  updated_at: string;
}

export interface GitHubInstallationItem {
  id: string;
  organization_id: string;
  installation_id: number;
  account_login: string;
  account_type: string;
  auth_type: "app" | "pat" | string;
  permissions: Record<string, unknown>;
  created_at?: string | null;
}

export interface WorkspacePolicy {
  organization_id?: string;
  require_plan_approval_for_high_risk: boolean;
  require_approval_for_commits: boolean;
  require_approval_for_pull_requests: boolean;
  require_approval_for_commands: boolean;
  require_approval_for_auth_or_security: boolean;
  require_approval_for_schema_or_infra: boolean;
  max_repair_attempts: number;
  max_tokens_per_task: number;
  enforce_sandbox_isolation: boolean;
  allow_sandbox_network: boolean;
}

export interface AgentConfigWithTelemetry {
  role: string;
  description: string;
  enabled: boolean;
  mandatory?: boolean;
  model_provider: string;
  model_name: string;
  temperature: number;
  max_tokens: number;
  timeout_seconds: number;
  allowed_tools: string[];
  telemetry: {
    total_runs: number;
    completed_runs: number;
    failed_runs: number;
    running_now: number;
    total_tokens: number;
    total_cost_usd: number;
    avg_duration_seconds: number;
    last_run_at?: string | null;
  };
}

export interface AgentsOverviewResponse {
  coder_runtime: string;
  sandbox_provider: string;
  model_health: {
    primary_provider: string;
    primary_model: string;
    primary_configured: boolean;
    fallback_provider?: string | null;
    fallback_model?: string | null;
    fallback_configured: boolean;
    max_tokens_per_task: number;
  };
  supported_providers?: string[];
  permitted_models?: Record<string, string[]>;
  mandatory_roles?: string[];
  agents: AgentConfigWithTelemetry[];
  recent_runs: AgentRunItem[];
}

export interface UsageSummaryResponse {
  total_input_tokens: number;
  total_output_tokens: number;
  total_tokens: number;
  total_cost_usd: number;
  max_tokens_per_task: number;
  by_agent: Record<string, { tokens: number; cost_usd: number; calls: number }>;
  by_model: Record<string, { tokens: number; cost_usd: number; calls: number }>;
  records: Array<{
    id: string;
    task_id: string;
    agent: string;
    provider: string;
    model_name: string;
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    cost_usd: number;
    created_at: string;
  }>;
}

export interface MetricsResponse {
  organization_id: string;
  total_tasks: number;
  active_tasks: number;
  completed_tasks: number;
  failed_tasks: number;
  blocked_tasks: number;
  pending_approvals: number;
  connected_repos: number;
  total_prs: number;
  open_prs: number;
  merged_prs: number;
  tokens_consumed: number;
  estimated_cost_usd: number;
  success_rate: number;
  timestamp: string;
}

export interface ReadinessResponse {
  status: string;
  database: { connected: boolean; error?: string | null };
  llm: {
    primary_provider: string;
    primary_model: string;
    primary_configured: boolean;
    fallback_provider?: string | null;
    fallback_configured: boolean;
  };
  coder_runtime: string;
  sandbox: { provider: string; ready: boolean; error?: string | null };
  github_app_configured: boolean;
  timestamp: string;
}

export const api = {
  auth: {
    register: async (payload: {
      email: string;
      password: string;
      username?: string;
      full_name?: string;
    }): Promise<{ access_token: string; user: UserProfile }> => {
      const { data } = await apiClient.post("/api/auth/register", payload);
      setActiveOrganizationId(data?.user?.organization_id ?? null);
      return data;
    },
    login: async (payload: {
      email: string;
      password: string;
    }): Promise<{ access_token: string; user: UserProfile }> => {
      const { data } = await apiClient.post("/api/auth/login", payload);
      setActiveOrganizationId(data?.user?.organization_id ?? null);
      return data;
    },
    googleLogin: async (payload: {
      credential?: string;
      access_token?: string;
    }): Promise<{ access_token: string; user: UserProfile }> => {
      const { data } = await apiClient.post("/api/auth/google", payload);
      setActiveOrganizationId(data?.user?.organization_id ?? null);
      return data;
    },
    logout: async (): Promise<void> => {
      try {
        await apiClient.post("/api/auth/logout");
      } catch {
        // Always clear client token even if backend token already expired
      } finally {
        clearToken();
      }
    },
    me: async (): Promise<UserProfile> => {
      const { data } = await apiClient.get("/api/auth/me");
      return data;
    },
    config: async (): Promise<{
      google_enabled: boolean;
      google_client_id: string | null;
      google_client_valid: boolean;
      google_error: string | null;
    }> => {
      const { data } = await apiClient.get("/api/auth/config");
      return data;
    },
  },

  organizations: {
    list: async (): Promise<OrganizationItem[]> => {
      const { data } = await apiClient.get("/api/organizations");
      return data;
    },
    me: async (): Promise<OrganizationItem> => {
      const { data } = await apiClient.get("/api/organizations/me");
      return data;
    },
    create: async (payload: { name: string }): Promise<OrganizationItem> => {
      const { data } = await apiClient.post("/api/organizations", payload);
      return data;
    },
  },

  system: {
    health: async () => {
      const { data } = await apiClient.get("/health");
      return data;
    },
    ready: async (): Promise<ReadinessResponse> => {
      const resp = await apiClient.get("/ready", {
        validateStatus: (s) => s === 200 || s === 503,
      });
      return resp.data;
    },
  },

  metrics: {
    get: async (): Promise<MetricsResponse> => {
      const { data } = await apiClient.get("/api/metrics");
      return data;
    },
  },

  usage: {
    get: async (limit = 200): Promise<UsageSummaryResponse> => {
      const { data } = await apiClient.get(`/api/usage?limit=${limit}`);
      return data;
    },
  },

  settings: {
    getPolicies: async (): Promise<WorkspacePolicy> => {
      const { data } = await apiClient.get("/api/settings/policies");
      return data;
    },
    updatePolicies: async (payload: WorkspacePolicy): Promise<WorkspacePolicy> => {
      const { data } = await apiClient.put("/api/settings/policies", payload);
      return data;
    },
  },

  agents: {
    listOverview: async (): Promise<AgentsOverviewResponse> => {
      const { data } = await apiClient.get("/api/agents");
      return data;
    },
    updateConfig: async (
      role: string,
      payload: {
        enabled?: boolean;
        model_provider?: string;
        model_name?: string;
        temperature?: number;
        max_tokens?: number;
        timeout_seconds?: number;
      }
    ) => {
      const { data } = await apiClient.put(`/api/agents/${encodeURIComponent(role)}`, payload);
      return data;
    },
  },

  github: {
    status: async (): Promise<{
      app_configured: boolean;
      connected: boolean;
      installations_count: number;
      repositories_count: number;
      installations: GitHubInstallationItem[];
    }> => {
      const { data } = await apiClient.get("/api/github/status");
      return data;
    },
    getInstallUrl: async (): Promise<{
      install_url: string;
      state: string;
      app_configured: boolean;
    }> => {
      const { data } = await apiClient.get("/api/github/install-url");
      return data;
    },
    registerInstallation: async (payload: {
      installation_id: number;
      setup_action?: string;
      state?: string;
    }) => {
      const { data } = await apiClient.post("/api/github/installations/register", payload);
      return data;
    },
    connectPat: async (payload: {
      personal_access_token: string;
      account_label?: string;
    }) => {
      const { data } = await apiClient.post("/api/github/pat/connect", payload);
      return data;
    },
    disconnectInstallation: async (installationId: number) => {
      const { data } = await apiClient.delete(`/api/github/installations/${installationId}`);
      return data;
    },
  },

  repositories: {
    list: async (search?: string): Promise<RepositoryItem[]> => {
      const qs = search ? `?search=${encodeURIComponent(search)}` : "";
      const { data } = await apiClient.get(`/api/repositories${qs}`);
      return data;
    },
    sync: async (): Promise<{ synced_count: number; repositories: RepositoryItem[]; errors: string[] }> => {
      const { data } = await apiClient.post("/api/repositories/sync");
      return data;
    },
    listBranches: async (
      repoId: string
    ): Promise<{ repository_id: string; full_name: string; default_branch: string; branches: BranchItem[] }> => {
      const { data } = await apiClient.get(`/api/repositories/${encodeURIComponent(repoId)}/branches`);
      return data;
    },
    refreshIndex: async (repoId: string): Promise<RepositoryItem> => {
      const { data } = await apiClient.post(`/api/repositories/${encodeURIComponent(repoId)}/index`);
      return data;
    },
    remove: async (repoId: string) => {
      const { data } = await apiClient.delete(`/api/repositories/${encodeURIComponent(repoId)}`);
      return data;
    },
  },

  tasks: {
    list: async (params?: { status?: string; search?: string }): Promise<TaskItem[]> => {
      const sp = new URLSearchParams();
      if (params?.status) sp.set("status", params.status);
      if (params?.search) sp.set("search", params.search);
      const q = sp.toString();
      const { data } = await apiClient.get(`/api/tasks${q ? `?${q}` : ""}`);
      return data;
    },
    get: async (taskId: string): Promise<TaskItem> => {
      const { data } = await apiClient.get(`/api/tasks/${encodeURIComponent(taskId)}`);
      return data;
    },
    create: async (payload: {
      repository_id: string;
      title: string;
      description: string;
      branch?: string;
      acceptance_criteria?: string[];
      constraints?: string[];
      execution_policy?: string;
      task_type?: "engineering_task" | "full_repository_health_audit";
      audit_mode?: "audit_only" | "audit_and_fix";
      audit_scope?: string;
      idempotency_key?: string;
    }): Promise<TaskItem> => {
      const { data } = await apiClient.post("/api/tasks", payload);
      return data;
    },
    execute: async (taskId: string): Promise<TaskItem> => {
      const { data } = await apiClient.post(`/api/tasks/${encodeURIComponent(taskId)}/execute`);
      return data;
    },
    retry: async (taskId: string): Promise<TaskItem> => {
      const { data } = await apiClient.post(`/api/tasks/${encodeURIComponent(taskId)}/retry`);
      return data;
    },
    cancel: async (taskId: string, reason?: string): Promise<TaskItem> => {
      const { data } = await apiClient.post(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, { reason });
      return data;
    },
    remove: async (taskId: string) => {
      const { data } = await apiClient.delete(`/api/tasks/${encodeURIComponent(taskId)}`);
      return data;
    },
    events: async (taskId: string): Promise<TaskEventItem[]> => {
      const { data } = await apiClient.get(`/api/tasks/${encodeURIComponent(taskId)}/events`);
      return data;
    },
    runs: async (taskId: string): Promise<AgentRunItem[]> => {
      const { data } = await apiClient.get(`/api/tasks/${encodeURIComponent(taskId)}/runs`);
      return data;
    },
    tools: async (taskId: string): Promise<ToolCallItem[]> => {
      const { data } = await apiClient.get(`/api/tasks/${encodeURIComponent(taskId)}/tools`);
      return data;
    },
    steps: async (taskId: string): Promise<TaskStepItem[]> => {
      const { data } = await apiClient.get(`/api/tasks/${encodeURIComponent(taskId)}/steps`);
      return data;
    },
    streamUrl: (taskId: string): string => {
      const token = getToken();
      const orgId = getActiveOrganizationId();
      const sp = new URLSearchParams();
      if (token) sp.set("token", token);
      if (orgId) sp.set("org_id", orgId);
      const q = sp.toString();
      const qs = q ? `?${q}` : "";
      return `${resolveApiBaseUrl()}/api/tasks/${encodeURIComponent(taskId)}/events/stream${qs}`;
    },
  },

  approvals: {
    list: async (statusFilter?: string): Promise<ApprovalItem[]> => {
      const qs = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : "";
      const { data } = await apiClient.get(`/api/approvals${qs}`);
      return data;
    },
    approve: async (approvalId: string, reason?: string) => {
      const { data } = await apiClient.post(`/api/approvals/${encodeURIComponent(approvalId)}/approve`, { reason });
      return data;
    },
    reject: async (approvalId: string, reason?: string) => {
      const { data } = await apiClient.post(`/api/approvals/${encodeURIComponent(approvalId)}/reject`, { reason });
      return data;
    },
  },

  audits: {
    create: async (payload: {
      repository_id: string;
      branch?: string;
      audit_mode: "audit_only" | "audit_and_fix";
      audit_scope?: string;
      title?: string;
      description?: string;
      acceptance_criteria?: string[];
      constraints?: string[];
      execution_policy?: string;
      idempotency_key?: string;
    }): Promise<{ audit: RepositoryAuditItem; task: TaskItem }> => {
      const { data } = await apiClient.post("/api/audits", payload);
      return data;
    },
    list: async (params?: {
      repository_id?: string;
      audit_mode?: string;
      status?: string;
    }): Promise<RepositoryAuditItem[]> => {
      const sp = new URLSearchParams();
      if (params?.repository_id) sp.set("repository_id", params.repository_id);
      if (params?.audit_mode) sp.set("audit_mode", params.audit_mode);
      if (params?.status) sp.set("status", params.status);
      const q = sp.toString();
      const { data } = await apiClient.get(`/api/audits${q ? `?${q}` : ""}`);
      return data;
    },
    get: async (auditId: string): Promise<AuditDetailResponse> => {
      const { data } = await apiClient.get(`/api/audits/${encodeURIComponent(auditId)}`);
      return data;
    },
    files: async (
      auditId: string,
      params?: {
        category?: string;
        inspection_status?: string;
        ecosystem?: string;
        search?: string;
        skip?: number;
        limit?: number;
      }
    ): Promise<{ audit_id: string; total: number; skip: number; limit: number; items: RepositoryAuditFileItem[] }> => {
      const sp = new URLSearchParams();
      if (params?.category) sp.set("category", params.category);
      if (params?.inspection_status) sp.set("inspection_status", params.inspection_status);
      if (params?.ecosystem) sp.set("ecosystem", params.ecosystem);
      if (params?.search) sp.set("search", params.search);
      if (params?.skip !== undefined) sp.set("skip", String(params.skip));
      if (params?.limit !== undefined) sp.set("limit", String(params.limit));
      const q = sp.toString();
      const { data } = await apiClient.get(`/api/audits/${encodeURIComponent(auditId)}/files${q ? `?${q}` : ""}`);
      return data;
    },
    findings: async (
      auditId: string,
      params?: {
        severity?: string;
        nature?: string;
        category?: string;
        root_cause_id?: string;
        skip?: number;
        limit?: number;
      }
    ): Promise<{ audit_id: string; total: number; skip: number; limit: number; items: AuditFindingItem[] }> => {
      const sp = new URLSearchParams();
      if (params?.severity) sp.set("severity", params.severity);
      if (params?.nature) sp.set("nature", params.nature);
      if (params?.category) sp.set("category", params.category);
      if (params?.root_cause_id) sp.set("root_cause_id", params.root_cause_id);
      if (params?.skip !== undefined) sp.set("skip", String(params.skip));
      if (params?.limit !== undefined) sp.set("limit", String(params.limit));
      const q = sp.toString();
      const { data } = await apiClient.get(`/api/audits/${encodeURIComponent(auditId)}/findings${q ? `?${q}` : ""}`);
      return data;
    },
    report: async (auditId: string): Promise<{
      audit_id: string;
      task_id: string;
      headline: string;
      clean_within_scope: boolean;
      markdown_report: string;
      summary: AuditSummaryItem;
    }> => {
      const { data } = await apiClient.get(`/api/audits/${encodeURIComponent(auditId)}/report`);
      return data;
    },
    cancel: async (auditId: string) => {
      const { data } = await apiClient.post(`/api/audits/${encodeURIComponent(auditId)}/cancel`);
      return data;
    },
  },

  pullRequests: {
    list: async (state?: string): Promise<PullRequestItem[]> => {
      const qs = state ? `?state=${encodeURIComponent(state)}` : "";
      const { data } = await apiClient.get(`/api/pull-requests${qs}`);
      return data;
    },
  },

  history: {
    get: async (search?: string): Promise<{
      tasks: TaskItem[];
      audit_logs: Array<{
        id: string;
        action: string;
        actor_type: string;
        actor_id?: string | null;
        resource: string;
        result: string;
        details: Record<string, unknown>;
        created_at: string;
      }>;
    }> => {
      const qs = search ? `?search=${encodeURIComponent(search)}` : "";
      const { data } = await apiClient.get(`/api/history${qs}`);
      return data;
    },
  },
};

export default api;
