"use client";

import React, { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  FolderGit2,
  GitBranch,
  Loader2,
  Plus,
  ShieldCheck,
  X,
} from "lucide-react";
import { api, BranchItem, RepositoryItem } from "@/lib/api";

function NewTaskForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const preselectedRepo = searchParams.get("repo") || "";
  const preselectedBranch = searchParams.get("branch") || "";
  const preselectedType =
    searchParams.get("type") === "full_repository_health_audit"
      ? "full_repository_health_audit"
      : "engineering_task";
  const preselectedMode =
    searchParams.get("mode") === "audit_and_fix" ? "audit_and_fix" : "audit_only";

  const [taskType, setTaskType] = useState<"engineering_task" | "full_repository_health_audit">(
    preselectedType
  );
  const [auditMode, setAuditMode] = useState<"audit_only" | "audit_and_fix">(preselectedMode);
  const [auditScope, setAuditScope] = useState("full_repository");

  const [repos, setRepos] = useState<RepositoryItem[]>([]);
  const [selectedRepoId, setSelectedRepoId] = useState(preselectedRepo);
  const [branches, setBranches] = useState<BranchItem[]>([]);
  const [selectedBranch, setSelectedBranch] = useState(preselectedBranch || "main");
  const [loadingBranches, setLoadingBranches] = useState(false);

  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [criteriaInput, setCriteriaInput] = useState("");
  const [acceptanceCriteria, setAcceptanceCriteria] = useState<string[]>([]);
  const [constraintInput, setConstraintInput] = useState("");
  const [constraints, setConstraints] = useState<string[]>([
    "Preserve existing public API behavior and unrelated tests.",
  ]);
  const [executionPolicy, setExecutionPolicy] = useState("standard");

  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.repositories
      .list()
      .then((list) => {
        setRepos(list);
        if (list.length === 0) return;
        const matched = preselectedRepo
          ? list.find((r) => r.id === preselectedRepo) || list[0]
          : list[0];
        setSelectedRepoId((current) => current || matched.id);
        if (!preselectedBranch) {
          setSelectedBranch(matched.default_branch || "main");
        }
      })
      .catch((err) => {
        setError(err instanceof Error ? err.message : "Failed to load repositories.");
      })
      .finally(() => setLoading(false));
  }, [preselectedRepo, preselectedBranch]);

  useEffect(() => {
    if (!selectedRepoId) return;
    setLoadingBranches(true);
    api.repositories
      .listBranches(selectedRepoId)
      .then((res) => {
        setBranches(res.branches);
        if (!preselectedBranch) {
          setSelectedBranch(res.default_branch || res.branches[0]?.name || "main");
        }
      })
      .catch(() => {
        setBranches([]);
      })
      .finally(() => setLoadingBranches(false));
  }, [selectedRepoId, preselectedBranch]);

  const addCriterion = () => {
    const val = criteriaInput.trim();
    if (!val) return;
    setAcceptanceCriteria((prev) => [...prev, val]);
    setCriteriaInput("");
  };

  const addConstraint = () => {
    const val = constraintInput.trim();
    if (!val) return;
    setConstraints((prev) => [...prev, val]);
    setConstraintInput("");
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedRepoId) {
      setError("Select a connected repository first.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const selectedRepoObj = repos.find((r) => r.id === selectedRepoId);
      const isAudit = taskType === "full_repository_health_audit";
      const finalTitle =
        title.trim() ||
        (isAudit
          ? `Full Repository Health Audit (${auditMode === "audit_only" ? "Audit Only" : "Audit & Fix"}): ${selectedRepoObj?.full_name || "Repository"}`
          : "");
      const finalDesc =
        description.trim() ||
        (isAudit
          ? `Perform a ${auditMode === "audit_only" ? "read-only AUDIT ONLY" : "AUTONOMOUS AUDIT AND FIX"} Full Repository Health Audit across ${selectedRepoObj?.full_name || "the repository"} on branch ${selectedBranch}.`
          : "");

      const task = await api.tasks.create({
        repository_id: selectedRepoId,
        title: finalTitle,
        description: finalDesc,
        branch: selectedBranch.trim() || undefined,
        acceptance_criteria: acceptanceCriteria,
        constraints,
        execution_policy: executionPolicy,
        task_type: taskType,
        audit_mode: isAudit ? auditMode : undefined,
        audit_scope: isAudit ? auditScope.trim() || "full_repository" : undefined,
      });
      router.push(`/tasks/${task.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create engineering task.");
      setSubmitting(false);
    }
  };

  return (
    <div className="mx-auto max-w-4xl px-4 py-8 sm:px-6 space-y-6">
      <div className="flex items-center justify-between gap-4">
        <div className="space-y-1">
          <Link
            href="/tasks"
            className="inline-flex items-center gap-1.5 text-xs text-slate-400 hover:text-cyan-400"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Back to Tasks</span>
          </Link>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">
            Create Engineering Task
          </h1>
          <p className="text-xs sm:text-sm text-slate-400">
            Assign an autonomous engineering goal. AegisCode analyzes the repo, plans, implements in a sandbox, tests, audits, and opens a PR.
          </p>
        </div>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {loading ? (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-10 flex items-center justify-center gap-2 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
          <span>Loading repositories...</span>
        </div>
      ) : repos.length === 0 ? (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-8 text-center space-y-3">
          <FolderGit2 className="h-8 w-8 text-cyan-400 mx-auto" />
          <h2 className="text-base font-semibold text-slate-100">No Repositories Connected</h2>
          <p className="text-xs text-slate-400 max-w-md mx-auto">
            Connect your GitHub App or Personal Access Token and sync at least one repository before launching a task.
          </p>
          <Link
            href="/repositories"
            className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            <span>Connect GitHub Repository</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      ) : (
        <form onSubmit={handleSubmit} className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 space-y-5">
          {/* Task Type Selector */}
          <div className="space-y-2">
            <label className="block text-xs font-medium text-slate-300">
              Task Type
            </label>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <button
                type="button"
                onClick={() => setTaskType("engineering_task")}
                className={`rounded-xl border p-3.5 text-left transition-colors ${
                  taskType === "engineering_task"
                    ? "border-cyan-400 bg-cyan-500/15"
                    : "border-[#1e2d45] bg-[#080b11] hover:border-cyan-500/40"
                }`}
              >
                <div className="text-xs font-semibold text-slate-100">Engineering Task</div>
                <div className="text-[11px] text-slate-400 mt-0.5">
                  Targeted bug fix, feature implementation, or documentation update.
                </div>
              </button>
              <button
                type="button"
                onClick={() => {
                  setTaskType("full_repository_health_audit");
                  if (!title.trim()) {
                    const r = repos.find((x) => x.id === selectedRepoId);
                    setTitle(`Full Repository Health Audit: ${r?.full_name || "Repository"}`);
                  }
                  if (!description.trim()) {
                    setDescription(
                      "Inventory all tracked files, run real static/lint/type/test/security checks, group findings by root cause, and produce a verified audit report."
                    );
                  }
                }}
                className={`rounded-xl border p-3.5 text-left transition-colors ${
                  taskType === "full_repository_health_audit"
                    ? "border-cyan-400 bg-cyan-500/15"
                    : "border-[#1e2d45] bg-[#080b11] hover:border-cyan-500/40"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-cyan-200">Full Repository Health Audit</span>
                  <span className="rounded bg-cyan-500/20 px-1.5 py-0.5 text-[10px] font-mono text-cyan-300">
                    AUDIT
                  </span>
                </div>
                <div className="text-[11px] text-slate-400 mt-0.5">
                  Complete codebase inventory, real verification checks, root-cause diagnosis & optional repair.
                </div>
              </button>
            </div>
          </div>

          {taskType === "full_repository_health_audit" && (
            <div className="rounded-xl border border-[#1e2d45] bg-[#080b11] p-4 space-y-3">
              <div className="text-xs font-medium text-slate-200">Audit Execution Mode</div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <button
                  type="button"
                  onClick={() => setAuditMode("audit_only")}
                  className={`rounded-lg border p-3 text-left transition-colors ${
                    auditMode === "audit_only"
                      ? "border-cyan-400 bg-cyan-500/15"
                      : "border-[#1e2d45] bg-[#0d1321] hover:border-cyan-500/40"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-cyan-200">A. AUDIT ONLY</span>
                    <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-mono text-cyan-300">
                      READ-ONLY
                    </span>
                  </div>
                  <p className="text-[11px] text-slate-400 mt-1">
                    Inspect repo, run checks, and deliver findings + repair plan. Never edits files or creates a PR.
                  </p>
                </button>
                <button
                  type="button"
                  onClick={() => setAuditMode("audit_and_fix")}
                  className={`rounded-lg border p-3 text-left transition-colors ${
                    auditMode === "audit_and_fix"
                      ? "border-emerald-400 bg-emerald-500/15"
                      : "border-[#1e2d45] bg-[#0d1321] hover:border-emerald-500/40"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-emerald-200">B. AUDIT AND FIX</span>
                    <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-mono text-emerald-300">
                      REPAIR + PR
                    </span>
                  </div>
                  <p className="text-[11px] text-slate-400 mt-1">
                    Diagnose root causes, request policy approval, implement fixes in E2B, re-test, and open a PR if justified.
                  </p>
                </button>
              </div>
              <div className="space-y-1">
                <label htmlFor="audit-scope" className="block text-[11px] font-mono uppercase text-slate-400">
                  Audit Scope
                </label>
                <input
                  id="audit-scope"
                  type="text"
                  value={auditScope}
                  onChange={(e) => setAuditScope(e.target.value)}
                  placeholder="full_repository"
                  className="w-full rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-1.5 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
                />
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div className="space-y-1.5">
              <label htmlFor="repo" className="block text-xs font-medium text-slate-300">
                Target Repository
              </label>
              <select
                id="repo"
                value={selectedRepoId}
                onChange={(e) => {
                  const nextId = e.target.value;
                  setSelectedRepoId(nextId);
                  const nextRepo = repos.find((r) => r.id === nextId);
                  setSelectedBranch(nextRepo?.default_branch || "main");
                }}
                className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
              >
                {repos.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.full_name}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="branch" className="flex items-center justify-between text-xs font-medium text-slate-300">
                <span className="inline-flex items-center gap-1">
                  <GitBranch className="h-3.5 w-3.5 text-cyan-400" />
                  <span>Base Branch</span>
                </span>
                {loadingBranches && <Loader2 className="h-3 w-3 animate-spin text-cyan-400" />}
              </label>
              {branches.length > 0 ? (
                <select
                  id="branch"
                  value={selectedBranch}
                  onChange={(e) => setSelectedBranch(e.target.value)}
                  className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-100 font-mono focus:border-cyan-500 focus:outline-none"
                >
                  {branches.map((b) => (
                    <option key={b.name} value={b.name}>
                      {b.name} {b.protected ? "(protected)" : ""}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  id="branch"
                  type="text"
                  value={selectedBranch}
                  onChange={(e) => setSelectedBranch(e.target.value)}
                  placeholder="main"
                  className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-100 font-mono focus:border-cyan-500 focus:outline-none"
                />
              )}
            </div>
          </div>

          <div className="space-y-1.5">
            <label htmlFor="title" className="block text-xs font-medium text-slate-300">
              Task Title
            </label>
            <input
              id="title"
              type="text"
              required
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g., Fix pagination bug on /api/orders and add regression unit tests"
              className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-sm text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="description" className="block text-xs font-medium text-slate-300">
              Engineering Specification
            </label>
            <textarea
              id="description"
              required
              rows={5}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Describe the exact behavior change, affected components, edge cases, and expected outcomes..."
              className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2.5 text-sm text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
            />
          </div>

          {/* Acceptance Criteria */}
          <div className="space-y-2">
            <label className="block text-xs font-medium text-slate-300">
              Acceptance Criteria (optional)
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                value={criteriaInput}
                onChange={(e) => setCriteriaInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addCriterion();
                  }
                }}
                placeholder="Add verifiable acceptance criterion..."
                className="flex-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
              />
              <button
                type="button"
                onClick={addCriterion}
                className="inline-flex items-center gap-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs text-slate-200 hover:border-cyan-500/40"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>Add</span>
              </button>
            </div>
            {acceptanceCriteria.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {acceptanceCriteria.map((item, idx) => (
                  <span
                    key={idx}
                    className="inline-flex items-center gap-1.5 rounded-full border border-cyan-500/30 bg-cyan-500/10 px-3 py-1 text-xs text-cyan-200"
                  >
                    <span>{item}</span>
                    <button
                      type="button"
                      onClick={() => setAcceptanceCriteria((prev) => prev.filter((_, i) => i !== idx))}
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* Constraints */}
          <div className="space-y-2">
            <label className="block text-xs font-medium text-slate-300">
              Guardrail Constraints (optional)
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                value={constraintInput}
                onChange={(e) => setConstraintInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addConstraint();
                  }
                }}
                placeholder="Add architectural or security constraint..."
                className="flex-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
              />
              <button
                type="button"
                onClick={addConstraint}
                className="inline-flex items-center gap-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-1.5 text-xs text-slate-200 hover:border-cyan-500/40"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>Add</span>
              </button>
            </div>
            {constraints.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {constraints.map((item, idx) => (
                  <span
                    key={idx}
                    className="inline-flex items-center gap-1.5 rounded-full border border-[#1e2d45] bg-[#080b11] px-3 py-1 text-xs text-slate-300"
                  >
                    <span>{item}</span>
                    <button
                      type="button"
                      onClick={() => setConstraints((prev) => prev.filter((_, i) => i !== idx))}
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* Execution Policy */}
          <div className="space-y-1.5">
            <label htmlFor="policy" className="flex items-center gap-1.5 text-xs font-medium text-slate-300">
              <ShieldCheck className="h-3.5 w-3.5 text-cyan-400" />
              <span>Approval & Execution Policy</span>
            </label>
            <select
              id="policy"
              value={executionPolicy}
              onChange={(e) => setExecutionPolicy(e.target.value)}
              className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
            >
              <option value="standard">
                Standard — Workspace policy governs plan/commit approvals
              </option>
              <option value="strict">
                Strict — Require human plan approval AND pre-PR diff approval
              </option>
              <option value="auto_approve_low_risk">
                Auto-Approve Low Risk — Auto-proceed unless workspace mandates review or sensitive paths change
              </option>
            </select>
          </div>

          <div className="flex items-center justify-end gap-3 pt-2 border-t border-[#1e2d45]">
            <Link
              href="/tasks"
              className="rounded-lg border border-[#1e2d45] bg-[#080b11] px-4 py-2 text-xs font-medium text-slate-300 hover:border-cyan-500/40"
            >
              Cancel
            </Link>
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-5 py-2.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
            >
              {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <ArrowRight className="h-4 w-4" />}
              <span>
                {submitting
                  ? "Queuing..."
                  : taskType === "full_repository_health_audit"
                  ? auditMode === "audit_only"
                    ? "Start Read-Only Repository Audit"
                    : "Start Audit & Autonomous Repair"
                  : "Launch Engineering Task"}
              </span>
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

export default function NewTaskPage() {
  return (
    <Suspense
      fallback={
        <div className="mx-auto max-w-4xl px-4 py-12 text-xs font-mono text-slate-400">
          Loading task wizard...
        </div>
      }
    >
      <NewTaskForm />
    </Suspense>
  );
}
