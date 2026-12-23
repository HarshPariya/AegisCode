"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  Activity,
  AlertCircle,
  ArrowLeft,
  Ban,
  Bot,
  CheckCircle2,
  ExternalLink,
  FileCode2,
  FileDiff,
  FlaskConical,
  GitBranch,
  GitCommit,
  GitPullRequest,
  ListChecks,
  Loader2,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Wrench,
  XCircle,
} from "lucide-react";
import {
  AgentRunItem,
  api,
  ApprovalItem,
  AuditDetailResponse,
  TaskEventItem,
  TaskItem,
  TaskStepItem,
  ToolCallItem,
} from "@/lib/api";
import AuditDashboard from "@/components/AuditDashboard";
import StatusBadge from "@/components/StatusBadge";
import { TaskPipelineStepper } from "@/components/TaskPipelineStepper";

type TabKey = "audit" | "timeline" | "plan" | "diff" | "tests" | "security" | "telemetry";

const TERMINAL_STATES = new Set(["COMPLETED", "FAILED", "CANCELLED", "BLOCKED"]);

export default function TaskDetailPage() {
  const params = useParams<{ id: string }>();
  const taskId = params?.id || "";

  const [task, setTask] = useState<TaskItem | null>(null);
  const [auditDetail, setAuditDetail] = useState<AuditDetailResponse | null>(null);
  const [events, setEvents] = useState<TaskEventItem[]>([]);
  const [runs, setRuns] = useState<AgentRunItem[]>([]);
  const [tools, setTools] = useState<ToolCallItem[]>([]);
  const [steps, setSteps] = useState<TaskStepItem[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<ApprovalItem[]>([]);

  const [activeTab, setActiveTab] = useState<TabKey>("timeline");
  const [approvalNote, setApprovalNote] = useState("");
  const [acting, setActing] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const initialTabSelectedRef = useRef(false);

  const loadAll = useCallback(async () => {
    if (!taskId) return;
    try {
      const [t, ev, r, tc, st, apps] = await Promise.all([
        api.tasks.get(taskId),
        api.tasks.events(taskId),
        api.tasks.runs(taskId),
        api.tasks.tools(taskId),
        api.tasks.steps(taskId),
        api.approvals.list("pending"),
      ]);
      setTask(t);
      setEvents(ev);
      setRuns(r);
      setTools(tc);
      setSteps(st);
      setPendingApprovals(apps.filter((a) => a.task_id === taskId));
      if (t.task_type === "full_repository_health_audit" || t.audit_id) {
        const ad = await api.audits.get(t.audit_id || t.id).catch(() => null);
        setAuditDetail(ad);
        if (!initialTabSelectedRef.current) {
          initialTabSelectedRef.current = true;
          setActiveTab("audit");
        }
      }
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load task details.");
    } finally {
      setLoading(false);
    }
  }, [taskId]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const activeTaskId = task?.id;
  const activeTaskStatus = task?.status;
  const isStreaming = Boolean(
    activeTaskId &&
      activeTaskStatus &&
      !TERMINAL_STATES.has(activeTaskStatus) &&
      activeTaskStatus !== "WAITING_FOR_PLAN_APPROVAL" &&
      activeTaskStatus !== "WAITING_FOR_APPROVAL"
  );

  useEffect(() => {
    if (!activeTaskId || !isStreaming) return;

    let closed = false;
    const es = new EventSource(api.tasks.streamUrl(activeTaskId));
    es.onmessage = () => {
      if (!closed) {
        loadAll();
      }
    };
    es.onerror = () => {
      es.close();
    };
    const interval = setInterval(() => {
      if (!closed) loadAll();
    }, 1800);

    return () => {
      closed = true;
      es.close();
      clearInterval(interval);
    };
  }, [activeTaskId, isStreaming, loadAll]);

  const handleRetry = async () => {
    if (!task) return;
    setActing(true);
    setError(null);
    try {
      await api.tasks.retry(task.id);
      setNotice("Task re-queued for execution by the DurableWorker.");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Retry failed.");
    } finally {
      setActing(false);
    }
  };

  const handleCancel = async () => {
    if (!task) return;
    setActing(true);
    setError(null);
    try {
      await api.tasks.cancel(task.id);
      setNotice("Task cancelled.");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Cancellation failed.");
    } finally {
      setActing(false);
    }
  };

  const handleApproval = async (approvalId: string, decision: "approve" | "reject") => {
    setActing(true);
    setError(null);
    try {
      if (decision === "approve") {
        const res = await api.approvals.approve(approvalId, approvalNote.trim() || undefined);
        setNotice(`Approved gate. Workflow resumed at state ${res.task_status}.`);
      } else {
        await api.approvals.reject(approvalId, approvalNote.trim() || undefined);
        setNotice("Approval rejected. Task cancelled.");
      }
      setApprovalNote("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Approval action failed.");
    } finally {
      setActing(false);
    }
  };

  if (loading && !task) {
    return (
      <div className="mx-auto max-w-7xl px-4 py-16 flex items-center justify-center gap-2 text-sm text-slate-400">
        <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
        <span>Loading task execution workspace...</span>
      </div>
    );
  }

  if (!task) {
    return (
      <div className="mx-auto max-w-4xl px-4 py-12 space-y-4">
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-6 text-sm text-rose-300">
          {error || "Task not found or access denied."}
        </div>
        <Link href="/tasks" className="inline-flex items-center gap-1.5 text-xs text-cyan-400 hover:underline">
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>Back to Tasks</span>
        </Link>
      </div>
    );
  }

  const canRetry = ["FAILED", "BLOCKED", "CANCELLED"].includes(task.status);
  const canCancel = !["COMPLETED", "CANCELLED"].includes(task.status);

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 space-y-6">
      {/* Header */}
      <div className="space-y-3">
        <Link href="/tasks" className="inline-flex items-center gap-1.5 text-xs text-slate-400 hover:text-cyan-400">
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>Back to Engineering Tasks</span>
        </Link>

        <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-4 rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 sm:p-6">
          <div className="space-y-2.5 min-w-0">
            <div className="flex flex-wrap items-center gap-2.5">
              <StatusBadge status={task.status} />
              {task.task_type === "full_repository_health_audit" && (
                <span
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-mono uppercase ${
                    task.audit_mode === "audit_only"
                      ? "border-cyan-400/50 bg-cyan-500/15 text-cyan-200"
                      : "border-emerald-400/50 bg-emerald-500/15 text-emerald-200"
                  }`}
                >
                  {task.audit_mode === "audit_only" ? "AUDIT ONLY" : "AUDIT & FIX"}
                </span>
              )}
              {task.task_classification && (
                <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-[11px] font-mono text-slate-300">
                  {task.task_classification}
                </span>
              )}
              <span className="text-[11px] font-mono text-slate-500">ID: {task.id.slice(0, 8)}</span>
            </div>

            <h1 className="text-xl sm:text-2xl font-bold text-slate-100 break-words">
              {task.title}
            </h1>

            <div className="flex flex-wrap items-center gap-4 text-xs font-mono text-slate-400">
              <span>{task.repository_full_name || task.repository_id}</span>
              <span className="inline-flex items-center gap-1">
                <GitBranch className="h-3.5 w-3.5 text-cyan-400" />
                <span>
                  {task.target_branch}
                  {task.working_branch ? ` <- ${task.working_branch}` : ""}
                </span>
              </span>
              {task.commit_sha && (
                <span className="inline-flex items-center gap-1 text-emerald-300">
                  <GitCommit className="h-3.5 w-3.5" />
                  <span>{task.commit_sha.slice(0, 7)}</span>
                </span>
              )}
              <span>{task.tokens_consumed.toLocaleString()} tok</span>
              <span>${task.estimated_cost_usd.toFixed(4)} USD</span>
              <span>Repairs: {task.retry_count} · Recoveries: {task.recovery_count ?? 0}</span>
            </div>

            {task.selected_agents.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 pt-1">
                <span className="text-[11px] text-slate-500 mr-1">Roster:</span>
                {task.selected_agents.map((a) => (
                  <span
                    key={a}
                    className="rounded bg-cyan-500/10 border border-cyan-500/20 px-2 py-0.5 text-[10px] font-mono uppercase text-cyan-300"
                  >
                    {a}
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={loadAll}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-300 hover:border-cyan-500/40"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              <span>Refresh</span>
            </button>
            {canRetry && (
              <button
                type="button"
                disabled={acting}
                onClick={handleRetry}
                className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-2 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-50"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Retry Task</span>
              </button>
            )}
            {canCancel && (
              <button
                type="button"
                disabled={acting}
                onClick={handleCancel}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs font-semibold text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
              >
                <Ban className="h-3.5 w-3.5" />
                <span>Cancel</span>
              </button>
            )}
          </div>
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

      {task.error_message && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 space-y-1">
          <div className="flex items-center gap-2 text-xs font-semibold text-rose-300">
            <XCircle className="h-4 w-4" />
            <span>Execution Diagnostic</span>
          </div>
          <p className="text-xs text-rose-200 whitespace-pre-wrap">{task.error_message}</p>
        </div>
      )}

      {/* Pending Human Approval Gate Banner */}
      {pendingApprovals.map((app) => (
        <div
          key={app.id}
          className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-5 space-y-3"
        >
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-amber-200 font-semibold text-sm">
              <ShieldAlert className="h-5 w-5 text-amber-400" />
              <span>Human Approval Required: {app.action}</span>
            </div>
            <span className="text-[11px] font-mono uppercase text-amber-300">
              {app.approval_type} · Risk {app.risk_level}
            </span>
          </div>
          <p className="text-xs text-amber-100/90">{app.reason}</p>
          <div className="flex flex-col sm:flex-row gap-2">
            <input
              type="text"
              value={approvalNote}
              onChange={(e) => setApprovalNote(e.target.value)}
              placeholder="Reviewer decision note (optional)..."
              className="flex-1 rounded-lg border border-amber-500/30 bg-[#080b11] px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:outline-none"
            />
            <button
              type="button"
              disabled={acting}
              onClick={() => handleApproval(app.id, "reject")}
              className="rounded-lg border border-rose-500/40 bg-rose-500/15 px-3.5 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-500/25 disabled:opacity-50"
            >
              Reject & Cancel
            </button>
            <button
              type="button"
              disabled={acting}
              onClick={() => handleApproval(app.id, "approve")}
              className="rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
            >
              Approve & Continue
            </button>
          </div>
        </div>
      ))}

      {/* Real Pull Request Link or Clean No-Change Verification Banner */}
      {task.pull_request_url && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <GitPullRequest className="h-5 w-5 text-emerald-400 shrink-0" />
            <div>
              <div className="text-sm font-semibold text-emerald-200">
                GitHub Pull Request #{task.pull_request_number} Created ({task.pr_status || "open"})
              </div>
              <div className="text-xs font-mono text-emerald-300/80 break-all">
                {task.pull_request_url}
              </div>
            </div>
          </div>
          <a
            href={task.pull_request_url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-emerald-400 shrink-0"
          >
            <span>Open Pull Request on GitHub</span>
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        </div>
      )}

      {task.status === "COMPLETED" && !task.pull_request_url && (
        <div className="rounded-xl border border-emerald-500/35 bg-emerald-500/10 p-4 flex items-start gap-3">
          <CheckCircle2 className="h-5 w-5 text-emerald-400 shrink-0 mt-0.5" />
          <div className="space-y-1">
            <div className="text-sm font-semibold text-emerald-200">
              Verified Complete — No Code Changes or Pull Request Needed
            </div>
            <p className="text-xs text-emerald-100/85 whitespace-pre-wrap">
              {task.review_results?.summary ||
                task.plan?.no_change_reason ||
                "Automated checks completed cleanly with zero repository changes required, so no branch or Pull Request was created."}
            </p>
          </div>
        </div>
      )}

      {/* Sequential 1 -> 2 -> 3 -> ... Live Agent Execution Pipeline */}
      <TaskPipelineStepper task={task} runs={runs} tools={tools} events={events} />

      {/* Navigation Tabs */}
      <div className="flex flex-wrap gap-1.5 border-b border-[#1e2d45] pb-2">
        {(
          [
            ...(task.task_type === "full_repository_health_audit"
              ? [{ id: "audit" as const, label: "Audit Dashboard", icon: ShieldCheck }]
              : []),
            { id: "timeline" as const, label: "Overview & Timeline", icon: Activity },
            { id: "plan" as const, label: "Implementation Plan", icon: ListChecks },
            {
              id: "diff" as const,
              label: `Diff (${task.diff?.files_changed ?? 0})`,
              icon: FileDiff,
            },
            { id: "tests" as const, label: "Test Results", icon: FlaskConical },
            { id: "security" as const, label: "Security & Review", icon: ShieldCheck },
            { id: "telemetry" as const, label: `Runs (${runs.length}) & Tools (${tools.length})`, icon: Bot },
          ]
        ).map((tab) => {
          const Icon = tab.icon;
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setActiveTab(tab.id)}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-xs font-medium transition-colors ${
                active
                  ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/40"
                  : "text-slate-400 hover:bg-[#0d1321] hover:text-slate-100 border border-transparent"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {/* Tab Content */}
      {activeTab === "audit" && task.task_type === "full_repository_health_audit" && (
        auditDetail ? (
          <AuditDashboard auditDetail={auditDetail} />
        ) : (
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-8 flex items-center gap-2 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
            <span>Initializing Full Repository Health Audit telemetry...</span>
          </div>
        )
      )}

      {activeTab === "timeline" && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="lg:col-span-2 space-y-6">
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
              <h2 className="text-sm font-semibold text-slate-100">Task Specification</h2>
              <p className="text-xs sm:text-sm text-slate-300 whitespace-pre-wrap leading-relaxed">
                {task.description}
              </p>
              {task.acceptance_criteria.length > 0 && (
                <div className="pt-2 space-y-1.5">
                  <div className="text-xs font-mono uppercase text-slate-400">Acceptance Criteria</div>
                  <ul className="list-disc pl-5 text-xs text-slate-300 space-y-1">
                    {task.acceptance_criteria.map((c, idx) => (
                      <li key={idx}>{c}</li>
                    ))}
                  </ul>
                </div>
              )}
              {task.constraints.length > 0 && (
                <div className="pt-2 space-y-1.5">
                  <div className="text-xs font-mono uppercase text-slate-400">Constraints</div>
                  <ul className="list-disc pl-5 text-xs text-slate-400 space-y-1">
                    {task.constraints.map((c, idx) => (
                      <li key={idx}>{c}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>

            {task.research && (
              <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
                <div className="flex items-center justify-between">
                  <h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
                    <FileCode2 className="h-4 w-4 text-cyan-400" />
                    <span>Repository Research Findings</span>
                  </h2>
                  <span className="text-[11px] font-mono text-slate-400">
                    Confidence: {Math.round((task.research.confidence || 0) * 100)}%
                  </span>
                </div>
                <p className="text-xs text-slate-300 leading-relaxed">{task.research.summary}</p>
                {task.research.suspected_root_cause && (
                  <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 text-xs text-slate-300">
                    <span className="font-mono text-cyan-400">Root cause: </span>
                    {task.research.suspected_root_cause}
                  </div>
                )}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                  <div>
                    <div className="text-[11px] font-mono uppercase text-slate-400 mb-1">Languages & Frameworks</div>
                    <div className="flex flex-wrap gap-1.5">
                      {[...task.research.languages, ...task.research.frameworks].map((tag, i) => (
                        <span key={i} className="rounded bg-[#080b11] border border-[#1e2d45] px-2 py-0.5 font-mono text-[11px] text-slate-300">
                          {tag}
                        </span>
                      ))}
                    </div>
                  </div>
                  <div>
                    <div className="text-[11px] font-mono uppercase text-slate-400 mb-1">Discovered Test Commands</div>
                    <div className="flex flex-wrap gap-1.5">
                      {task.research.discovered_test_commands.map((cmd, i) => (
                        <code key={i} className="rounded bg-[#080b11] border border-[#1e2d45] px-2 py-0.5 text-[11px] text-cyan-300">
                          {cmd}
                        </code>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            )}
          </div>

          {/* Live Event Timeline */}
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
            <h2 className="text-sm font-semibold text-slate-100">Execution Event Timeline</h2>
            {events.length === 0 ? (
              <p className="text-xs text-slate-400">Waiting for DurableWorker execution events...</p>
            ) : (
              <div className="space-y-3 max-h-[540px] overflow-y-auto pr-1">
                {events.map((ev) => (
                  <div
                    key={ev.id}
                    className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 space-y-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-mono uppercase text-cyan-400">
                        {ev.actor} · {ev.status}
                      </span>
                      <span className="text-[10px] font-mono text-slate-500">
                        {ev.timestamp ? new Date(ev.timestamp).toLocaleTimeString() : ""}
                      </span>
                    </div>
                    <div className="text-xs text-slate-300 break-words">
                      {String(ev.metadata?.message || ev.metadata?.reason || ev.type)}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {activeTab === "plan" && (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 space-y-5">
          {!task.plan ? (
            <p className="text-xs text-slate-400">
              No implementation plan has been generated yet (or the task is still in repository analysis).
            </p>
          ) : (
            <>
              <div className="space-y-1">
                <div className="text-xs font-mono uppercase text-cyan-400">
                  {task.plan.task_classification} · Complexity: {task.plan.estimated_complexity}
                </div>
                <h2 className="text-lg font-semibold text-slate-100">{task.plan.goal}</h2>
                <p className="text-xs sm:text-sm text-slate-300">{task.plan.summary}</p>
              </div>

              <div className="space-y-2.5">
                <h3 className="text-xs font-mono uppercase text-slate-400">Planned Steps</h3>
                {task.plan.steps.map((step) => (
                  <div
                    key={step.step_number}
                    className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-4 space-y-1.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="text-sm font-semibold text-slate-100">
                        {step.step_number}. {step.title}
                      </div>
                      <span className="rounded bg-cyan-500/10 px-2 py-0.5 text-[10px] font-mono uppercase text-cyan-300">
                        {step.assigned_agent} · {step.status}
                      </span>
                    </div>
                    <p className="text-xs text-slate-400">{step.description}</p>
                    {step.target_files.length > 0 && (
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {step.target_files.map((fp) => (
                          <code key={fp} className="rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-0.5 text-[11px] text-slate-300">
                            {fp}
                          </code>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>

              {task.plan.compatibility_risks.length > 0 && (
                <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-4 space-y-1">
                  <div className="text-xs font-mono uppercase text-amber-300">Compatibility Risks</div>
                  <ul className="list-disc pl-5 text-xs text-amber-100 space-y-0.5">
                    {task.plan.compatibility_risks.map((r, i) => (
                      <li key={i}>{r}</li>
                    ))}
                  </ul>
                </div>
              )}

              {steps.length > 0 && (
                <div className="pt-2 border-t border-[#1e2d45] space-y-2">
                  <div className="text-xs font-mono uppercase text-slate-400">Persisted Step Checkpoints</div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2">
                    {steps.map((s) => (
                      <div key={s.id} className="rounded border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs">
                        <div className="font-semibold text-slate-200">{s.name}</div>
                        <div className="text-[11px] font-mono text-slate-400">{s.agent} · {s.status}</div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {activeTab === "diff" && (
        <div className="space-y-4">
          {!task.diff || task.diff.files.length === 0 ? (
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-8 text-xs text-slate-400">
              No file diffs have been produced in the sandbox yet.
            </div>
          ) : (
            <>
              <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] px-5 py-3 flex flex-wrap items-center gap-4 text-xs font-mono">
                <span className="text-slate-200">{task.diff.files_changed} file(s) changed</span>
                <span className="text-emerald-400">+{task.diff.total_additions} additions</span>
                <span className="text-rose-400">-{task.diff.total_deletions} deletions</span>
              </div>

              {task.diff.files.map((file) => (
                <div key={file.file_path} className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
                  <div className="flex items-center justify-between border-b border-[#1e2d45] px-4 py-2.5 text-xs font-mono">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="uppercase text-cyan-400">{file.status}</span>
                      <span className="text-slate-100 truncate">{file.file_path}</span>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <span className="text-emerald-400">+{file.additions}</span>
                      <span className="text-rose-400">-{file.deletions}</span>
                    </div>
                  </div>
                  <div className="bg-[#080b11] p-3 overflow-x-auto max-h-96">
                    <pre className="text-[11px] font-mono leading-5">
                      {(file.patch || "(no textual diff available)").split("\n").map((line, i) => {
                        let cls = "text-slate-300";
                        if (line.startsWith("+") && !line.startsWith("+++")) cls = "text-emerald-300 bg-emerald-500/10";
                        else if (line.startsWith("-") && !line.startsWith("---")) cls = "text-rose-300 bg-rose-500/10";
                        else if (line.startsWith("@@")) cls = "text-cyan-400";
                        return (
                          <div key={i} className={`px-1 ${cls}`}>
                            {line}
                          </div>
                        );
                      })}
                    </pre>
                  </div>
                </div>
              ))}
            </>
          )}
        </div>
      )}

      {activeTab === "tests" && (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 space-y-5">
          {!task.test_results ? (
            <p className="text-xs text-slate-400">Sandbox tests have not executed yet.</p>
          ) : (
            <>
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Verdict</div>
                  <div className={`mt-1 font-mono font-semibold ${task.test_results.passed ? "text-emerald-400" : "text-rose-400"}`}>
                    {task.test_results.passed ? "PASSED" : "FAILED"}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Passed</div>
                  <div className="mt-1 font-mono font-semibold text-emerald-300">
                    {task.test_results.passed_tests}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Failed</div>
                  <div className="mt-1 font-mono font-semibold text-rose-300">
                    {task.test_results.failed_tests}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Skipped</div>
                  <div className="mt-1 font-mono font-semibold text-amber-300">
                    {task.test_results.skipped_tests}
                  </div>
                </div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Repair Attempts</div>
                  <div className="mt-1 font-mono font-semibold text-slate-200">{task.retry_count}</div>
                </div>
              </div>

              {task.test_results.commands_run.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-xs font-mono uppercase text-slate-400">Commands Executed in Sandbox</div>
                  <div className="flex flex-wrap gap-2">
                    {task.test_results.commands_run.map((cmd, i) => (
                      <code key={i} className="rounded border border-[#1e2d45] bg-[#080b11] px-2.5 py-1 text-xs text-cyan-300">
                        $ {cmd}
                      </code>
                    ))}
                  </div>
                </div>
              )}

              {task.test_results.test_cases.length > 0 && (
                <div className="space-y-2">
                  <div className="text-xs font-mono uppercase text-slate-400">Captured Test Cases</div>
                  <div className="divide-y divide-[#1e2d45] rounded-lg border border-[#1e2d45] bg-[#080b11]">
                    {task.test_results.test_cases.map((tc, i) => (
                      <div key={i} className="flex items-center justify-between px-3 py-2 text-xs">
                        <span className="font-mono text-slate-200 truncate">{tc.name}</span>
                        <span
                          className={`font-mono uppercase ${
                            tc.status === "passed"
                              ? "text-emerald-400"
                              : tc.status === "skipped"
                              ? "text-amber-300"
                              : "text-rose-400"
                          }`}
                        >
                          {tc.status}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="space-y-1.5">
                <div className="text-xs font-mono uppercase text-slate-400">Captured Sandbox Output</div>
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 overflow-x-auto max-h-80">
                  <pre className="text-[11px] font-mono text-slate-300 whitespace-pre-wrap">
                    {task.test_results.raw_output || "(empty output)"}
                  </pre>
                </div>
              </div>
            </>
          )}
        </div>
      )}

      {activeTab === "security" && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
                <ShieldCheck className="h-4 w-4 text-cyan-400" />
                <span>Security Audit Results</span>
              </h2>
              {task.security_results && (
                <span
                  className={`text-xs font-mono uppercase ${
                    task.security_results.passed ? "text-emerald-400" : "text-rose-400"
                  }`}
                >
                  {task.security_results.blocked ? "BLOCKED" : task.security_results.passed ? "PASSED" : "FLAGGED"}
                </span>
              )}
            </div>
            {!task.security_results ? (
              <p className="text-xs text-slate-400">Security review has not completed yet.</p>
            ) : (
              <div className="space-y-3">
                <p className="text-xs text-slate-300">{task.security_results.summary}</p>
                <div className="flex flex-wrap gap-2 text-[11px] font-mono">
                  <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-slate-300">
                    Risk: {task.security_results.risk_level}
                  </span>
                  <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-slate-300">
                    Secrets detected: {task.security_results.secrets_detected ? "YES" : "No"}
                  </span>
                  <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-slate-300">
                    Injection detected: {task.security_results.prompt_injection_detected ? "YES" : "No"}
                  </span>
                </div>
                {task.security_results.findings.map((f, i) => (
                  <div key={i} className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 space-y-1 text-xs">
                    <div className="font-mono text-amber-300 uppercase">
                      {f.severity} · {f.category}
                    </div>
                    <div className="text-slate-200">{f.description}</div>
                    {f.location && <div className="font-mono text-[11px] text-slate-400">Location: {f.location}</div>}
                    {f.remediation && <div className="text-cyan-300/90">Fix: {f.remediation}</div>}
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
                <Wrench className="h-4 w-4 text-cyan-400" />
                <span>Independent Code Review</span>
              </h2>
              {task.review_results && (
                <span
                  className={`text-xs font-mono uppercase ${
                    task.review_results.status === "approved" ? "text-emerald-400" : "text-amber-300"
                  }`}
                >
                  {task.review_results.status}
                </span>
              )}
            </div>
            {!task.review_results ? (
              <p className="text-xs text-slate-400">Code review has not completed yet.</p>
            ) : (
              <div className="space-y-3">
                <p className="text-xs text-slate-300">{task.review_results.summary}</p>
                <div className="flex flex-wrap gap-2 text-[11px] font-mono">
                  <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-slate-300">
                    Acceptance criteria met: {task.review_results.acceptance_criteria_met ? "Yes" : "No"}
                  </span>
                  <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-slate-300">
                    Unrelated changes: {task.review_results.unrelated_changes_detected ? "Detected" : "None"}
                  </span>
                </div>
                {task.review_results.findings.map((f, i) => (
                  <div key={i} className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 space-y-1 text-xs">
                    <div className="font-mono text-cyan-300 uppercase">
                      {f.severity} · {f.category}
                    </div>
                    <div className="text-slate-200">{f.comment}</div>
                    {f.file_path && <div className="font-mono text-[11px] text-slate-400">{f.file_path}</div>}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {activeTab === "telemetry" && (
        <div className="space-y-6">
          {task.effective_agent_configs && Object.keys(task.effective_agent_configs).length > 0 && (
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-sm font-semibold text-slate-100">
                <span>Effective Agent Configuration Snapshot</span>
                <span className="text-[11px] font-mono text-slate-400">
                  Policy: {task.execution_policy} · Crash Recoveries: {task.recovery_count ?? 0}
                  {task.failure_reason ? ` · Reason: ${task.failure_reason}` : ""}
                </span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5 text-xs">
                {Object.entries(task.effective_agent_configs).map(([role, cfg]) => (
                  <div key={role} className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 space-y-1 font-mono">
                    <div className="flex items-center justify-between">
                      <span className="uppercase text-cyan-300 font-semibold">{role}</span>
                      <span className={cfg.enabled ? "text-emerald-400 text-[10px]" : "text-slate-500 text-[10px]"}>
                        {cfg.enabled ? (cfg.mandatory ? "MANDATORY" : "ENABLED") : "SKIPPED"}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-300 truncate">
                      {String(cfg.model_provider || "default")}/{String(cfg.model_name || "default")}
                    </div>
                    <div className="text-[10px] text-slate-500">
                      T={String(cfg.temperature ?? 0)} · {String(cfg.max_tokens ?? "")} tok · {String(cfg.timeout_seconds ?? "")}s
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
            <div className="border-b border-[#1e2d45] px-5 py-3 text-sm font-semibold text-slate-100 flex items-center gap-2">
              <Bot className="h-4 w-4 text-cyan-400" />
              <span>Agent Execution Runs ({runs.length})</span>
            </div>
            {runs.length === 0 ? (
              <div className="p-6 text-xs text-slate-400">No agent runs logged yet.</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[#1e2d45] bg-[#080b11] font-mono text-[11px] uppercase text-slate-400">
                    <tr>
                      <th className="px-4 py-2.5">Agent</th>
                      <th className="px-4 py-2.5">Status</th>
                      <th className="px-4 py-2.5">Runtime / Model</th>
                      <th className="px-4 py-2.5">Tokens (In/Out)</th>
                      <th className="px-4 py-2.5">Cost</th>
                      <th className="px-4 py-2.5">Duration</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1e2d45]">
                    {runs.map((r, idx) => (
                      <tr key={r.id} className="align-top">
                        <td className="px-4 py-3 font-mono uppercase text-cyan-300 whitespace-nowrap">
                          {idx + 1}. {r.agent}
                        </td>
                        <td className="px-4 py-3 font-mono whitespace-nowrap">
                          <span
                            className={`inline-flex items-center gap-1.5 rounded px-2 py-0.5 text-[11px] ${
                              r.status === "completed"
                                ? "bg-emerald-500/15 text-emerald-300"
                                : r.status === "running"
                                ? "bg-cyan-500/20 text-cyan-200"
                                : r.status === "skipped"
                                ? "bg-slate-700/40 text-slate-300"
                                : "bg-rose-500/15 text-rose-300"
                            }`}
                          >
                            {r.status === "running" && <Loader2 className="h-3 w-3 animate-spin" />}
                            <span>{r.status}</span>
                          </span>
                        </td>
                        <td className="px-4 py-3 font-mono text-slate-400 max-w-xs">
                          <div className="truncate">
                            {r.runtime || r.provider} · {r.model_name}
                          </div>
                          {(r.summary || r.error) && (
                            <div className="mt-1 font-sans text-[11px] text-slate-300 whitespace-normal">
                              {r.error || r.summary}
                            </div>
                          )}
                        </td>
                        <td className="px-4 py-3 font-mono text-slate-300 whitespace-nowrap">
                          {r.input_tokens.toLocaleString()} / {r.output_tokens.toLocaleString()}
                        </td>
                        <td className="px-4 py-3 font-mono text-slate-300 whitespace-nowrap">
                          ${r.cost_usd.toFixed(5)}
                        </td>
                        <td className="px-4 py-3 font-mono text-slate-400 whitespace-nowrap">
                          {r.duration_seconds}s
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
            <div className="border-b border-[#1e2d45] px-5 py-3 text-sm font-semibold text-slate-100 flex items-center gap-2">
              <Terminal className="h-4 w-4 text-cyan-400" />
              <span>Audited Sandbox Tool Calls ({tools.length})</span>
            </div>
            {tools.length === 0 ? (
              <div className="p-6 text-xs text-slate-400">No tool calls recorded yet.</div>
            ) : (
              <div className="divide-y divide-[#1e2d45] max-h-96 overflow-y-auto">
                {tools.map((tc) => (
                  <div key={tc.id} className="p-4 text-xs space-y-1.5">
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-cyan-300">
                        [{tc.agent}] {tc.tool_name}
                      </span>
                      <span className="font-mono text-slate-500">
                        {tc.duration_seconds}s · {tc.risk_level}
                      </span>
                    </div>
                    <pre className="rounded border border-[#1e2d45] bg-[#080b11] p-2 text-[11px] text-slate-300 overflow-x-auto">
                      args: {JSON.stringify(tc.arguments)}
                    </pre>
                    {(tc.result || tc.error) && (
                      <pre
                        className={`rounded border p-2 text-[11px] overflow-x-auto ${
                          tc.error
                            ? "border-rose-500/30 bg-rose-500/10 text-rose-200"
                            : "border-[#1e2d45] bg-[#080b11] text-slate-400"
                        }`}
                      >
                        {tc.error ? `error: ${tc.error}` : `result: ${JSON.stringify(tc.result)}`}
                      </pre>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
