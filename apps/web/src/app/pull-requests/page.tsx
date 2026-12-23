"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  ExternalLink,
  GitBranch,
  GitCommit,
  GitPullRequest,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { api, PullRequestItem } from "@/lib/api";

export default function PullRequestsPage() {
  const [prs, setPrs] = useState<PullRequestItem[]>([]);
  const [stateFilter, setStateFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadPrs = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await api.pullRequests.list(stateFilter || undefined);
      setPrs(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load Pull Requests.");
    } finally {
      setLoading(false);
    }
  }, [stateFilter]);

  useEffect(() => {
    loadPrs();
  }, [loadPrs]);

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">GitHub Pull Requests</h1>
          <p className="text-xs sm:text-sm text-slate-400">
            Real Pull Requests committed and opened on GitHub after passing verification and human approval.
          </p>
        </div>

        <div className="flex items-center gap-2">
          {["", "open", "merged", "closed"].map((st) => (
            <button
              key={st || "all"}
              type="button"
              onClick={() => setStateFilter(st)}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                stateFilter === st
                  ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/40"
                  : "border border-[#1e2d45] bg-[#0d1321] text-slate-400 hover:text-slate-100"
              }`}
            >
              {st ? st.charAt(0).toUpperCase() + st.slice(1) : "All"}
            </button>
          ))}
          <button
            type="button"
            onClick={loadPrs}
            className="rounded-lg border border-[#1e2d45] bg-[#0d1321] p-2 text-slate-300 hover:border-cyan-500/40"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
        {loading ? (
          <div className="p-12 flex items-center justify-center gap-2 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
            <span>Loading Pull Requests...</span>
          </div>
        ) : prs.length === 0 ? (
          <div className="p-12 text-center space-y-2">
            <GitPullRequest className="h-8 w-8 text-slate-600 mx-auto" />
            <p className="text-sm text-slate-300">No Pull Requests found yet.</p>
            <p className="text-xs text-slate-500">
              Completed tasks automatically commit to a branch and open a verified GitHub Pull Request.
            </p>
          </div>
        ) : (
          <div className="divide-y divide-[#1e2d45]">
            {prs.map((pr) => {
              const url = pr.html_url || pr.github_pr_url;
              const num = pr.pr_number || pr.github_pr_number;
              const state = (pr.state || pr.status || "open").toLowerCase();
              return (
                <div
                  key={pr.id}
                  className="p-5 flex flex-col md:flex-row md:items-center justify-between gap-4"
                >
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`rounded-full border px-2.5 py-0.5 text-[10px] font-mono uppercase ${
                          state === "merged"
                            ? "border-violet-500/40 bg-violet-500/15 text-violet-300"
                            : state === "open"
                            ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            : "border-slate-600/40 bg-slate-800 text-slate-400"
                        }`}
                      >
                        {state}
                      </span>
                      <span className="text-xs font-mono text-slate-400">
                        {pr.repository_full_name || pr.repository_id} {num ? `#${num}` : ""}
                      </span>
                    </div>
                    <div className="text-base font-semibold text-slate-100">{pr.title}</div>
                    <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-400">
                      <span className="inline-flex items-center gap-1">
                        <GitBranch className="h-3 w-3 text-cyan-400" />
                        <span>
                          {pr.head_branch} -&gt; {pr.base_branch}
                        </span>
                      </span>
                      {pr.commit_sha && (
                        <span className="inline-flex items-center gap-1">
                          <GitCommit className="h-3 w-3" />
                          <span>{pr.commit_sha.slice(0, 7)}</span>
                        </span>
                      )}
                      {pr.diff_summary && <span>{pr.diff_summary}</span>}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    <Link
                      href={`/tasks/${pr.task_id}`}
                      className="rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs text-slate-200 hover:border-cyan-500/40"
                    >
                      Inspect Task
                    </Link>
                    {url && (
                      <a
                        href={url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                      >
                        <span>View on GitHub</span>
                        <ExternalLink className="h-3.5 w-3.5" />
                      </a>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
