"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowRight,
  Ban,
  GitBranch,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Terminal,
} from "lucide-react";
import { api, TaskItem } from "@/lib/api";
import StatusBadge from "@/components/StatusBadge";

const STATUS_FILTERS = [
  "",
  "QUEUED",
  "WAITING_FOR_PLAN_APPROVAL",
  "IMPLEMENTATION",
  "TESTING",
  "WAITING_FOR_APPROVAL",
  "COMPLETED",
  "FAILED",
  "BLOCKED",
  "CANCELLED",
];

export default function TasksPage() {
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [initialLoading, setInitialLoading] = useState(true);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedSearch(search.trim()), 250);
    return () => window.clearTimeout(t);
  }, [search]);

  const loadTasks = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await api.tasks.list({
        status: statusFilter || undefined,
        search: debouncedSearch || undefined,
      });
      setTasks(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load engineering tasks.");
    } finally {
      setInitialLoading(false);
      setLoading(false);
    }
  }, [debouncedSearch, statusFilter]);

  useEffect(() => {
    loadTasks();
  }, [loadTasks]);

  const handleCancel = async (taskId: string) => {
    try {
      await api.tasks.cancel(taskId);
      await loadTasks();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to cancel task.");
    }
  };

  const handleRetry = async (taskId: string) => {
    try {
      await api.tasks.retry(taskId);
      await loadTasks();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to retry task.");
    }
  };

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">Engineering Tasks</h1>
          <p className="text-xs sm:text-sm text-slate-400">
            Track autonomous tasks across planning, sandboxed implementation, verification, and PR creation.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            onClick={loadTasks}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-2 text-xs font-medium text-slate-300 hover:border-cyan-500/40"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
          <Link
            href="/tasks/new?type=full_repository_health_audit"
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3.5 py-2 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>Health Audit</span>
          </Link>
          <Link
            href="/tasks/new"
            className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New Task</span>
          </Link>
        </div>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      <div className="flex flex-col sm:flex-row gap-3">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search by task title or repository..."
            className="w-full rounded-lg border border-[#1e2d45] bg-[#0d1321] py-2 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
          />
        </div>
        <select
          value={typeFilter}
          onChange={(e) => setTypeFilter(e.target.value)}
          className="rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
        >
          <option value="">All Task Types</option>
          <option value="full_repository_health_audit">Full Repository Health Audits</option>
          <option value="engineering_task">Engineering Tasks</option>
        </select>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
        >
          {STATUS_FILTERS.map((st) => (
            <option key={st || "ALL"} value={st}>
              {st ? st.replace(/_/g, " ") : "All Workflow States"}
            </option>
          ))}
        </select>
      </div>

      <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
        {initialLoading ? (
          <div className="p-12 flex items-center justify-center gap-2 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
            <span>Loading tasks...</span>
          </div>
        ) : tasks.length === 0 ? (
          <div className="p-12 text-center space-y-3">
            <Terminal className="h-8 w-8 text-slate-600 mx-auto" />
            <p className="text-sm text-slate-400">No tasks match the current filters.</p>
            <Link
              href="/tasks/new"
              className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>Create Engineering Task</span>
            </Link>
          </div>
        ) : (
          <div className="divide-y divide-[#1e2d45]">
            {tasks
              .filter((t) => !typeFilter || (t.task_type || "engineering_task") === typeFilter)
              .map((task) => {
              const canRetry = ["FAILED", "BLOCKED", "CANCELLED"].includes(task.status);
              const canCancel = !["COMPLETED", "CANCELLED"].includes(task.status);
              return (
                <div
                  key={task.id}
                  className="p-5 flex flex-col md:flex-row md:items-center justify-between gap-4 hover:bg-[#080b11]/40 transition-colors"
                >
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <Link
                        href={`/tasks/${task.id}`}
                        className="text-sm font-semibold text-slate-100 hover:text-cyan-400 transition-colors"
                      >
                        {task.title}
                      </Link>
                      <StatusBadge status={task.status} />
                      {task.task_type === "full_repository_health_audit" && (
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-mono uppercase ${
                            task.audit_mode === "audit_only"
                              ? "border-cyan-400/40 bg-cyan-500/10 text-cyan-200"
                              : "border-emerald-400/40 bg-emerald-500/10 text-emerald-200"
                          }`}
                        >
                          {task.audit_mode === "audit_only" ? "AUDIT ONLY" : "AUDIT & FIX"}
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-slate-400 line-clamp-2">{task.description}</p>
                    <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-500">
                      <span>{task.repository_full_name || task.repository_id}</span>
                      <span className="inline-flex items-center gap-1">
                        <GitBranch className="h-3 w-3 text-cyan-400" />
                        <span>{task.target_branch}</span>
                      </span>
                      <span>{task.tokens_consumed.toLocaleString()} tok</span>
                      <span>${task.estimated_cost_usd.toFixed(4)}</span>
                      {task.pull_request_url && (
                        <a
                          href={task.pull_request_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-cyan-400 hover:underline"
                        >
                          PR #{task.pull_request_number}
                        </a>
                      )}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {canRetry && (
                      <button
                        type="button"
                        onClick={() => handleRetry(task.id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1.5 text-xs text-cyan-300 hover:bg-cyan-500/20"
                      >
                        <RotateCcw className="h-3 w-3" />
                        <span>Retry</span>
                      </button>
                    )}
                    {canCancel && (
                      <button
                        type="button"
                        onClick={() => handleCancel(task.id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-300 hover:bg-rose-500/20"
                      >
                        <Ban className="h-3 w-3" />
                        <span>Cancel</span>
                      </button>
                    )}
                    <Link
                      href={`/tasks/${task.id}`}
                      className="inline-flex items-center gap-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/40"
                    >
                      <span>Inspect</span>
                      <ArrowRight className="h-3 w-3" />
                    </Link>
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
