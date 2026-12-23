"use client";

import React from "react";
import {
  CheckCircle2,
  Clock,
  Loader2,
  MinusCircle,
  PauseCircle,
  Terminal,
  XCircle,
} from "lucide-react";
import { AgentRunItem, TaskEventItem, TaskItem, ToolCallItem } from "@/lib/api";

interface PipelineStageView {
  key: string;
  stepNumber: number;
  role: string;
  title: string;
  subtitle: string;
  status: "completed" | "running" | "waiting_approval" | "skipped" | "failed" | "pending";
  durationSeconds?: number;
  tokens?: number;
  runtimeLabel?: string;
  summary?: string;
}

const ROLE_META: Record<string, { title: string; subtitle: string }> = {
  supervisor: { title: "Supervisor", subtitle: "Route & assess feasibility" },
  researcher: { title: "Researcher", subtitle: "Inspect repo & test setup" },
  planner: { title: "Planner", subtitle: "Design minimal edit plan" },
  security_pre: { title: "Security Pre-Check", subtitle: "Audit plan & risk boundaries" },
  coder: { title: "AI Coder", subtitle: "Implement edits in sandbox" },
  tester: { title: "Tester", subtitle: "Run real tests & linters" },
  repair: { title: "Repair", subtitle: "Fix test/lint failures" },
  security: { title: "Security Audit", subtitle: "Scan diff for secrets & risks" },
  reviewer: { title: "Reviewer", subtitle: "Evaluate diff & criteria" },
  github: { title: "GitHub PR", subtitle: "Branch, commit & open PR" },
};

function buildOrderedRoles(task: TaskItem, runs: AgentRunItem[]): string[] {
  if (task.task_type === "full_repository_health_audit" && task.audit_mode === "audit_only") {
    return ["supervisor", "researcher", "tester", "security", "planner", "reviewer", "github"];
  }
  const baseRoster =
    task.selected_agents && task.selected_agents.length > 0
      ? task.selected_agents
      : ["researcher", "planner", "coder", "tester", "security", "reviewer"];

  const roles: string[] = ["supervisor"];
  let seenCoder = false;
  for (const r of baseRoster) {
    if (r === "supervisor") {
      continue;
    }
    if (r === "repair") {
      if (!roles.includes("repair")) {
        roles.push("repair");
      }
      continue;
    }
    if (r === "coder") {
      seenCoder = true;
      roles.push("coder");
    } else if (r === "security" && !seenCoder) {
      roles.push("security_pre");
    } else if (r === "reviewer") {
      const hasPostSecurity =
        roles.includes("security") ||
        runs.some((run) => run.agent === "security") ||
        (task.task_classification && task.task_classification !== "docs_only");
      if (!roles.includes("security") && hasPostSecurity) {
        roles.push("security");
      }
      roles.push("reviewer");
    } else {
      roles.push(r);
      if (r === "tester" && (runs.some((run) => run.agent === "repair") || task.status === "REPAIRING" || task.retry_count > 0)) {
        roles.push("repair");
      }
    }
  }
  roles.push("github");
  return Array.from(new Set(roles));
}

export function TaskPipelineStepper({
  task,
  runs,
  tools,
  events,
}: {
  task: TaskItem;
  runs: AgentRunItem[];
  tools: ToolCallItem[];
  events: TaskEventItem[];
}) {
  const orderedRoles = buildOrderedRoles(task, runs);
  const githubActiveStates = new Set(["CREATING_BRANCH", "COMMITTING", "CREATING_PULL_REQUEST"]);
  const securityRuns = runs.filter((r) => r.agent === "security");
  const hasPreSecurity = orderedRoles.includes("security_pre");

  const stages: PipelineStageView[] = orderedRoles.map((roleKey, idx) => {
    const meta = ROLE_META[roleKey] || { title: roleKey, subtitle: "Agent stage" };
    const stepNumber = idx + 1;

    if (roleKey === "github") {
      let st: PipelineStageView["status"] = "pending";
      let sub = meta.subtitle;
      if (task.status === "COMPLETED" && task.pull_request_url) {
        st = "completed";
        sub = task.pull_request_number ? `PR #${task.pull_request_number} opened` : meta.subtitle;
      } else if (task.status === "COMPLETED" && !task.pull_request_url) {
        st = "skipped";
        sub = "No code changes — PR skipped";
      } else if (githubActiveStates.has(task.status)) {
        st = "running";
      } else if (task.status === "WAITING_FOR_APPROVAL") {
        st = "waiting_approval";
      } else if (
        (task.status === "FAILED" || task.status === "BLOCKED" || task.status === "CANCELLED") &&
        runs.some((r) => r.agent === "reviewer" && r.status === "completed")
      ) {
        st = "failed";
      }
      return {
        key: `${roleKey}-${stepNumber}`,
        stepNumber,
        role: "github",
        title: meta.title,
        subtitle: sub,
        status: st,
      };
    }

    let matchedRun: AgentRunItem | undefined;
    if (roleKey === "security_pre") {
      matchedRun = securityRuns[0];
    } else if (roleKey === "security") {
      matchedRun = hasPreSecurity ? securityRuns[1] : securityRuns[securityRuns.length - 1];
    } else {
      const roleRuns = runs.filter((r) => r.agent === roleKey);
      matchedRun = roleRuns[roleRuns.length - 1];
    }

    let st: PipelineStageView["status"] = "pending";
    if (matchedRun) {
      if (matchedRun.status === "running") st = "running";
      else if (matchedRun.status === "completed") st = "completed";
      else if (matchedRun.status === "skipped") st = "skipped";
      else if (matchedRun.status === "failed") st = "failed";
    } else if (roleKey === "planner" && task.status === "WAITING_FOR_PLAN_APPROVAL") {
      st = "waiting_approval";
    }

    // If planner paused for plan approval right after finishing, highlight coder/gate cleanly
    if (
      roleKey === "coder" &&
      !matchedRun &&
      task.status === "WAITING_FOR_PLAN_APPROVAL"
    ) {
      st = "waiting_approval";
    }

    const totalTok = matchedRun ? matchedRun.input_tokens + matchedRun.output_tokens : 0;
    return {
      key: `${roleKey}-${stepNumber}`,
      stepNumber,
      role: roleKey,
      title: meta.title,
      subtitle: meta.subtitle,
      status: st,
      durationSeconds: matchedRun?.duration_seconds,
      tokens: totalTok > 0 ? totalTok : undefined,
      runtimeLabel: matchedRun ? matchedRun.runtime || matchedRun.provider : undefined,
      summary: matchedRun?.summary || matchedRun?.error || undefined,
    };
  });

  const activeStage = stages.find((s) => s.status === "running" || s.status === "waiting_approval");
  const latestEvent = events[events.length - 1];
  const latestTool = tools[tools.length - 1];
  const resolvedCount = stages.filter((s) => s.status === "completed" || s.status === "skipped").length;

  return (
    <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-4 sm:p-5 space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <span className="text-xs font-mono uppercase tracking-wider text-cyan-400">
            Sequential Agent Pipeline ({resolvedCount}/{stages.length})
          </span>
          {activeStage?.status === "running" && (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-0.5 text-[11px] font-mono text-cyan-200">
              <span className="h-1.5 w-1.5 rounded-full bg-cyan-400 animate-pulse" />
              <span>
                Running Step {activeStage.stepNumber}: {activeStage.title}
              </span>
            </span>
          )}
          {task.status === "QUEUED" && !activeStage && (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-0.5 text-[11px] font-mono text-amber-200">
              <Loader2 className="h-3 w-3 animate-spin" />
              <span>Queued for DurableWorker claim...</span>
            </span>
          )}
        </div>
        <div className="text-[11px] font-mono text-slate-400">
          {task.task_type === "full_repository_health_audit"
            ? task.audit_mode === "audit_only"
              ? "Audit-Only Mode (read-only · PR skipped)"
              : "Audit & Fix Mode (PR only when verified fixes exist)"
            : "Step-by-step: 1 → 2 → 3 → … (PR only when code changes)"}
        </div>
      </div>

      {/* Numbered sequential grid */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
        {stages.map((st) => {
          const borderCls =
            st.status === "completed"
              ? "border-emerald-500/40 bg-emerald-500/5"
              : st.status === "running"
              ? "border-cyan-400/70 bg-cyan-500/10 shadow-[0_0_20px_rgba(34,211,238,0.12)]"
              : st.status === "waiting_approval"
              ? "border-amber-500/50 bg-amber-500/10"
              : st.status === "skipped"
              ? "border-slate-600/50 bg-slate-900/50"
              : st.status === "failed"
              ? "border-rose-500/50 bg-rose-500/10"
              : "border-[#1e2d45] bg-[#080b11]/70 opacity-80";

          const badgeCls =
            st.status === "completed"
              ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
              : st.status === "running"
              ? "bg-cyan-500/25 text-cyan-200 border-cyan-400/60"
              : st.status === "waiting_approval"
              ? "bg-amber-500/20 text-amber-300 border-amber-500/40"
              : st.status === "skipped"
              ? "bg-slate-800 text-slate-300 border-slate-600"
              : st.status === "failed"
              ? "bg-rose-500/20 text-rose-300 border-rose-500/40"
              : "bg-[#0d1321] text-slate-400 border-[#1e2d45]";

          return (
            <div
              key={st.key}
              className={`rounded-lg border p-3 transition-all ${borderCls}`}
            >
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <span
                    className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-[11px] font-mono font-bold ${badgeCls}`}
                  >
                    {st.stepNumber}
                  </span>
                  <div className="min-w-0">
                    <div className="text-xs font-semibold text-slate-100 truncate">
                      {st.title}
                    </div>
                    <div className="text-[11px] text-slate-400 truncate">{st.subtitle}</div>
                  </div>
                </div>

                <div className="shrink-0 pt-0.5">
                  {st.status === "completed" && (
                    <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                  )}
                  {st.status === "running" && (
                    <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
                  )}
                  {st.status === "waiting_approval" && (
                    <PauseCircle className="h-4 w-4 text-amber-400" />
                  )}
                  {st.status === "skipped" && (
                    <MinusCircle className="h-4 w-4 text-slate-400" />
                  )}
                  {st.status === "failed" && (
                    <XCircle className="h-4 w-4 text-rose-400" />
                  )}
                  {st.status === "pending" && (
                    <Clock className="h-3.5 w-3.5 text-slate-600" />
                  )}
                </div>
              </div>

              <div className="mt-2 pt-2 border-t border-[#1e2d45]/70 flex items-center justify-between gap-2 text-[10px] font-mono">
                <span
                  className={
                    st.status === "completed"
                      ? "text-emerald-300"
                      : st.status === "running"
                      ? "text-cyan-300"
                      : st.status === "waiting_approval"
                      ? "text-amber-300"
                      : st.status === "skipped"
                      ? "text-slate-300"
                      : st.status === "failed"
                      ? "text-rose-300"
                      : "text-slate-500"
                  }
                >
                  {st.status === "completed"
                    ? `Done${st.durationSeconds !== undefined ? ` · ${st.durationSeconds}s` : ""}`
                    : st.status === "running"
                    ? "Running now..."
                    : st.status === "waiting_approval"
                    ? "Approval gate"
                    : st.status === "skipped"
                    ? "Skipped (no edits)"
                    : st.status === "failed"
                    ? "Failed"
                    : "Waiting"}
                </span>
                {st.tokens !== undefined ? (
                  <span className="text-slate-400">{st.tokens.toLocaleString()} tok</span>
                ) : st.runtimeLabel ? (
                  <span className="text-slate-500 truncate max-w-[110px]">{st.runtimeLabel}</span>
                ) : null}
              </div>
            </div>
          );
        })}
      </div>

      {/* Live Execution Feed Bar when actively running */}
      {(activeStage?.status === "running" || task.status === "QUEUED") && (
        <div className="rounded-lg border border-cyan-500/30 bg-[#080b11] px-3.5 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
          <div className="flex items-center gap-2 min-w-0">
            <Terminal className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
            <span className="text-slate-200 truncate">
              {latestEvent
                ? String(latestEvent.metadata?.message || latestEvent.metadata?.reason || latestEvent.type)
                : "Preparing isolated sandbox workspace..."}
            </span>
          </div>
          {latestTool && (
            <span className="font-mono text-[11px] text-cyan-300 shrink-0 truncate max-w-xs">
              Tool: {latestTool.tool_name} ({latestTool.duration_seconds}s)
            </span>
          )}
        </div>
      )}
    </div>
  );
}
