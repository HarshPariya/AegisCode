"use client";

import React, { Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  ExternalLink,
  FolderGit2,
  GitBranch,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";
import { GitHubTokenConnectForm } from "@/components/GitHubTokenConnectForm";
import { api, BranchItem, GitHubInstallationItem, RepositoryItem } from "@/lib/api";

function RepositoriesContent() {
  const searchParams = useSearchParams();
  const [repos, setRepos] = useState<RepositoryItem[]>([]);
  const [installations, setInstallations] = useState<GitHubInstallationItem[]>([]);
  const [appConfigured, setAppConfigured] = useState(false);
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [branchesByRepo, setBranchesByRepo] = useState<Record<string, BranchItem[]>>({});
  const [loadingBranchesFor, setLoadingBranchesFor] = useState<string | null>(null);
  const [initialLoading, setInitialLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedSearch(search.trim()), 250);
    return () => window.clearTimeout(t);
  }, [search]);

  const loadData = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      const [statusRes, repoList] = await Promise.all([
        api.github.status(),
        api.repositories.list(debouncedSearch || undefined),
      ]);
      setAppConfigured(statusRes.app_configured);
      setInstallations(statusRes.installations);
      setRepos(repoList);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load repositories.");
    } finally {
      setInitialLoading(false);
      setRefreshing(false);
    }
  }, [debouncedSearch]);

  useEffect(() => {
    const instIdParam = searchParams.get("installation_id");
    const setupAction = searchParams.get("setup_action") || "install";
    const state = searchParams.get("state") || undefined;

    if (instIdParam) {
      const parsed = Number(instIdParam);
      if (!Number.isNaN(parsed)) {
        api.github
          .registerInstallation({ installation_id: parsed, setup_action: setupAction, state })
          .then((res) => {
            setNotice(`Registered GitHub App installation #${parsed} and synced ${res.synced_count} repositories.`);
            loadData();
          })
          .catch((err) => {
            setError(err instanceof Error ? err.message : "GitHub installation registration failed.");
            loadData();
          });
        return;
      }
    }
    loadData();
  }, [searchParams, loadData]);

  const handleInstallApp = async () => {
    setError(null);
    try {
      const res = await api.github.getInstallUrl();
      window.open(res.install_url, "_blank", "noopener,noreferrer");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not generate GitHub App install URL.");
    }
  };

  const handleSync = async () => {
    setSyncing(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.repositories.sync();
      setNotice(`Synced ${res.synced_count} repositories from GitHub.`);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Repository sync failed.");
    } finally {
      setSyncing(false);
    }
  };

  const handleDisconnect = async (installationId: number) => {
    setError(null);
    setNotice(null);
    try {
      await api.github.disconnectInstallation(installationId);
      setNotice("Disconnected GitHub installation and removed synced repository metadata.");
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to disconnect installation.");
    }
  };

  const handleInspectBranches = async (repoId: string) => {
    setLoadingBranchesFor(repoId);
    setError(null);
    try {
      const res = await api.repositories.listBranches(repoId);
      setBranchesByRepo((prev) => ({ ...prev, [repoId]: res.branches }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load branches from GitHub.");
    } finally {
      setLoadingBranchesFor(null);
    }
  };

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">Connected Repositories</h1>
          <p className="text-xs sm:text-sm text-slate-400">
            Authorize GitHub App installations or Personal Access Tokens, sync repositories, and inspect branches.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {appConfigured && (
            <button
              type="button"
              onClick={handleInstallApp}
              className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3.5 py-2 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25"
            >
              <GitBranch className="h-3.5 w-3.5" />
              <span>Install GitHub App</span>
            </button>
          )}
          <button
            type="button"
            onClick={handleSync}
            disabled={syncing || installations.length === 0}
            className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
            <span>{syncing ? "Syncing..." : "Sync Repositories"}</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {notice && (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-300">
          <div className="flex items-start gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
            <span>{notice}</span>
          </div>
          {repos.length > 0 && (
            <Link
              href="/tasks/new"
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400 shrink-0 self-start sm:self-auto"
            >
              <span>Create Task</span>
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
          )}
        </div>
      )}

      {/* Connections & PAT Form */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-100">Active GitHub Connections</h2>
            {appConfigured && (
              <button
                type="button"
                onClick={handleInstallApp}
                className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-semibold text-cyan-200 hover:bg-cyan-500/25"
              >
                <GitBranch className="h-3 w-3" />
                <span>Install GitHub App</span>
              </button>
            )}
          </div>
          {installations.length === 0 ? (
            <div className="space-y-2 text-xs text-slate-400">
              <p>
                No GitHub connection active in this workspace. Generate a scoped Personal Access Token on the right and click{" "}
                <span className="text-slate-200 font-medium">Connect Token</span> to import your repositories.
              </p>
              {!appConfigured && (
                <p className="text-[11px] text-slate-500">
                  GitHub App credentials (`GITHUB_APP_ID` / `GITHUB_PRIVATE_KEY`) are not configured on this server; encrypted PAT connection is active and ready.
                </p>
              )}
            </div>
          ) : (
            <div className="space-y-2">
              {installations.map((inst) => (
                <div
                  key={inst.id}
                  className="flex items-center justify-between rounded-lg border border-[#1e2d45] bg-[#080b11] px-3.5 py-2.5"
                >
                  <div>
                    <div className="text-xs font-semibold text-slate-100 flex items-center gap-2">
                      <GitBranch className="h-3.5 w-3.5 text-cyan-400" />
                      <span>{inst.account_login}</span>
                      <span className="rounded bg-cyan-500/10 px-1.5 py-0.5 text-[10px] font-mono uppercase text-cyan-300">
                        {inst.auth_type}
                      </span>
                    </div>
                    <div className="text-[11px] font-mono text-slate-500 mt-0.5">
                      ID: {inst.installation_id}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleDisconnect(inst.installation_id)}
                    title="Disconnect installation"
                    className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-1.5 text-rose-300 hover:bg-rose-500/20"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        <GitHubTokenConnectForm
          submitLabel="Connect Token"
          onSuccess={async (msg) => {
            setNotice(msg);
            await loadData();
          }}
          onError={setError}
        />
      </div>

      {/* Repository List */}
      <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-[#1e2d45] px-5 py-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <FolderGit2 className="h-4 w-4 text-cyan-400" />
            <span>Authorized Repositories ({repos.length})</span>
            {refreshing && !initialLoading && (
              <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-400" />
            )}
          </div>
          <div className="relative w-full sm:w-72">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter repositories..."
              className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
            />
          </div>
        </div>

        {initialLoading ? (
          <div className="p-10 flex items-center justify-center gap-2 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
            <span>Loading repositories...</span>
          </div>
        ) : repos.length === 0 ? (
          <div className="p-10 text-center text-xs text-slate-400">
            No repositories found. Connect GitHub above and click Sync Repositories.
          </div>
        ) : (
          <div className="divide-y divide-[#1e2d45]">
            {repos.map((repo) => {
              const branches = branchesByRepo[repo.id];
              return (
                <div key={repo.id} className="p-5 space-y-3">
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-slate-100 font-mono">
                          {repo.full_name}
                        </span>
                        <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-[10px] font-mono text-slate-300">
                          {repo.private ? "private" : "public"}
                        </span>
                        {repo.language && (
                          <span className="rounded bg-cyan-500/10 px-2 py-0.5 text-[10px] font-mono text-cyan-300">
                            {repo.language}
                          </span>
                        )}
                      </div>
                      {repo.description && (
                        <p className="text-xs text-slate-400 line-clamp-2">{repo.description}</p>
                      )}
                      <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-500">
                        <span className="inline-flex items-center gap-1">
                          <GitBranch className="h-3 w-3 text-cyan-400" />
                          <span>default: {repo.default_branch}</span>
                        </span>
                        {repo.last_indexed_commit && (
                          <span>HEAD: {repo.last_indexed_commit.slice(0, 7)}</span>
                        )}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => handleInspectBranches(repo.id)}
                        disabled={loadingBranchesFor === repo.id}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs text-slate-300 hover:border-cyan-500/40"
                      >
                        {loadingBranchesFor === repo.id ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <GitBranch className="h-3 w-3" />
                        )}
                        <span>Branches</span>
                      </button>

                      <a
                        href={`https://github.com/${repo.full_name}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-2.5 py-1.5 text-xs text-slate-300 hover:border-cyan-500/40"
                      >
                        <ExternalLink className="h-3 w-3" />
                      </a>

                      <Link
                        href={`/tasks/new?repo=${encodeURIComponent(repo.id)}&branch=${encodeURIComponent(repo.default_branch)}&type=full_repository_health_audit`}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25"
                      >
                        <span>Health Audit</span>
                      </Link>

                      <Link
                        href={`/tasks/new?repo=${encodeURIComponent(repo.id)}&branch=${encodeURIComponent(repo.default_branch)}`}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                      >
                        <Plus className="h-3 w-3" />
                        <span>New Task</span>
                      </Link>
                    </div>
                  </div>

                  {branches && (
                    <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                      <div className="text-[11px] font-mono uppercase text-slate-400 mb-2">
                        Remote Branches ({branches.length})
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {branches.slice(0, 20).map((b) => (
                          <Link
                            key={b.name}
                            href={`/tasks/new?repo=${encodeURIComponent(repo.id)}&branch=${encodeURIComponent(b.name)}`}
                            className="inline-flex items-center gap-1 rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-1 text-[11px] font-mono text-slate-300 hover:border-cyan-500/40 hover:text-cyan-300"
                          >
                            <GitBranch className="h-3 w-3 text-cyan-400" />
                            <span>{b.name}</span>
                            {b.protected && <span className="text-amber-400">· protected</span>}
                          </Link>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

export default function RepositoriesPage() {
  return (
    <Suspense
      fallback={
        <div className="mx-auto max-w-7xl px-4 py-12 text-xs font-mono text-slate-400">
          Loading repositories...
        </div>
      }
    >
      <RepositoriesContent />
    </Suspense>
  );
}
