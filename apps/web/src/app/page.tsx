"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Bot,
  CheckCircle2,
  Cpu,
  FileCode2,
  GitBranch,
  GitPullRequest,
  Lock,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Wrench,
} from "lucide-react";
import { getToken } from "@/lib/api";

const WORKFLOW_STAGES = [
  {
    step: "01",
    title: "Repository Research",
    desc: "Inspects directory structure, frameworks, dependencies, and test scripts in a read-only pass.",
    icon: FileCode2,
  },
  {
    step: "02",
    title: "Targeted Planning",
    desc: "Maps impacted files, compatibility risks, and acceptance criteria with optional human plan approval.",
    icon: Cpu,
  },
  {
    step: "03",
    title: "Isolated Sandbox Coding",
    desc: "OpenHands SDK agent implements scoped edits inside ephemeral micro-VM sandboxes with zero host access.",
    icon: Terminal,
  },
  {
    step: "04",
    title: "Real Tests & Bounded Repair",
    desc: "Executes real test commands, parses stdout/stderr and exit codes, and runs bounded repair loops.",
    icon: Wrench,
  },
  {
    step: "05",
    title: "Security & Code Review",
    desc: "Scans diffs for secrets, injection vectors, and SSRF while verifying acceptance criteria alignment.",
    icon: ShieldAlert,
  },
  {
    step: "06",
    title: "Approved Branch & Real PR",
    desc: "Enforces human approval gates before creating a dedicated branch, commit, and verified GitHub Pull Request.",
    icon: GitPullRequest,
  },
];

export default function LandingPage() {
  const [signedIn, setSignedIn] = useState(false);

  useEffect(() => {
    setSignedIn(!!getToken());
  }, []);

  return (
    <div className="min-h-screen bg-[#080b11] text-slate-100 overflow-x-hidden">
      <section className="relative border-b border-[#1e2d45]">
        <div
          className="pointer-events-none absolute inset-0 opacity-20"
          style={{
            backgroundImage:
              "radial-gradient(circle at 50% 0%, rgba(6, 182, 212, 0.28), transparent 60%)",
          }}
        />
        <div className="relative mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:py-24">
          <div className="max-w-3xl space-y-6">
            <div className="inline-flex items-center gap-2 rounded-full border border-cyan-500/30 bg-cyan-500/10 px-3 py-1 text-xs font-mono text-cyan-300">
              <ShieldCheck className="h-3.5 w-3.5" />
              <span>Autonomous AI Software Engineer · Sandbox-First Execution</span>
            </div>

            <h1 className="text-3xl sm:text-5xl font-bold tracking-tight text-slate-50 leading-tight">
              From engineering task to verified{" "}
              <span className="text-cyan-400">GitHub Pull Request</span>.
            </h1>

            <p className="text-base sm:text-lg text-slate-300 leading-relaxed max-w-2xl">
              AegisCode connects to your GitHub repositories, analyzes codebases, plans minimal changes,
              writes code inside isolated micro-VM sandboxes via OpenHands, runs real test suites and
              security audits, and opens human-approved Pull Requests.
            </p>

            <div className="flex flex-wrap items-center gap-3 pt-2">
              <Link
                href={signedIn ? "/tasks/new" : "/signup"}
                className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-5 py-2.5 text-sm font-semibold text-slate-950 hover:bg-cyan-400 transition-colors"
              >
                <span>{signedIn ? "Create Engineering Task" : "Start Engineering Workspace"}</span>
                <ArrowRight className="h-4 w-4" />
              </Link>
              <Link
                href={signedIn ? "/dashboard" : "/login"}
                className="inline-flex items-center gap-2 rounded-lg border border-[#1e2d45] bg-[#0d1321] px-5 py-2.5 text-sm font-medium text-slate-200 hover:border-cyan-500/40 transition-colors"
              >
                <span>{signedIn ? "Open Dashboard" : "Sign In"}</span>
              </Link>
            </div>
          </div>

          <div className="mt-12 grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5">
              <div className="flex items-center gap-2 text-cyan-400 text-xs font-mono uppercase tracking-wider mb-2">
                <Lock className="h-4 w-4" />
                <span>Fail-Closed Isolation</span>
              </div>
              <p className="text-sm text-slate-300">
                Customer repository code never executes on the API host or worker. Production enforces
                ephemeral E2B sandboxes with strict tool and network allowlists.
              </p>
            </div>
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5">
              <div className="flex items-center gap-2 text-cyan-400 text-xs font-mono uppercase tracking-wider mb-2">
                <Bot className="h-4 w-4" />
                <span>Conditional Multi-Agent Orchestration</span>
              </div>
              <p className="text-sm text-slate-300">
                Supervisor, Researcher, Planner, Coder, Tester, Repair, Security, and Reviewer agents
                are selected dynamically by task complexity and risk.
              </p>
            </div>
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5">
              <div className="flex items-center gap-2 text-cyan-400 text-xs font-mono uppercase tracking-wider mb-2">
                <GitBranch className="h-4 w-4" />
                <span>Auditable GitHub Delivery</span>
              </div>
              <p className="text-sm text-slate-300">
                Every workflow enforces dedicated task branches, stale-base detection, human approval
                gates for high-risk diffs, and idempotent Pull Requests.
              </p>
            </div>
          </div>
        </div>
      </section>

      <section className="mx-auto max-w-7xl px-4 py-16 sm:px-6">
        <div className="mb-10 max-w-2xl">
          <h2 className="text-2xl font-bold tracking-tight text-slate-100">
            Persisted State-Machine Workflow
          </h2>
          <p className="mt-2 text-sm text-slate-400">
            Tasks run on durable background workers with lease heartbeats and survive service restarts
            or browser closure without losing diff artifacts or approval checkpoints.
          </p>
        </div>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {WORKFLOW_STAGES.map((stage) => {
            const Icon = stage.icon;
            return (
              <div
                key={stage.step}
                className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 hover:border-cyan-500/40 transition-colors"
              >
                <div className="flex items-center justify-between mb-3">
                  <span className="text-xs font-mono text-cyan-400">STAGE {stage.step}</span>
                  <Icon className="h-4 w-4 text-slate-400" />
                </div>
                <h3 className="text-base font-semibold text-slate-100">{stage.title}</h3>
                <p className="mt-2 text-sm text-slate-400 leading-relaxed">{stage.desc}</p>
              </div>
            );
          })}
        </div>

        <div className="mt-12 rounded-xl border border-[#1e2d45] bg-[#0d1321] p-6 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="space-y-1">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
              <span>Zero fabricated telemetry, execution, or PR claims</span>
            </div>
            <p className="text-xs text-slate-400">
              Every token count, sandbox command exit code, security scan finding, and PR URL comes directly
              from real providers and GitHub API responses.
            </p>
          </div>
          <Link
            href={signedIn ? "/onboarding" : "/signup"}
            className="inline-flex items-center justify-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 shrink-0"
          >
            <span>{signedIn ? "Workspace Onboarding" : "Create Account"}</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </section>
    </div>
  );
}
