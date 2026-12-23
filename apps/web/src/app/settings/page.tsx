"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  Building2,
  CheckCircle2,
  Coins,
  GitBranch,
  Loader2,
  Plus,
  Save,
  ShieldCheck,
  User,
} from "lucide-react";
import {
  api,
  getActiveOrganizationId,
  OrganizationItem,
  ReadinessResponse,
  setActiveOrganizationId,
  UsageSummaryResponse,
  UserProfile,
  WorkspacePolicy,
} from "@/lib/api";

export default function SettingsPage() {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [orgs, setOrgs] = useState<OrganizationItem[]>([]);
  const [activeOrgId, setActiveOrgIdState] = useState<string>("");
  const [newOrgName, setNewOrgName] = useState("");
  const [creatingOrg, setCreatingOrg] = useState(false);
  const [policy, setPolicy] = useState<WorkspacePolicy | null>(null);
  const [usage, setUsage] = useState<UsageSummaryResponse | null>(null);
  const [ready, setReady] = useState<ReadinessResponse | null>(null);
  const [ghConnected, setGhConnected] = useState(false);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadSettings = async () => {
    setLoading(true);
    setError(null);
    try {
      const [meRes, orgsRes, polRes, usgRes, rdyRes, ghRes] = await Promise.allSettled([
        api.auth.me(),
        api.organizations.list(),
        api.settings.getPolicies(),
        api.usage.get(),
        api.system.ready(),
        api.github.status(),
      ]);
      const meVal = meRes.status === "fulfilled" ? meRes.value : null;
      if (meVal) setUser(meVal);
      if (orgsRes.status === "fulfilled") {
        setOrgs(orgsRes.value);
        const stored = getActiveOrganizationId();
        const valid = stored && orgsRes.value.some((o) => o.id === stored) ? stored : meVal?.organization_id || orgsRes.value[0]?.id || "";
        if (valid) {
          setActiveOrganizationId(valid);
          setActiveOrgIdState(valid);
        }
      }
      if (polRes.status === "fulfilled") setPolicy(polRes.value);
      if (usgRes.status === "fulfilled") setUsage(usgRes.value);
      if (rdyRes.status === "fulfilled") setReady(rdyRes.value);
      if (ghRes.status === "fulfilled") setGhConnected(ghRes.value.connected);
      const firstErr = [meRes, polRes].find((r) => r.status === "rejected");
      if (firstErr && firstErr.status === "rejected") {
        setError(firstErr.reason instanceof Error ? firstErr.reason.message : "Failed to load workspace settings.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load workspace settings.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadSettings();
  }, []);

  const handleSelectOrg = (orgId: string) => {
    if (!orgId || orgId === activeOrgId) return;
    setActiveOrganizationId(orgId);
    setActiveOrgIdState(orgId);
    window.location.reload();
  };

  const handleCreateOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = newOrgName.trim();
    if (cleaned.length < 2) {
      setError("Workspace name must be at least 2 characters.");
      return;
    }
    setCreatingOrg(true);
    setError(null);
    setNotice(null);
    try {
      const created = await api.organizations.create({ name: cleaned });
      setNewOrgName("");
      setActiveOrganizationId(created.id);
      setNotice(`Workspace '${created.name}' created and activated.`);
      window.location.reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create workspace.");
    } finally {
      setCreatingOrg(false);
    }
  };

  const handleSavePolicy = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!policy) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await api.settings.updatePolicies(policy);
      setPolicy(updated);
      setNotice("Workspace governance policies saved to database.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save policies.");
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="mx-auto max-w-6xl px-4 py-12 flex items-center justify-center gap-2 text-xs text-slate-400">
        <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
        <span>Loading workspace configuration...</span>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:px-6 space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-slate-100">
          Workspace, Security & Usage Settings
        </h1>
        <p className="text-xs sm:text-sm text-slate-400">
          Manage persisted workspace approval gates, token budgets, GitHub integration status, and real LLM usage.
        </p>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {notice && (
        <div className="flex items-start gap-2 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-300">
          <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{notice}</span>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Account & GitHub */}
        <div className="space-y-6">
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <User className="h-4 w-4 text-cyan-400" />
              <span>Account & Workspace</span>
            </div>
            {user && (
              <div className="space-y-2 text-xs">
                <div>
                  <div className="text-slate-400">Email</div>
                  <div className="font-mono text-slate-200">{user.email}</div>
                </div>
                <div>
                  <div className="text-slate-400">Active Workspace</div>
                  <div className="font-semibold text-slate-200">
                    {orgs.find((o) => o.id === activeOrgId)?.name || user.organization_name}
                  </div>
                </div>
                <div>
                  <div className="text-slate-400">Role</div>
                  <div className="font-mono uppercase text-cyan-300">
                    {orgs.find((o) => o.id === activeOrgId)?.role || user.role}
                  </div>
                </div>
              </div>
            )}
          </div>

          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Building2 className="h-4 w-4 text-cyan-400" />
              <span>Workspace Organizations</span>
            </div>
            {orgs.length > 0 && (
              <div className="space-y-1.5 text-xs">
                <label className="block text-slate-400">Switch Active Organization</label>
                <select
                  aria-label="Select workspace organization"
                  value={activeOrgId}
                  onChange={(e) => handleSelectOrg(e.target.value)}
                  className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-100"
                >
                  {orgs.map((o) => (
                    <option key={o.id} value={o.id}>
                      {o.name} ({o.role || "OWNER"})
                    </option>
                  ))}
                </select>
              </div>
            )}
            <form onSubmit={handleCreateOrg} className="space-y-2 pt-2 border-t border-[#1e2d45]">
              <label className="block text-xs text-slate-400">Create New Workspace</label>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={newOrgName}
                  onChange={(e) => setNewOrgName(e.target.value)}
                  placeholder="Acme Platform Team"
                  className="min-w-0 flex-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs text-slate-100"
                />
                <button
                  type="submit"
                  disabled={creatingOrg}
                  className="inline-flex items-center gap-1 rounded-lg bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50 shrink-0"
                >
                  <Plus className="h-3.5 w-3.5" />
                  <span>{creatingOrg ? "..." : "Create"}</span>
                </button>
              </div>
            </form>
          </div>

          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <GitBranch className="h-4 w-4 text-cyan-400" />
              <span>GitHub & Operational Status</span>
            </div>
            <div className="space-y-2 text-xs">
              <div className="flex justify-between">
                <span className="text-slate-400">GitHub Integration</span>
                <span className={ghConnected ? "text-emerald-400 font-mono" : "text-amber-300 font-mono"}>
                  {ghConnected ? "Connected" : "Not Connected"}
                </span>
              </div>
              {ready && (
                <>
                  <div className="flex justify-between">
                    <span className="text-slate-400">Coder Runtime</span>
                    <span className="font-mono text-cyan-300">{ready.coder_runtime}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-400">Sandbox Isolation</span>
                    <span className="font-mono text-slate-200">{ready.sandbox.provider}</span>
                  </div>
                </>
              )}
              <Link
                href="/repositories"
                className="mt-2 inline-flex w-full items-center justify-center rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs font-medium text-slate-200 hover:border-cyan-500/40"
              >
                Manage GitHub Connections
              </Link>
            </div>
          </div>
        </div>

        {/* Governance Policies */}
        <div className="lg:col-span-2 space-y-6">
          {policy && (
            <form
              onSubmit={handleSavePolicy}
              className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 space-y-4"
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
                  <ShieldCheck className="h-4 w-4 text-cyan-400" />
                  <span>Persisted Security & Approval Guardrails</span>
                </div>
                <span className="text-[11px] font-mono text-slate-400">Backend Enforced</span>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                {(
                  [
                    ["require_plan_approval_for_high_risk", "Require Plan Approval (High Risk)"],
                    ["require_approval_for_commits", "Require Approval Before Commits"],
                    ["require_approval_for_pull_requests", "Require Approval Before PR Creation"],
                    ["require_approval_for_auth_or_security", "Require Approval for Auth/Security Diffs"],
                    ["require_approval_for_schema_or_infra", "Require Approval for Schema/Infra Changes"],
                    ["allow_sandbox_network", "Allow Outbound Sandbox Network (Not Recommended)"],
                  ] as const
                ).map(([key, label]) => (
                  <label
                    key={key}
                    className="flex items-center justify-between gap-3 rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 cursor-pointer"
                  >
                    <span className="text-slate-200">{label}</span>
                    <input
                      type="checkbox"
                      checked={Boolean(policy[key])}
                      onChange={(e) =>
                        setPolicy((prev) => (prev ? { ...prev, [key]: e.target.checked } : prev))
                      }
                      className="h-4 w-4 accent-cyan-500"
                    />
                  </label>
                ))}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2">
                <div className="space-y-1.5">
                  <label className="block text-xs text-slate-300">Max Bounded Repair Attempts</label>
                  <input
                    type="number"
                    min={1}
                    max={5}
                    value={policy.max_repair_attempts}
                    onChange={(e) =>
                      setPolicy((prev) =>
                        prev ? { ...prev, max_repair_attempts: Number(e.target.value) || 3 } : prev
                      )
                    }
                    className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-100 font-mono"
                  />
                </div>
                <div className="space-y-1.5">
                  <label className="block text-xs text-slate-300">Max Tokens Per Task Budget</label>
                  <input
                    type="number"
                    min={5000}
                    max={500000}
                    step={5000}
                    value={policy.max_tokens_per_task}
                    onChange={(e) =>
                      setPolicy((prev) =>
                        prev ? { ...prev, max_tokens_per_task: Number(e.target.value) || 100000 } : prev
                      )
                    }
                    className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-100 font-mono"
                  />
                </div>
              </div>

              <div className="flex items-center justify-between pt-2 border-t border-[#1e2d45]">
                <span className="text-[11px] text-slate-400">
                  Sandbox isolation is strictly enforced ({policy.enforce_sandbox_isolation ? "locked ON" : "OFF"}).
                </span>
                <button
                  type="submit"
                  disabled={saving}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
                >
                  {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
                  <span>Save Policies</span>
                </button>
              </div>
            </form>
          )}

          {/* Token Consumption & Cost Summary */}
          {usage && (
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 space-y-4">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
                <Coins className="h-4 w-4 text-cyan-400" />
                <span>Real Usage & Token Consumption</span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Input Tokens</div>
                  <div className="font-mono font-semibold text-slate-100 mt-1">
                    {usage.total_input_tokens.toLocaleString()}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Output Tokens</div>
                  <div className="font-mono font-semibold text-slate-100 mt-1">
                    {usage.total_output_tokens.toLocaleString()}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Total Tokens</div>
                  <div className="font-mono font-semibold text-cyan-300 mt-1">
                    {usage.total_tokens.toLocaleString()}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Est. Cost</div>
                  <div className="font-mono font-semibold text-emerald-300 mt-1">
                    ${usage.total_cost_usd.toFixed(4)}
                  </div>
                </div>
              </div>

              {Object.keys(usage.by_model).length > 0 && (
                <div className="space-y-2">
                  <div className="text-xs font-mono uppercase text-slate-400">Consumption by Model</div>
                  <div className="divide-y divide-[#1e2d45] rounded-lg border border-[#1e2d45] bg-[#080b11]">
                    {Object.entries(usage.by_model).map(([modelKey, info]) => (
                      <div key={modelKey} className="flex items-center justify-between px-3 py-2 text-xs font-mono">
                        <span className="text-slate-200">{modelKey}</span>
                        <span className="text-slate-400">
                          {info.calls} calls · {info.tokens.toLocaleString()} tok · ${info.cost_usd.toFixed(5)}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
