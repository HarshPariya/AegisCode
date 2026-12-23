"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  CheckCircle2,
  ExternalLink,
  Loader2,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { api, ApprovalItem } from "@/lib/api";

export default function ApprovalsPage() {
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [filter, setFilter] = useState<string>("pending");
  const [notesById, setNotesById] = useState<Record<string, string>>({});
  const [actingId, setActingId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadApprovals = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await api.approvals.list(filter || undefined);
      setApprovals(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load approval requests.");
    } finally {
      setLoading(false);
    }
  }, [filter]);

  useEffect(() => {
    loadApprovals();
  }, [loadApprovals]);

  const handleDecision = async (approvalId: string, action: "approve" | "reject") => {
    setActingId(approvalId);
    setError(null);
    setNotice(null);
    try {
      const reason = notesById[approvalId]?.trim() || undefined;
      if (action === "approve") {
        const res = await api.approvals.approve(approvalId, reason);
        setNotice(`Approved. Task transitioned to ${res.task_status} for durable worker resume.`);
      } else {
        const res = await api.approvals.reject(approvalId, reason);
        setNotice(`Rejected. Task halted (${res.task_status}).`);
      }
      await loadApprovals();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to submit approval decision.");
    } finally {
      setActingId(null);
    }
  };

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:px-6 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">Human Approval Center</h1>
          <p className="text-xs sm:text-sm text-slate-400">
            Enforce human oversight before high-risk implementation plans, sensitive changes, commits, or GitHub Pull Requests execute.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {["pending", "approved", "rejected", ""].map((tab) => (
            <button
              key={tab || "all"}
              type="button"
              onClick={() => setFilter(tab)}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                filter === tab
                  ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/40"
                  : "border border-[#1e2d45] bg-[#0d1321] text-slate-400 hover:text-slate-100"
              }`}
            >
              {tab ? tab.charAt(0).toUpperCase() + tab.slice(1) : "All"}
            </button>
          ))}
          <button
            type="button"
            onClick={loadApprovals}
            className="rounded-lg border border-[#1e2d45] bg-[#0d1321] p-2 text-slate-300 hover:border-cyan-500/40"
            title="Refresh approvals"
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

      {notice && (
        <div className="flex items-start gap-2 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-300">
          <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{notice}</span>
        </div>
      )}

      {loading ? (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-12 flex items-center justify-center gap-2 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
          <span>Loading approvals...</span>
        </div>
      ) : approvals.length === 0 ? (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-12 text-center space-y-2">
          <ShieldAlert className="h-8 w-8 text-slate-600 mx-auto" />
          <p className="text-sm text-slate-300">No {filter || ""} approval requests found.</p>
          <p className="text-xs text-slate-500">
            Approvals are created automatically by backend policy checks when tasks reach plan or PR gates.
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {approvals.map((app) => (
            <div
              key={app.id}
              className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4"
            >
              <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[10px] font-mono uppercase text-cyan-300">
                      {app.approval_type.replace(/_/g, " ")}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 text-[10px] font-mono uppercase ${
                        app.risk_level === "CRITICAL" || app.risk_level === "HIGH"
                          ? "bg-rose-500/15 text-rose-300 border border-rose-500/30"
                          : "bg-amber-500/15 text-amber-300 border border-amber-500/30"
                      }`}
                    >
                      Risk: {app.risk_level}
                    </span>
                    <span className="text-xs font-mono text-slate-400">
                      Status: {app.status.toUpperCase()}
                    </span>
                  </div>
                  <h2 className="text-base font-semibold text-slate-100">{app.action}</h2>
                  <p className="text-xs text-slate-300">{app.reason}</p>
                </div>

                <Link
                  href={`/tasks/${app.task_id}`}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs text-cyan-300 hover:border-cyan-500/40 shrink-0"
                >
                  <span>Inspect Task</span>
                  <ExternalLink className="h-3 w-3" />
                </Link>
              </div>

              {app.diff && (
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 overflow-x-auto max-h-64">
                  <pre className="text-[11px] font-mono text-slate-300 whitespace-pre">{app.diff}</pre>
                </div>
              )}

              {app.status === "pending" ? (
                <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 pt-2 border-t border-[#1e2d45]">
                  <input
                    type="text"
                    value={notesById[app.id] || ""}
                    onChange={(e) =>
                      setNotesById((prev) => ({ ...prev, [app.id]: e.target.value }))
                    }
                    placeholder="Optional reviewer decision note..."
                    className="flex-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
                  />
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={actingId === app.id}
                      onClick={() => handleDecision(app.id, "reject")}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3.5 py-2 text-xs font-semibold text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      <span>Reject</span>
                    </button>
                    <button
                      type="button"
                      disabled={actingId === app.id}
                      onClick={() => handleDecision(app.id, "approve")}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
                    >
                      {actingId === app.id ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <CheckCircle2 className="h-3.5 w-3.5" />
                      )}
                      <span>Approve & Resume</span>
                    </button>
                  </div>
                </div>
              ) : (
                app.decision_note && (
                  <div className="text-xs text-slate-400 border-t border-[#1e2d45] pt-2">
                    Reviewer note: <span className="text-slate-200">{app.decision_note}</span>
                  </div>
                )
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
