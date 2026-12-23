"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  FileCode2,
  FileSearch,
  FlaskConical,
  GitBranch,
  GitCommit,
  GitPullRequest,
  Layers,
  ListChecks,
  Loader2,
  Lock,
  Search,
  ShieldAlert,
  ShieldCheck,
  Wrench,
  XCircle,
} from "lucide-react";
import {
  api,
  AuditCheckRecord,
  AuditDetailResponse,
  RepositoryAuditFileItem,
} from "@/lib/api";

type AuditSectionTab = "findings" | "checks" | "inventory" | "repair" | "report";

const SEV_BADGE: Record<string, string> = {
  Critical: "border-rose-500/50 bg-rose-500/15 text-rose-300",
  High: "border-orange-500/50 bg-orange-500/15 text-orange-300",
  Medium: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  Low: "border-sky-500/40 bg-sky-500/10 text-sky-300",
  Informational: "border-slate-600/50 bg-slate-800/70 text-slate-300",
};

const CHECK_BADGE: Record<string, string> = {
  PASSED: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  FAILED: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  BLOCKED: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  NOT_TESTED: "border-slate-600/40 bg-slate-800/70 text-slate-300",
};

export function AuditDashboard({
  auditDetail,
}: {
  auditDetail: AuditDetailResponse;
}) {
  const {
    audit,
    summary,
    root_causes,
    findings,
    repair_plan,
    repair_executions,
    verifications,
    approvals,
    task,
  } = auditDetail;

  const [tab, setTab] = useState<AuditSectionTab>("findings");
  const [sevFilter, setSevFilter] = useState<string>("ALL");
  const [copied, setCopied] = useState(false);

  // Paginated file inventory state
  const [files, setFiles] = useState<RepositoryAuditFileItem[]>([]);
  const [filesTotal, setFilesTotal] = useState(0);
  const [filesSkip, setFilesSkip] = useState(0);
  const filesLimit = 25;
  const [fileSearch, setFileSearch] = useState("");
  const [fileStatusFilter, setFileStatusFilter] = useState("");
  const [fileCatFilter, setFileCatFilter] = useState("");
  const [filesLoading, setFilesLoading] = useState(false);

  const loadFiles = useCallback(async () => {
    setFilesLoading(true);
    try {
      const res = await api.audits.files(audit.id, {
        skip: filesSkip,
        limit: filesLimit,
        search: fileSearch.trim() || undefined,
        inspection_status: fileStatusFilter || undefined,
        category: fileCatFilter || undefined,
      });
      setFiles(res.items);
      setFilesTotal(res.total);
    } catch {
      // ignore transient pagination error
    } finally {
      setFilesLoading(false);
    }
  }, [audit.id, filesSkip, fileSearch, fileStatusFilter, fileCatFilter]);

  useEffect(() => {
    if (tab === "inventory") {
      loadFiles();
    }
  }, [tab, loadFiles]);

  const inv = summary?.inventory_summary || audit.inventory;
  const isAuditOnly = audit.audit_mode === "audit_only";
  const baselineVerif = verifications.find((v) => v.phase === "baseline_audit") || verifications[0];
  const postVerif =
    [...verifications].reverse().find((v) => v.phase !== "baseline_audit") || null;
  const activeChecks: AuditCheckRecord[] =
    postVerif?.checks?.length ? postVerif.checks : baselineVerif?.checks || audit.checks || [];

  const filteredFindings =
    sevFilter === "ALL"
      ? findings
      : findings.filter((f) => f.severity === sevFilter);

  const handleCopyReport = async () => {
    if (!summary?.markdown_report) return;
    try {
      await navigator.clipboard.writeText(summary.markdown_report);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // clipboard unavailable
    }
  };

  const handleDownload = (format: "md" | "json") => {
    if (!summary) return;
    const slug = (audit.repository_full_name || "repository").replace(/\//g, "-");
    const content =
      format === "md"
        ? summary.markdown_report
        : JSON.stringify(auditDetail, null, 2);
    const mime = format === "md" ? "text/markdown;charset=utf-8" : "application/json;charset=utf-8";
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `aegiscode-audit-${slug}-${audit.id.slice(0, 8)}.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const checksPassed = activeChecks.filter((c) => c.status === "PASSED").length;
  const checksFailed = activeChecks.filter((c) => c.status === "FAILED").length;
  const checksBlocked = activeChecks.filter((c) => c.status === "BLOCKED").length;
  const checksNotTested = activeChecks.filter((c) => c.status === "NOT_TESTED").length;

  return (
    <div className="space-y-6">
      {/* Mode & Audit Identity Header */}
      <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
          <div className="space-y-2 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-0.5 text-[11px] font-mono font-semibold uppercase ${
                  isAuditOnly
                    ? "border-cyan-400/50 bg-cyan-500/15 text-cyan-200"
                    : "border-emerald-400/50 bg-emerald-500/15 text-emerald-200"
                }`}
              >
                {isAuditOnly ? <Lock className="h-3 w-3" /> : <Wrench className="h-3 w-3" />}
                <span>
                  {isAuditOnly ? "MODE A: AUDIT ONLY (READ-ONLY)" : "MODE B: AUDIT AND FIX"}
                </span>
              </span>
              <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-[11px] font-mono text-slate-300">
                Scope: {audit.scope || "full_repository"}
              </span>
              {audit.base_commit && (
                <span className="inline-flex items-center gap-1 rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-[11px] font-mono text-cyan-300">
                  <GitCommit className="h-3 w-3" />
                  <span>{audit.base_commit.slice(0, 12)}</span>
                </span>
              )}
              <span className="inline-flex items-center gap-1 rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-[11px] font-mono text-slate-300">
                <GitBranch className="h-3 w-3 text-cyan-400" />
                <span>{audit.branch}</span>
              </span>
            </div>

            <div className="text-xs text-slate-400">
              {isAuditOnly
                ? "Read-only inspection: executes checks and outputs findings & a proposed repair plan without modifying files or opening a Pull Request."
                : "Autonomous repair mode: identifies confirmed root causes, honors approval policies, applies fixes in E2B, verifies with tests, and opens a PR when justified."}
            </div>
          </div>

          {summary && (
            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={handleCopyReport}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-200 hover:border-cyan-500/40"
              >
                {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5 text-cyan-400" />}
                <span>{copied ? "Copied Report" : "Copy Report"}</span>
              </button>
              <button
                type="button"
                onClick={() => handleDownload("md")}
                className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-2 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25"
              >
                <Download className="h-3.5 w-3.5" />
                <span>Download .md</span>
              </button>
              <button
                type="button"
                onClick={() => handleDownload("json")}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-300 hover:border-cyan-500/40"
              >
                <Download className="h-3.5 w-3.5" />
                <span>JSON</span>
              </button>
            </div>
          )}
        </div>

        {/* Clean Repository / Headline Banner */}
        {summary && (
          <div
            className={`rounded-xl border p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 ${
              summary.clean_within_scope
                ? "border-emerald-500/40 bg-emerald-500/10"
                : summary.confirmed_defects_count > 0 && summary.remaining_failures_count === 0 && !isAuditOnly
                ? "border-emerald-500/40 bg-emerald-500/10"
                : "border-cyan-500/30 bg-[#080b11]"
            }`}
          >
            <div className="flex items-start gap-3">
              {summary.clean_within_scope ? (
                <CheckCircle2 className="h-5 w-5 text-emerald-400 shrink-0 mt-0.5" />
              ) : (
                <ShieldCheck className="h-5 w-5 text-cyan-400 shrink-0 mt-0.5" />
              )}
              <div className="space-y-1">
                <div className="text-sm font-semibold text-slate-100">
                  {summary.headline}
                </div>
                <p className="text-xs text-slate-400">
                  Scope: {summary.scope} · Content analysis coverage:{" "}
                  {inv ? `${inv.content_analysis_coverage_pct}% (${inv.files_actually_inspected}/${inv.inspectable_files_count})` : "pending"}
                </p>
              </div>
            </div>

            {audit.pull_request_url && (
              <a
                href={audit.pull_request_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-semibold text-slate-950 hover:bg-emerald-400 shrink-0"
              >
                <GitPullRequest className="h-3.5 w-3.5" />
                <span>PR #{audit.pull_request_number}</span>
                <ExternalLink className="h-3 w-3" />
              </a>
            )}
          </div>
        )}

        {/* KPI Cards */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
          <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3.5 space-y-1">
            <div className="text-[11px] font-mono uppercase text-slate-400">File Coverage</div>
            <div className="text-lg font-bold text-cyan-300 font-mono">
              {inv ? `${inv.content_analysis_coverage_pct}%` : "—"}
            </div>
            <div className="text-[11px] text-slate-400">
              {inv
                ? `${inv.files_actually_inspected} inspected / ${inv.total_tracked_files} tracked (${inv.files_excluded} excluded)`
                : "Inventory running..."}
            </div>
          </div>

          <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3.5 space-y-1">
            <div className="text-[11px] font-mono uppercase text-slate-400">Technical Checks</div>
            <div className="text-lg font-bold text-slate-100 font-mono">
              {checksPassed}/{activeChecks.length} passed
            </div>
            <div className="text-[11px] text-slate-400">
              {checksFailed} failed · {checksBlocked} blocked · {checksNotTested} not tested
            </div>
          </div>

          <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3.5 space-y-1">
            <div className="text-[11px] font-mono uppercase text-slate-400">Findings & Root Causes</div>
            <div className="text-lg font-bold text-slate-100 font-mono">
              {findings.length} finding(s) · {root_causes.length} RC
            </div>
            <div className="text-[11px] text-slate-400">
              {findings.filter((f) => f.severity === "Critical").length} Crit ·{" "}
              {findings.filter((f) => f.severity === "High").length} High ·{" "}
              {findings.filter((f) => f.severity === "Medium").length} Med
            </div>
          </div>

          <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3.5 space-y-1">
            <div className="text-[11px] font-mono uppercase text-slate-400">Repairs & PR</div>
            <div className="text-lg font-bold text-slate-100 font-mono">
              {repair_executions.length} run(s)
            </div>
            <div className="text-[11px] text-slate-400">
              {isAuditOnly
                ? "Disabled (Audit-Only)"
                : audit.pull_request_url
                ? `PR #${audit.pull_request_number} opened`
                : summary?.clean_within_scope
                ? "No PR needed (clean)"
                : `${approvals.filter((a) => a.status === "pending").length} pending approval(s)`}
            </div>
          </div>
        </div>
      </div>

      {/* Audit Section Sub-Navigation */}
      <div className="flex flex-wrap gap-1.5 border-b border-[#1e2d45] pb-2">
        {(
          [
            { id: "findings", label: `Root Causes (${root_causes.length}) & Findings (${findings.length})`, icon: ShieldAlert },
            { id: "checks", label: `Checks (${activeChecks.length})`, icon: FlaskConical },
            { id: "inventory", label: `File Inventory (${inv?.total_tracked_files ?? 0})`, icon: FileSearch },
            { id: "repair", label: `Repair Plan & Changes (${repair_executions.length})`, icon: ListChecks },
            { id: "report", label: "Final Report & Scope", icon: FileCode2 },
          ] as const
        ).map((item) => {
          const Icon = item.icon;
          const active = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => setTab(item.id)}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-xs font-medium transition-colors ${
                active
                  ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/40"
                  : "text-slate-400 hover:bg-[#0d1321] hover:text-slate-100 border border-transparent"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              <span>{item.label}</span>
            </button>
          );
        })}
      </div>

      {/* TAB 1: ROOT CAUSES & FINDINGS */}
      {tab === "findings" && (
        <div className="space-y-6">
          {/* Grouped Root Causes */}
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
                <Layers className="h-4 w-4 text-cyan-400" />
                <span>Identified Root Causes ({root_causes.length})</span>
              </h3>
            </div>
            {root_causes.length === 0 ? (
              <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-4 text-xs text-emerald-200">
                {summary
                  ? summary.headline
                  : "No root causes identified yet (audit in progress or repository clean within scope)."}
              </div>
            ) : (
              <div className="space-y-3">
                {root_causes.map((rc) => (
                  <div key={rc.root_cause_id} className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-4 space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-xs font-bold text-cyan-300">
                          #{rc.priority_rank} {rc.root_cause_id}
                        </span>
                        <span className={`rounded border px-2 py-0.5 text-[10px] font-mono uppercase ${SEV_BADGE[rc.severity] || SEV_BADGE.Medium}`}>
                          {rc.severity}
                        </span>
                        <span className="rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-0.5 text-[10px] font-mono text-slate-300">
                          {rc.symptom_count} linked finding(s)
                        </span>
                        {rc.requires_human_approval && (
                          <span className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[10px] font-mono text-amber-300">
                            Approval Required
                          </span>
                        )}
                      </div>
                      <span className="text-[11px] font-mono uppercase text-slate-400">
                        Status: {rc.status}
                      </span>
                    </div>
                    <div className="text-sm font-semibold text-slate-100">{rc.title}</div>
                    <p className="text-xs text-slate-300">{rc.root_cause_explanation}</p>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-xs">
                      <div className="rounded border border-[#1e2d45] bg-[#0d1321] p-2.5">
                        <span className="font-mono text-slate-400">Primary File: </span>
                        <code className="text-cyan-300">{rc.primary_file}</code>
                        {rc.primary_symbol_or_line && (
                          <span className="text-slate-400"> ({rc.primary_symbol_or_line})</span>
                        )}
                      </div>
                      <div className="rounded border border-[#1e2d45] bg-[#0d1321] p-2.5">
                        <span className="font-mono text-slate-400">Recommended Fix: </span>
                        <span className="text-slate-200">{rc.recommended_fix}</span>
                      </div>
                    </div>
                    {rc.call_sites.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-mono">
                        <span className="text-slate-400">Call sites / related:</span>
                        {rc.call_sites.map((cs) => (
                          <code key={cs} className="rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-0.5 text-slate-300">
                            {cs}
                          </code>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Granular Findings */}
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-slate-100">Detailed Findings ({filteredFindings.length})</h3>
              <div className="flex flex-wrap gap-1">
                {["ALL", "Critical", "High", "Medium", "Low", "Informational"].map((sev) => (
                  <button
                    key={sev}
                    type="button"
                    onClick={() => setSevFilter(sev)}
                    className={`rounded px-2.5 py-1 text-[11px] font-mono ${
                      sevFilter === sev
                        ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                        : "bg-[#080b11] text-slate-400 border border-[#1e2d45]"
                    }`}
                  >
                    {sev}
                  </button>
                ))}
              </div>
            </div>

            {filteredFindings.length === 0 ? (
              <p className="text-xs text-slate-400">No findings match the current filter.</p>
            ) : (
              <div className="space-y-3">
                {filteredFindings.map((f) => (
                  <div key={f.finding_id} className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-4 space-y-2.5 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono font-bold text-cyan-300">{f.finding_id}</span>
                        <span className={`rounded border px-2 py-0.5 text-[10px] font-mono uppercase ${SEV_BADGE[f.severity] || SEV_BADGE.Medium}`}>
                          {f.severity}
                        </span>
                        <span className="rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-0.5 text-[10px] font-mono text-slate-300">
                          {f.nature.replace(/_/g, " ")}
                        </span>
                        {f.root_cause_id && (
                          <span className="font-mono text-[10px] text-cyan-400">→ {f.root_cause_id}</span>
                        )}
                      </div>
                      <span className="font-mono text-[11px] text-slate-400">
                        Confidence {Math.round((f.confidence_level || 0) * 100)}% · {f.status}
                      </span>
                    </div>

                    <div className="text-sm font-semibold text-slate-100">{f.title}</div>
                    <div className="font-mono text-[11px] text-cyan-300">
                      {f.affected_file}{f.line_or_symbol ? ` : ${f.line_or_symbol}` : ""}
                    </div>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                      <div className="rounded border border-[#1e2d45] bg-[#0d1321] p-2.5">
                        <div className="font-mono text-[10px] uppercase text-slate-400">Observed</div>
                        <div className="text-slate-200 mt-0.5">{f.observed_behavior}</div>
                      </div>
                      <div className="rounded border border-[#1e2d45] bg-[#0d1321] p-2.5">
                        <div className="font-mono text-[10px] uppercase text-slate-400">Expected</div>
                        <div className="text-slate-200 mt-0.5">{f.expected_behavior}</div>
                      </div>
                    </div>
                    {f.reproduction_evidence && (
                      <pre className="rounded border border-[#1e2d45] bg-[#0d1321] p-2.5 text-[11px] font-mono text-slate-300 overflow-x-auto whitespace-pre-wrap">
                        {f.reproduction_evidence}
                      </pre>
                    )}
                    <div className="text-slate-300">
                      <span className="font-mono text-cyan-400">Fix: </span>
                      {f.recommended_fix}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* TAB 2: CHECKS BEFORE & AFTER REPAIR */}
      {tab === "checks" && (
        <div className="space-y-6">
          {verifications.map((verif) => (
            <div key={verif.id} className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <FlaskConical className="h-4 w-4 text-cyan-400" />
                  <h3 className="text-sm font-semibold text-slate-100 uppercase font-mono">
                    {verif.phase.replace(/_/g, " ")}
                  </h3>
                </div>
                <span className={`rounded border px-2.5 py-0.5 text-[11px] font-mono uppercase ${CHECK_BADGE[verif.overall_status] || CHECK_BADGE.NOT_TESTED}`}>
                  {verif.overall_status} ({verif.passed_tests}/{verif.total_tests} tests)
                </span>
              </div>

              <div className="space-y-2.5">
                {verif.checks.map((chk) => (
                  <div key={chk.check_id} className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3.5 space-y-1.5 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono font-semibold text-slate-100">{chk.check_id}</span>
                        <span className="rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-0.5 text-[10px] font-mono text-cyan-300">
                          {chk.ecosystem}
                        </span>
                        {chk.command && (
                          <code className="text-[11px] text-slate-400">$ {chk.command}</code>
                        )}
                      </div>
                      <span className={`rounded border px-2 py-0.5 text-[10px] font-mono uppercase ${CHECK_BADGE[chk.status] || CHECK_BADGE.NOT_TESTED}`}>
                        {chk.status}
                        {chk.exit_code !== null && chk.exit_code !== undefined ? ` (exit=${chk.exit_code})` : ""}
                      </span>
                    </div>
                    <p className="text-slate-300">{chk.summary}</p>
                    {chk.reason && (
                      <div className="text-amber-300/90 font-mono text-[11px]">Reason: {chk.reason}</div>
                    )}
                    {(chk.stderr_excerpt || chk.stdout_excerpt) && (
                      <pre className="rounded border border-[#1e2d45] bg-[#0d1321] p-2 text-[11px] font-mono text-slate-300 overflow-x-auto max-h-40 whitespace-pre-wrap">
                        {chk.stderr_excerpt || chk.stdout_excerpt}
                      </pre>
                    )}
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}

      {/* TAB 3: PAGINATED FILE INVENTORY */}
      {tab === "inventory" && (
        <div className="space-y-4">
          {inv && (
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 text-xs">
                <div className="rounded border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Tracked</div>
                  <div className="font-mono font-bold text-slate-100 mt-0.5">{inv.total_tracked_files}</div>
                </div>
                <div className="rounded border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Source</div>
                  <div className="font-mono font-bold text-cyan-300 mt-0.5">{inv.source_files_discovered}</div>
                </div>
                <div className="rounded border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Config</div>
                  <div className="font-mono font-bold text-slate-200 mt-0.5">{inv.config_files_discovered}</div>
                </div>
                <div className="rounded border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Tests</div>
                  <div className="font-mono font-bold text-slate-200 mt-0.5">{inv.test_files_discovered}</div>
                </div>
                <div className="rounded border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Inspected</div>
                  <div className="font-mono font-bold text-emerald-300 mt-0.5">
                    {inv.files_actually_inspected} ({inv.content_analysis_coverage_pct}%)
                  </div>
                </div>
                <div className="rounded border border-[#1e2d45] bg-[#080b11] p-3">
                  <div className="text-slate-400">Excluded / Unread</div>
                  <div className="font-mono font-bold text-amber-300 mt-0.5">
                    {inv.files_excluded} / {inv.files_unreadable}
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap gap-2 text-[11px] font-mono">
                {inv.languages.map((l) => (
                  <span key={l} className="rounded border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-cyan-200">
                    {l}
                  </span>
                ))}
                {inv.frameworks.map((fw) => (
                  <span key={fw} className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-slate-300">
                    {fw}
                  </span>
                ))}
                {inv.database_technologies.map((db) => (
                  <span key={db} className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-emerald-300">
                    DB: {db}
                  </span>
                ))}
              </div>
            </div>
          )}

          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
            <div className="flex flex-col sm:flex-row gap-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
                <input
                  type="text"
                  value={fileSearch}
                  onChange={(e) => {
                    setFileSearch(e.target.value);
                    setFilesSkip(0);
                  }}
                  placeholder="Filter file paths..."
                  className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] py-2 pl-8 pr-3 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                />
              </div>
              <select
                value={fileStatusFilter}
                onChange={(e) => {
                  setFileStatusFilter(e.target.value);
                  setFilesSkip(0);
                }}
                className="rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-200"
              >
                <option value="">All Inspection Statuses</option>
                <option value="inspected">Inspected</option>
                <option value="static_only">Static Only</option>
                <option value="excluded">Excluded</option>
                <option value="unreadable">Unreadable</option>
              </select>
              <select
                value={fileCatFilter}
                onChange={(e) => {
                  setFileCatFilter(e.target.value);
                  setFilesSkip(0);
                }}
                className="rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-200"
              >
                <option value="">All Categories</option>
                <option value="source">Source</option>
                <option value="entrypoint">Entrypoint</option>
                <option value="auth_authz">Auth / Authz</option>
                <option value="api_definition">API Definition</option>
                <option value="test">Test</option>
                <option value="config">Config</option>
                <option value="manifest">Manifest</option>
                <option value="ci_cd">CI/CD</option>
                <option value="excluded">Excluded</option>
              </select>
            </div>

            {filesLoading ? (
              <div className="py-8 flex items-center justify-center gap-2 text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
                <span>Loading file inventory page...</span>
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[#1e2d45] bg-[#080b11] font-mono text-[11px] uppercase text-slate-400">
                    <tr>
                      <th className="px-3 py-2">File Path</th>
                      <th className="px-3 py-2">Category</th>
                      <th className="px-3 py-2">Ecosystem</th>
                      <th className="px-3 py-2">Status</th>
                      <th className="px-3 py-2">Notes</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1e2d45]">
                    {files.map((f) => (
                      <tr key={f.id}>
                        <td className="px-3 py-2 font-mono text-slate-200 break-all">{f.file_path}</td>
                        <td className="px-3 py-2 font-mono text-cyan-300 whitespace-nowrap">{f.category}</td>
                        <td className="px-3 py-2 font-mono text-slate-400 whitespace-nowrap">{f.ecosystem}</td>
                        <td className="px-3 py-2 font-mono whitespace-nowrap">
                          <span
                            className={`rounded px-2 py-0.5 text-[10px] ${
                              f.inspection_status === "inspected"
                                ? "bg-emerald-500/15 text-emerald-300"
                                : f.inspection_status === "excluded"
                                ? "bg-slate-700/50 text-slate-300"
                                : f.inspection_status === "unreadable"
                                ? "bg-rose-500/15 text-rose-300"
                                : "bg-amber-500/15 text-amber-300"
                            }`}
                          >
                            {f.inspection_status}
                          </span>
                        </td>
                        <td className="px-3 py-2 text-slate-400">
                          {f.exclusion_reason || f.unreadable_reason || (f.line_count ? `${f.line_count} lines` : "—")}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <div className="flex items-center justify-between pt-2 border-t border-[#1e2d45] text-xs text-slate-400">
              <span>
                Showing {filesTotal === 0 ? 0 : filesSkip + 1}–{Math.min(filesSkip + filesLimit, filesTotal)} of {filesTotal}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={filesSkip === 0}
                  onClick={() => setFilesSkip((s) => Math.max(0, s - filesLimit))}
                  className="inline-flex items-center gap-1 rounded border border-[#1e2d45] bg-[#080b11] px-2.5 py-1 disabled:opacity-40"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                  <span>Prev</span>
                </button>
                <button
                  type="button"
                  disabled={filesSkip + filesLimit >= filesTotal}
                  onClick={() => setFilesSkip((s) => s + filesLimit)}
                  className="inline-flex items-center gap-1 rounded border border-[#1e2d45] bg-[#080b11] px-2.5 py-1 disabled:opacity-40"
                >
                  <span>Next</span>
                  <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* TAB 4: REPAIR PLAN & APPLIED CHANGES */}
      {tab === "repair" && (
        <div className="space-y-6">
          {repair_plan && (
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-slate-100">Prioritized Repair Plan</h3>
                <span className="rounded border border-[#1e2d45] bg-[#080b11] px-2.5 py-0.5 text-[11px] font-mono uppercase text-cyan-300">
                  {repair_plan.status}
                </span>
              </div>
              <p className="text-xs text-slate-300">{repair_plan.summary}</p>
              {repair_plan.approval_reasons.length > 0 && (
                <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200 space-y-1">
                  <div className="font-mono uppercase text-[11px]">Approval Policy Triggers</div>
                  <ul className="list-disc pl-5">
                    {repair_plan.approval_reasons.map((r, i) => (
                      <li key={i}>{r}</li>
                    ))}
                  </ul>
                </div>
              )}
              <div className="space-y-2">
                {repair_plan.steps.map((st) => (
                  <div key={st.step_number} className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 text-xs space-y-1">
                    <div className="font-semibold text-slate-100">
                      {st.step_number}. {st.title}
                    </div>
                    <p className="text-slate-400 whitespace-pre-wrap">{st.description}</p>
                  </div>
                ))}
              </div>
            </div>
          )}

          {repair_executions.length > 0 && (
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
              <h3 className="text-sm font-semibold text-slate-100">Repair Executions</h3>
              {repair_executions.map((rx) => (
                <div key={rx.id} className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3.5 space-y-2 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-cyan-300">
                      Attempt #{rx.attempt_number} · {rx.agent} ({rx.runtime_used || rx.model_used || "runtime"})
                    </span>
                    <span className={`font-mono uppercase ${rx.status === "succeeded" ? "text-emerald-400" : "text-rose-400"}`}>
                      {rx.status}
                    </span>
                  </div>
                  <p className="text-slate-300">{rx.summary}</p>
                  {rx.modified_files.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {rx.modified_files.map((mf) => (
                        <code key={mf} className="rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-0.5 text-[11px] text-cyan-300">
                          {mf}
                        </code>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {task?.diff && task.diff.files.length > 0 && (
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3">
              <h3 className="text-sm font-semibold text-slate-100">
                Code Diff ({task.diff.files_changed} file(s), +{task.diff.total_additions} / -{task.diff.total_deletions})
              </h3>
              {task.diff.files.map((file) => (
                <div key={file.file_path} className="rounded-lg border border-[#1e2d45] bg-[#080b11] overflow-hidden">
                  <div className="border-b border-[#1e2d45] px-3 py-2 text-xs font-mono text-cyan-300 flex justify-between">
                    <span>{file.file_path}</span>
                    <span>+{file.additions} / -{file.deletions}</span>
                  </div>
                  <pre className="p-3 text-[11px] font-mono text-slate-300 overflow-x-auto max-h-72 whitespace-pre">
                    {file.patch}
                  </pre>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* TAB 5: FINAL REPORT & SCOPE */}
      {tab === "report" && (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4">
          {!summary ? (
            <p className="text-xs text-slate-400">Final report will appear once the audit workflow completes or reaches an approval gate.</p>
          ) : (
            <>
              {summary.scope_and_limitations.length > 0 && (
                <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-4 space-y-1.5 text-xs">
                  <div className="flex items-center gap-1.5 font-mono uppercase text-[11px] text-amber-300">
                    <AlertTriangle className="h-3.5 w-3.5" />
                    <span>Audited Scope & Limitations</span>
                  </div>
                  <ul className="list-disc pl-5 text-slate-300 space-y-1">
                    {summary.scope_and_limitations.map((lim, idx) => (
                      <li key={idx}>{lim}</li>
                    ))}
                  </ul>
                </div>
              )}
              <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-4 overflow-x-auto">
                <pre className="text-xs font-mono text-slate-200 whitespace-pre-wrap leading-relaxed">
                  {summary.markdown_report}
                </pre>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

export default AuditDashboard;
