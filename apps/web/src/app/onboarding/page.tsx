"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  FolderGit2,
  GitBranch,
  Loader2,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import { GitHubTokenConnectForm } from "@/components/GitHubTokenConnectForm";
import { api, ReadinessResponse, RepositoryItem, UserProfile } from "@/lib/api";

export default function OnboardingPage() {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [ready, setReady] = useState<ReadinessResponse | null>(null);
  const [ghStatus, setGhStatus] = useState<{
    app_configured: boolean;
    connected: boolean;
    installations_count: number;
    repositories_count: number;
  } | null>(null);
  const [repos, setRepos] = useState<RepositoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const loadState = async () => {
    setLoading(true);
    setError(null);
    try {
      const [meRes, readyRes, ghRes, repoRes] = await Promise.allSettled([
        api.auth.me(),
        api.system.ready(),
        api.github.status(),
        api.repositories.list(),
      ]);
      if (meRes.status === "fulfilled") setUser(meRes.value);
      if (readyRes.status === "fulfilled") setReady(readyRes.value);
      if (ghRes.status === "fulfilled") setGhStatus(ghRes.value);
      if (repoRes.status === "fulfilled") setRepos(repoRes.value);
      const firstErr = [meRes, ghRes, repoRes].find((r) => r.status === "rejected");
      if (firstErr && firstErr.status === "rejected") {
        setError(firstErr.reason instanceof Error ? firstErr.reason.message : "Failed to load onboarding status.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load workspace onboarding status.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadState();
  }, []);

  const handleInstallGitHubApp = async () => {
    setError(null);
    try {
      const res = await api.github.getInstallUrl();
      window.open(res.install_url, "_blank", "noopener,noreferrer");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not generate GitHub App installation URL.");
    }
  };

  return (
    <div className="mx-auto max-w-4xl px-4 py-10 sm:px-6 space-y-6">
      <div className="space-y-2">
        <span className="inline-flex items-center gap-1.5 rounded-full border border-cyan-500/30 bg-cyan-500/10 px-3 py-1 text-xs font-mono text-cyan-300">
          <ShieldCheck className="h-3.5 w-3.5" />
          <span>Workspace Setup</span>
        </span>
        <h1 className="text-2xl sm:text-3xl font-bold text-slate-100">
          Configure your AegisCode engineering workspace
        </h1>
        <p className="text-sm text-slate-400">
          Verify platform readiness, authorize GitHub repositories, and launch your first autonomous task.
        </p>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {successMsg && (
        <div className="flex items-start gap-2 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-300">
          <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{successMsg}</span>
        </div>
      )}

      {loading ? (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-12 flex items-center justify-center gap-2 text-sm text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
          <span>Checking workspace and runtime readiness...</span>
        </div>
      ) : (
        <div className="space-y-4">
          {/* Step 1: Workspace & Platform Readiness */}
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 space-y-4">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-3">
                <CheckCircle2 className="h-5 w-5 text-emerald-400" />
                <div>
                  <h2 className="text-base font-semibold text-slate-100">
                    1. Workspace & Control Plane Ready
                  </h2>
                  <p className="text-xs text-slate-400">
                    {user?.organization_name || "Personal Workspace"} · Role: {user?.role || "owner"}
                  </p>
                </div>
              </div>
              <span className="text-xs font-mono text-emerald-400 uppercase">Verified</span>
            </div>

            {ready && (
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Database</div>
                  <div className={ready.database.connected ? "text-emerald-400 font-mono mt-1" : "text-rose-400 font-mono mt-1"}>
                    {ready.database.connected ? "MongoDB Connected" : "Unavailable"}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Coder Runtime / LLM</div>
                  <div className="text-cyan-300 font-mono mt-1 truncate">
                    {ready.coder_runtime} · {ready.llm.primary_provider}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Execution Sandbox</div>
                  <div className={ready.sandbox.ready ? "text-emerald-400 font-mono mt-1" : "text-amber-300 font-mono mt-1"}>
                    {ready.sandbox.provider} ({ready.sandbox.ready ? "ready" : "needs config"})
                  </div>
                </div>
              </div>
            )}
          </div>

          {/* Step 2: Connect GitHub */}
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 space-y-4">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-3">
                {ghStatus?.connected ? (
                  <CheckCircle2 className="h-5 w-5 text-emerald-400" />
                ) : (
                  <GitBranch className="h-5 w-5 text-cyan-400" />
                )}
                <div>
                  <h2 className="text-base font-semibold text-slate-100">
                    2. Connect Authorized GitHub Repositories
                  </h2>
                  <p className="text-xs text-slate-400">
                    {ghStatus?.connected
                      ? `${repos.length} repositories synced across ${ghStatus.installations_count} connection(s).`
                      : "Install the AegisCode GitHub App or connect via an encrypted Personal Access Token."}
                  </p>
                </div>
              </div>
              <span
                className={`text-xs font-mono uppercase ${
                  ghStatus?.connected ? "text-emerald-400" : "text-amber-300"
                }`}
              >
                {ghStatus?.connected ? "Connected" : "Required"}
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              {ghStatus?.app_configured ? (
                <button
                  type="button"
                  onClick={handleInstallGitHubApp}
                  className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                >
                  <GitBranch className="h-4 w-4" />
                  <span>Install GitHub App</span>
                </button>
              ) : (
                <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                  GitHub App environment credentials are not configured on this server; you can connect securely using a scoped Personal Access Token below.
                </div>
              )}
              <Link
                href="/repositories"
                className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs font-medium text-slate-200 hover:border-cyan-500/40"
              >
                <FolderGit2 className="h-3.5 w-3.5" />
                <span>Manage Repositories</span>
              </Link>
            </div>

            <GitHubTokenConnectForm
              compact
              submitLabel="Connect & Sync"
              onSuccess={async (msg) => {
                setSuccessMsg(msg);
                await loadState();
              }}
              onError={setError}
            />
          </div>

          {/* Step 3: Launch */}
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
            <div className="flex items-start gap-3">
              <Terminal className="h-5 w-5 text-cyan-400 mt-0.5" />
              <div>
                <h2 className="text-base font-semibold text-slate-100">
                  3. Run Your First Engineering Task
                </h2>
                <p className="text-xs text-slate-400">
                  Select a repository, choose a base branch, and let AegisCode plan, code, test, and open a PR.
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2.5 shrink-0">
              <Link
                href="/dashboard"
                className="rounded-lg border border-[#1e2d45] bg-[#080b11] px-4 py-2 text-xs font-medium text-slate-200 hover:border-cyan-500/40"
              >
                Open Dashboard
              </Link>
              <Link
                href="/tasks/new"
                className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
              >
                <span>New Task</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
