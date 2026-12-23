"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AlertCircle, History, Loader2, RefreshCw, Search, ShieldCheck, Terminal } from "lucide-react";
import { api, TaskItem } from "@/lib/api";
import StatusBadge from "@/components/StatusBadge";

interface AuditEntry {
  id: string;
  action: string;
  actor_type: string;
  actor_id?: string | null;
  resource: string;
  result: string;
  details: Record<string, unknown>;
  created_at: string;
}

export default function HistoryPage() {
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [audits, setAudits] = useState<AuditEntry[]>([]);
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [tab, setTab] = useState<"tasks" | "audit">("tasks");
  const [initialLoading, setInitialLoading] = useState(true);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedSearch(search.trim()), 250);
    return () => window.clearTimeout(t);
  }, [search]);

  const loadHistory = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.history.get(debouncedSearch || undefined);
      setTasks(res.tasks);
      setAudits(res.audit_logs);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load workspace history.");
    } finally {
      setInitialLoading(false);
      setLoading(false);
    }
  }, [debouncedSearch]);

  useEffect(() => {
    loadHistory();
  }, [loadHistory]);

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">Task & Security Audit History</h1>
          <p className="text-xs sm:text-sm text-slate-400">
            Immutable workspace audit trail covering task execution, human approvals, repository connections, and policy changes.
          </p>
        </div>
        <button
          type="button"
          onClick={loadHistory}
          className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-2 text-xs text-slate-300 hover:border-cyan-500/40 self-start"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Refresh</span>
        </button>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setTab("tasks")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-xs font-medium ${
              tab === "tasks"
                ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/40"
                : "border border-[#1e2d45] bg-[#0d1321] text-slate-400"
            }`}
          >
            <Terminal className="h-3.5 w-3.5" />
            <span>Task Archive ({tasks.length})</span>
          </button>
          <button
            type="button"
            onClick={() => setTab("audit")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-xs font-medium ${
              tab === "audit"
                ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/40"
                : "border border-[#1e2d45] bg-[#0d1321] text-slate-400"
            }`}
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            <span>Audit Log ({audits.length})</span>
          </button>
        </div>

        <div className="relative w-full sm:w-72">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter history..."
            className="w-full rounded-lg border border-[#1e2d45] bg-[#0d1321] py-2 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
          />
        </div>
      </div>

      <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
        {initialLoading ? (
          <div className="p-12 flex items-center justify-center gap-2 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
            <span>Loading history...</span>
          </div>
        ) : tab === "tasks" ? (
          tasks.length === 0 ? (
            <div className="p-12 text-center text-xs text-slate-400">No historical tasks found.</div>
          ) : (
            <div className="divide-y divide-[#1e2d45]">
              {tasks.map((t) => (
                <Link
                  key={t.id}
                  href={`/tasks/${t.id}`}
                  className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 px-5 py-4 hover:bg-[#080b11]/50"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="text-sm font-medium text-slate-100 truncate">{t.title}</div>
                    <div className="text-[11px] font-mono text-slate-400">
                      {t.repository_full_name || t.repository_id} · {t.target_branch} ·{" "}
                      {new Date(t.created_at).toLocaleString()}
                    </div>
                  </div>
                  <StatusBadge status={t.status} />
                </Link>
              ))}
            </div>
          )
        ) : audits.length === 0 ? (
          <div className="p-12 text-center space-y-2">
            <History className="h-8 w-8 text-slate-600 mx-auto" />
            <p className="text-xs text-slate-400">No security audit logs recorded yet.</p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-[#1e2d45] bg-[#080b11] font-mono text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="px-4 py-3">Timestamp</th>
                  <th className="px-4 py-3">Action</th>
                  <th className="px-4 py-3">Actor</th>
                  <th className="px-4 py-3">Resource</th>
                  <th className="px-4 py-3">Result</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1e2d45]">
                {audits.map((a) => (
                  <tr key={a.id} className="hover:bg-[#080b11]/40">
                    <td className="px-4 py-3 font-mono text-slate-400 whitespace-nowrap">
                      {new Date(a.created_at).toLocaleString()}
                    </td>
                    <td className="px-4 py-3 font-mono text-cyan-300">{a.action}</td>
                    <td className="px-4 py-3 font-mono text-slate-300">
                      {a.actor_type}:{a.actor_id || "system"}
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-400">{a.resource}</td>
                    <td className="px-4 py-3 font-mono text-slate-200">{a.result}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
