"use client";

import React from "react";

const STATUS_STYLES: Record<string, string> = {
  CREATED: "border-slate-600/40 bg-slate-800/60 text-slate-300",
  QUEUED: "border-sky-500/30 bg-sky-500/10 text-sky-300",
  REPOSITORY_ANALYSIS: "border-cyan-500/30 bg-cyan-500/10 text-cyan-300",
  PLANNING: "border-indigo-500/30 bg-indigo-500/10 text-indigo-300",
  WAITING_FOR_PLAN_APPROVAL: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  IMPLEMENTATION: "border-cyan-400/40 bg-cyan-500/15 text-cyan-200",
  TESTING: "border-violet-500/30 bg-violet-500/10 text-violet-300",
  REPAIRING: "border-orange-500/30 bg-orange-500/15 text-orange-300",
  SECURITY_REVIEW: "border-teal-500/30 bg-teal-500/10 text-teal-300",
  CODE_REVIEW: "border-blue-500/30 bg-blue-500/10 text-blue-300",
  WAITING_FOR_APPROVAL: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  CREATING_BRANCH: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  COMMITTING: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  CREATING_PULL_REQUEST: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  COMPLETED: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  FAILED: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  BLOCKED: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  CANCELLED: "border-slate-600/40 bg-slate-800/70 text-slate-400",
};

const ACTIVE_PULSE = new Set([
  "QUEUED",
  "REPOSITORY_ANALYSIS",
  "PLANNING",
  "IMPLEMENTATION",
  "TESTING",
  "REPAIRING",
  "SECURITY_REVIEW",
  "CODE_REVIEW",
  "CREATING_BRANCH",
  "COMMITTING",
  "CREATING_PULL_REQUEST",
]);

export function StatusBadge({ status }: { status: string }) {
  const key = (status || "CREATED").toUpperCase();
  const cls = STATUS_STYLES[key] || STATUS_STYLES.CREATED;
  const isPulsing = ACTIVE_PULSE.has(key);

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-mono font-medium uppercase tracking-wide ${cls}`}
    >
      <span
        className={`h-1.5 w-1.5 rounded-full bg-current ${isPulsing ? "animate-pulse" : ""}`}
      />
      <span>{key.replace(/_/g, " ")}</span>
    </span>
  );
}

export default StatusBadge;
