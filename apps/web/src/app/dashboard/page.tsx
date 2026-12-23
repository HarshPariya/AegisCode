"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  Activity,
  AlertCircle,
  ArrowRight,
  Bot,
  CheckCircle2,
  Cpu,
  FolderGit2,
  GitPullRequest,
  Loader2,
  Plus,
  RefreshCw,
  ShieldAlert,
  Terminal,
  XCircle,
} from "lucide-react";
import {
  AgentRunItem,
  api,
  MetricsResponse,
  ReadinessResponse,
  TaskItem,
} from "@/lib/api";
import StatusBadge from "@/components/StatusBadge";

export default function DashboardPage() {
  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [recentRuns, setRecentRuns] = useState<AgentRunItem[]>([]);
  const [ready, setReady] = useState<ReadinessResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadDashboard = async () => {
    setLoading(true);
    setError(null);
    try {
      const [mRes, tRes, aRes, rRes] = await Promise.allSettled([
        api.metrics.get(),
        api.tasks.list(),
        api.agents.listOverview(),
        api.system.ready(),
      ]);
      const errors: string[] = [];
      if (mRes.status === "fulfilled") {
        setMetrics(mRes.value);
      } else {
        errors.push(mRes.reason instanceof Error ? mRes.reason.message : "Failed to load metrics");
      }
      if (tRes.status === "fulfilled") {
        setTasks(tRes.value.slice(0, 8));
      } else {
        errors.push(tRes.reason instanceof Error ? tRes.reason.message : "Failed to load tasks");
      }
      if (aRes.status === "fulfilled") {
        setRecentRuns(aRes.value.recent_runs.slice(0, 6));
      }
      if (rRes.status === "fulfilled") {
        setReady(rRes.value);
      }
      if (errors.length > 0) {
        setError(errors[0]);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load engineering dashboard.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadDashboard();
  }, []);

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">
            Engineering Overview
          </h1>
          <p className="text-xs sm:text-sm text-slate-400">
            Real-time autonomous task pipeline, sandbox telemetry, and GitHub Pull Request status.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            onClick={loadDashboard}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-2 text-xs font-medium text-slate-300 hover:border-cyan-500/40"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
          <Link
            href="/tasks/new"
            className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New Engineering Task</span>
          </Link>
        </div>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {ready && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] px-4 py-3 flex items-center justify-between">
            <div>
              <div className="text-[11px] font-mono uppercase text-slate-400">Database</div>
              <div className="text-xs font-semibold text-slate-100 mt-0.5">
                {ready.database.connected ? "MongoDB Atlas OK" : "Disconnected"}
              </div>
            </div>
            {ready.database.connected ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            ) : (
              <XCircle className="h-4 w-4 text-rose-400" />
            )}
          </div>
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] px-4 py-3 flex items-center justify-between">
            <div>
              <div className="text-[11px] font-mono uppercase text-slate-400">Coder Runtime</div>
              <div className="text-xs font-semibold text-cyan-300 mt-0.5">{ready.coder_runtime}</div>
            </div>
            <Cpu className="h-4 w-4 text-cyan-400" />
          </div>
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] px-4 py-3 flex items-center justify-between">
            <div>
              <div className="text-[11px] font-mono uppercase text-slate-400">LLM Gateway</div>
              <div className="text-xs font-semibold text-slate-100 mt-0.5 truncate max-w-[140px]">
                {ready.llm.primary_provider}/{ready.llm.primary_model}
              </div>
            </div>
            <Activity
              className={`h-4 w-4 ${
                ready.llm.primary_configured ? "text-emerald-400" : "text-amber-400"
              }`}
            />
          </div>
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] px-4 py-3 flex items-center justify-between">
            <div>
              <div className="text-[11px] font-mono uppercase text-slate-400">Sandbox</div>
              <div className="text-xs font-semibold text-slate-100 mt-0.5">
                {ready.sandbox.provider} ({ready.sandbox.ready ? "Ready" : "Unavailable"})
              </div>
            </div>
            <Terminal
              className={`h-4 w-4 ${ready.sandbox.ready ? "text-emerald-400" : "text-rose-400"}`}
            />
          </div>
        </div>
      )}

      {loading && !metrics ? (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-12 flex items-center justify-center gap-2 text-sm text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
          <span>Loading telemetry...</span>
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5">
              <div className="flex items-center justify-between text-xs text-slate-400">
                <span>Active Tasks</span>
                <Terminal className="h-4 w-4 text-cyan-400" />
              </div>
              <div className="mt-2 text-2xl font-bold text-slate-100">
                {metrics?.active_tasks ?? 0}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                {metrics?.total_tasks ?? 0} total tasks
              </div>
            </div>

            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5">
              <div className="flex items-center justify-between text-xs text-slate-400">
                <span>Completed Tasks</span>
                <CheckCircle2 className="h-4 w-4 text-emerald-400" />
              </div>
              <div className="mt-2 text-2xl font-bold text-slate-100">
                {metrics?.completed_tasks ?? 0}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                {metrics?.failed_tasks ?? 0} failed · {metrics?.success_rate ?? 0}% success
              </div>
            </div>

            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5">
              <div className="flex items-center justify-between text-xs text-slate-400">
                <span>Pull Requests</span>
                <GitPullRequest className="h-4 w-4 text-cyan-400" />
              </div>
              <div className="mt-2 text-2xl font-bold text-slate-100">
                {metrics?.open_prs ?? 0}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                {metrics?.merged_prs ?? 0} merged · {metrics?.total_prs ?? 0} total
              </div>
            </div>

            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5">
              <div className="flex items-center justify-between text-xs text-slate-400">
                <span>Token Usage</span>
                <Bot className="h-4 w-4 text-cyan-400" />
              </div>
              <div className="mt-2 text-2xl font-bold text-slate-100">
                {(metrics?.tokens_consumed ?? 0).toLocaleString()}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                Est. ${(metrics?.estimated_cost_usd ?? 0).toFixed(4)} USD
              </div>
            </div>
          </div>

          {(metrics?.pending_approvals ?? 0) > 0 && (
            <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
              <div className="flex items-center gap-3">
                <ShieldAlert className="h-5 w-5 text-amber-400 shrink-0" />
                <div>
                  <div className="text-sm font-semibold text-amber-200">
                    {metrics?.pending_approvals} task(s) awaiting human approval
                  </div>
                  <div className="text-xs text-amber-200/80">
                    Review plans or diffs before execution proceeds to GitHub branch & Pull Request creation.
                  </div>
                </div>
              </div>
              <Link
                href="/approvals"
                className="inline-flex items-center gap-1.5 rounded-lg bg-amber-400 px-3.5 py-2 text-xs font-semibold text-slate-950 hover:bg-amber-300 shrink-0"
              >
                <span>Open Approval Center</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </div>
          )}

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            {/* Recent Tasks */}
            <div className="lg:col-span-2 rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
              <div className="flex items-center justify-between border-b border-[#1e2d45] px-5 py-4">
                <div className="flex items-center gap-2">
                  <Terminal className="h-4 w-4 text-cyan-400" />
                  <h2 className="text-sm font-semibold text-slate-100">Recent Engineering Tasks</h2>
                </div>
                <Link href="/tasks" className="text-xs text-cyan-400 hover:underline">
                  View all
                </Link>
              </div>
              {tasks.length === 0 ? (
                <div className="p-8 text-center space-y-3">
                  <p className="text-sm text-slate-400">No engineering tasks have been queued yet.</p>
                  <div className="flex justify-center gap-2">
                    <Link
                      href="/repositories"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-200 hover:border-cyan-500/40"
                    >
                      <FolderGit2 className="h-3.5 w-3.5" />
                      <span>Connect Repository</span>
                    </Link>
                    <Link
                      href="/tasks/new"
                      className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-3 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                    >
                      <Plus className="h-3.5 w-3.5" />
                      <span>Create Task</span>
                    </Link>
                  </div>
                </div>
              ) : (
                <div className="divide-y divide-[#1e2d45]">
                  {tasks.map((task) => (
                    <Link
                      key={task.id}
                      href={`/tasks/${task.id}`}
                      className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 px-5 py-3.5 hover:bg-[#080b11]/60 transition-colors"
                    >
                      <div className="min-w-0 space-y-1">
                        <div className="text-sm font-medium text-slate-100 truncate">
                          {task.title}
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400 font-mono">
                          <span>{task.repository_full_name || task.repository_id}</span>
                          <span>·</span>
                          <span>{task.target_branch}</span>
                          {task.pull_request_number ? (
                            <>
                              <span>·</span>
                              <span className="text-cyan-400">PR #{task.pull_request_number}</span>
                            </>
                          ) : null}
                        </div>
                      </div>
                      <div className="flex items-center gap-3 shrink-0">
                        <StatusBadge status={task.status} />
                        <ArrowRight className="h-3.5 w-3.5 text-slate-500" />
                      </div>
                    </Link>
                  ))}
                </div>
              )}
            </div>

            {/* Recent Agent Telemetry */}
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
              <div className="flex items-center justify-between border-b border-[#1e2d45] px-5 py-4">
                <div className="flex items-center gap-2">
                  <Bot className="h-4 w-4 text-cyan-400" />
                  <h2 className="text-sm font-semibold text-slate-100">Recent Agent Runs</h2>
                </div>
                <Link href="/agents" className="text-xs text-cyan-400 hover:underline">
                  Telemetry
                </Link>
              </div>
              {recentRuns.length === 0 ? (
                <div className="p-6 text-center text-xs text-slate-400">
                  No agent runs recorded in this workspace yet.
                </div>
              ) : (
                <div className="divide-y divide-[#1e2d45]">
                  {recentRuns.map((run) => (
                    <Link
                      key={run.id}
                      href={`/tasks/${run.task_id}`}
                      className="block px-5 py-3 hover:bg-[#080b11]/60 transition-colors space-y-1"
                    >
                      <div className="flex items-center justify-between">
                        <span className="text-xs font-mono uppercase text-cyan-300">{run.agent}</span>
                        <span
                          className={`text-[11px] font-mono ${
                            run.status === "completed"
                              ? "text-emerald-400"
                              : run.status === "failed"
                              ? "text-rose-400"
                              : "text-amber-300"
                          }`}
                        >
                          {run.status}
                        </span>
                      </div>
                      <div className="text-[11px] text-slate-400 truncate">
                        {run.summary || run.model_name}
                      </div>
                      <div className="flex items-center justify-between text-[11px] font-mono text-slate-500">
                        <span>{(run.input_tokens + run.output_tokens).toLocaleString()} tok</span>
                        <span>{run.duration_seconds}s</span>
                      </div>
                    </Link>
                  ))}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
