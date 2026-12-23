"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  Activity,
  AlertCircle,
  Bot,
  CheckCircle2,
  Cpu,
  Loader2,
  Lock,
  RefreshCw,
  SlidersHorizontal,
  Terminal,
} from "lucide-react";
import { AgentConfigWithTelemetry, AgentsOverviewResponse, api } from "@/lib/api";

interface AgentEditDraft {
  model_provider: string;
  model_name: string;
  temperature: number;
  max_tokens: number;
  timeout_seconds: number;
}

export default function AgentsPage() {
  const [data, setData] = useState<AgentsOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [savingRole, setSavingRole] = useState<string | null>(null);
  const [editingRole, setEditingRole] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, AgentEditDraft>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadAgents = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.agents.listOverview();
      setData(res);
      const nextDrafts: Record<string, AgentEditDraft> = {};
      for (const a of res.agents) {
        nextDrafts[a.role] = {
          model_provider: a.model_provider,
          model_name: a.model_name,
          temperature: a.temperature,
          max_tokens: a.max_tokens,
          timeout_seconds: a.timeout_seconds,
        };
      }
      setDrafts(nextDrafts);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load agent telemetry.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAgents();
  }, []);

  const handleToggleEnabled = async (agent: AgentConfigWithTelemetry) => {
    if (agent.mandatory) return;
    setSavingRole(agent.role);
    setError(null);
    setNotice(null);
    try {
      await api.agents.updateConfig(agent.role, { enabled: !agent.enabled });
      setNotice(`Updated configuration for '${agent.role}' agent.`);
      await loadAgents();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update agent configuration.");
    } finally {
      setSavingRole(null);
    }
  };

  const handleSaveOverrides = async (role: string) => {
    const draft = drafts[role];
    if (!draft) return;
    setSavingRole(role);
    setError(null);
    setNotice(null);
    try {
      await api.agents.updateConfig(role, {
        model_provider: draft.model_provider,
        model_name: draft.model_name.trim(),
        temperature: Number(draft.temperature),
        max_tokens: Number(draft.max_tokens),
        timeout_seconds: Number(draft.timeout_seconds),
      });
      setNotice(`Saved runtime overrides for '${role}' agent.`);
      setEditingRole(null);
      await loadAgents();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save agent overrides.");
    } finally {
      setSavingRole(null);
    }
  };

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-100">
            Agent Configuration & Execution Telemetry
          </h1>
          <p className="text-xs sm:text-sm text-slate-400">
            Conditional multi-agent orchestration backed by persisted MongoDB runs and token accounting.
          </p>
        </div>
        <button
          type="button"
          onClick={loadAgents}
          className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-2 text-xs text-slate-300 hover:border-cyan-500/40 self-start"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Refresh Telemetry</span>
        </button>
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

      {loading && !data ? (
        <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-12 flex items-center justify-center gap-2 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
          <span>Loading agent orchestration telemetry...</span>
        </div>
      ) : data ? (
        <>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-4 space-y-1">
              <div className="flex items-center gap-2 text-xs font-mono uppercase text-slate-400">
                <Cpu className="h-3.5 w-3.5 text-cyan-400" />
                <span>Primary Coding Runtime</span>
              </div>
              <div className="text-base font-semibold text-cyan-300 font-mono">
                {data.coder_runtime}
              </div>
              <div className="text-[11px] text-slate-400">
                Sandbox boundary: {data.sandbox_provider}
              </div>
            </div>

            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-4 space-y-1">
              <div className="flex items-center gap-2 text-xs font-mono uppercase text-slate-400">
                <Activity className="h-3.5 w-3.5 text-cyan-400" />
                <span>Primary LLM Gateway</span>
              </div>
              <div className="text-base font-semibold text-slate-100 font-mono">
                {data.model_health.primary_provider} / {data.model_health.primary_model}
              </div>
              <div className="text-[11px] text-slate-400">
                Credentials: {data.model_health.primary_configured ? "Configured" : "Missing key"}
              </div>
            </div>

            <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-4 space-y-1">
              <div className="flex items-center gap-2 text-xs font-mono uppercase text-slate-400">
                <Terminal className="h-3.5 w-3.5 text-cyan-400" />
                <span>Fallback LLM Provider</span>
              </div>
              <div className="text-base font-semibold text-slate-100 font-mono">
                {data.model_health.fallback_provider
                  ? `${data.model_health.fallback_provider} / ${data.model_health.fallback_model || "default"}`
                  : "Not configured"}
              </div>
              <div className="text-[11px] text-slate-400">
                Max task budget: {data.model_health.max_tokens_per_task.toLocaleString()} tokens
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {data.agents.map((agent) => (
              <div
                key={agent.role}
                className="rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-4"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Bot className="h-4 w-4 text-cyan-400" />
                      <h2 className="text-base font-semibold text-slate-100 capitalize">
                        {agent.role} Agent
                      </h2>
                      {(agent.mandatory || ["supervisor", "coder", "security", "reviewer"].includes(agent.role)) && (
                        <span
                          title="Mandatory policy gate cannot be disabled"
                          className="inline-flex items-center gap-1 rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-mono text-amber-300"
                        >
                          <Lock className="h-2.5 w-2.5" />
                          MANDATORY GATE
                        </span>
                      )}
                      {agent.telemetry.running_now > 0 && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-cyan-500/15 px-2 py-0.5 text-[10px] font-mono text-cyan-300">
                          <span className="h-1.5 w-1.5 rounded-full bg-cyan-400 animate-pulse" />
                          Running ({agent.telemetry.running_now})
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-slate-400">{agent.description}</p>
                  </div>

                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      onClick={() => setEditingRole((prev) => (prev === agent.role ? null : agent.role))}
                      title="Edit model and parameter overrides"
                      className="inline-flex items-center gap-1 rounded-lg border border-[#1e2d45] bg-[#080b11] px-2 py-1 text-[11px] font-mono text-slate-300 hover:border-cyan-500/40"
                    >
                      <SlidersHorizontal className="h-3 w-3" />
                      <span>Config</span>
                    </button>
                    <button
                      type="button"
                      disabled={
                        savingRole === agent.role ||
                        Boolean(agent.mandatory) ||
                        ["supervisor", "coder", "security", "reviewer"].includes(agent.role)
                      }
                      onClick={() => handleToggleEnabled(agent)}
                      className={`rounded-lg px-2.5 py-1 text-[11px] font-mono border transition-colors ${
                        agent.enabled
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                          : "border-slate-600 bg-slate-800 text-slate-400"
                      } disabled:opacity-60`}
                    >
                      {agent.enabled ? "ENABLED" : "DISABLED"}
                    </button>
                  </div>
                </div>

                {editingRole === agent.role && drafts[agent.role] && (
                  <div className="rounded-lg border border-cyan-500/30 bg-[#080b11] p-3.5 space-y-3 text-xs">
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      <label className="space-y-1">
                        <span className="block text-[11px] font-mono text-slate-400">Provider</span>
                        <select
                          aria-label={`${agent.role} model provider`}
                          value={drafts[agent.role].model_provider}
                          onChange={(e) => {
                            const prov = e.target.value;
                            const suggested = data.permitted_models?.[prov]?.[0] || drafts[agent.role].model_name;
                            setDrafts((prev) => ({
                              ...prev,
                              [agent.role]: {
                                ...prev[agent.role],
                                model_provider: prov,
                                model_name: suggested,
                              },
                            }));
                          }}
                          className="w-full rounded border border-[#1e2d45] bg-[#0d1321] px-2.5 py-1.5 font-mono text-xs text-slate-100"
                        >
                          {(data.supported_providers || ["groq", "gemini"]).map((p) => (
                            <option key={p} value={p}>
                              {p}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="space-y-1">
                        <span className="block text-[11px] font-mono text-slate-400">Model Name</span>
                        <input
                          type="text"
                          list={`models-${agent.role}`}
                          aria-label={`${agent.role} model name`}
                          value={drafts[agent.role].model_name}
                          onChange={(e) =>
                            setDrafts((prev) => ({
                              ...prev,
                              [agent.role]: { ...prev[agent.role], model_name: e.target.value },
                            }))
                          }
                          className="w-full rounded border border-[#1e2d45] bg-[#0d1321] px-2.5 py-1.5 font-mono text-xs text-slate-100"
                        />
                        <datalist id={`models-${agent.role}`}>
                          {(data.permitted_models?.[drafts[agent.role].model_provider] || []).map((m) => (
                            <option key={m} value={m} />
                          ))}
                        </datalist>
                      </label>
                    </div>
                    <div className="grid grid-cols-3 gap-2">
                      <label className="space-y-1">
                        <span className="block text-[11px] font-mono text-slate-400">Temp</span>
                        <input
                          type="number"
                          min={0}
                          max={1.5}
                          step={0.1}
                          value={drafts[agent.role].temperature}
                          onChange={(e) =>
                            setDrafts((prev) => ({
                              ...prev,
                              [agent.role]: { ...prev[agent.role], temperature: Number(e.target.value) },
                            }))
                          }
                          className="w-full rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-1 font-mono text-xs text-slate-100"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="block text-[11px] font-mono text-slate-400">Max Tokens</span>
                        <input
                          type="number"
                          min={256}
                          max={32768}
                          step={256}
                          value={drafts[agent.role].max_tokens}
                          onChange={(e) =>
                            setDrafts((prev) => ({
                              ...prev,
                              [agent.role]: { ...prev[agent.role], max_tokens: Number(e.target.value) },
                            }))
                          }
                          className="w-full rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-1 font-mono text-xs text-slate-100"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="block text-[11px] font-mono text-slate-400">Timeout (s)</span>
                        <input
                          type="number"
                          min={10}
                          max={1200}
                          value={drafts[agent.role].timeout_seconds}
                          onChange={(e) =>
                            setDrafts((prev) => ({
                              ...prev,
                              [agent.role]: { ...prev[agent.role], timeout_seconds: Number(e.target.value) },
                            }))
                          }
                          className="w-full rounded border border-[#1e2d45] bg-[#0d1321] px-2 py-1 font-mono text-xs text-slate-100"
                        />
                      </label>
                    </div>
                    <div className="flex justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setEditingRole(null)}
                        className="rounded border border-[#1e2d45] px-2.5 py-1 text-[11px] text-slate-300"
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        disabled={savingRole === agent.role}
                        onClick={() => handleSaveOverrides(agent.role)}
                        className="rounded bg-cyan-500 px-3 py-1 text-[11px] font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
                      >
                        {savingRole === agent.role ? "Saving..." : "Save Override"}
                      </button>
                    </div>
                  </div>
                )}

                <div className="grid grid-cols-4 gap-2 text-center rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 text-xs">
                  <div>
                    <div className="text-[10px] text-slate-500 uppercase">Runs</div>
                    <div className="font-mono font-semibold text-slate-200 mt-0.5">
                      {agent.telemetry.total_runs}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500 uppercase">Passed</div>
                    <div className="font-mono font-semibold text-emerald-300 mt-0.5">
                      {agent.telemetry.completed_runs}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500 uppercase">Tokens</div>
                    <div className="font-mono font-semibold text-cyan-300 mt-0.5">
                      {agent.telemetry.total_tokens.toLocaleString()}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500 uppercase">Avg Time</div>
                    <div className="font-mono font-semibold text-slate-300 mt-0.5">
                      {agent.telemetry.avg_duration_seconds}s
                    </div>
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-slate-500">
                  <span>
                    Model: {agent.model_provider}/{agent.model_name} (T={agent.temperature})
                  </span>
                  <span>
                    MaxTok: {agent.max_tokens} · Timeout: {agent.timeout_seconds}s · Cost: ${agent.telemetry.total_cost_usd.toFixed(4)}
                  </span>
                </div>

                {agent.allowed_tools.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {agent.allowed_tools.map((tool) => (
                      <code
                        key={tool}
                        className="rounded border border-[#1e2d45] bg-[#080b11] px-2 py-0.5 text-[10px] text-slate-300"
                      >
                        {tool}
                      </code>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>

          {/* Recent Runs Table */}
          <div className="rounded-xl border border-[#1e2d45] bg-[#0d1321] overflow-hidden">
            <div className="border-b border-[#1e2d45] px-5 py-3 text-sm font-semibold text-slate-100">
              Recent Agent Executions
            </div>
            {data.recent_runs.length === 0 ? (
              <div className="p-6 text-xs text-slate-400">No execution runs recorded yet.</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[#1e2d45] bg-[#080b11] font-mono text-[11px] uppercase text-slate-400">
                    <tr>
                      <th className="px-4 py-2.5">Agent</th>
                      <th className="px-4 py-2.5">Task</th>
                      <th className="px-4 py-2.5">Status</th>
                      <th className="px-4 py-2.5">Tokens</th>
                      <th className="px-4 py-2.5">Duration</th>
                      <th className="px-4 py-2.5">Cost</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1e2d45]">
                    {data.recent_runs.map((r) => (
                      <tr key={r.id}>
                        <td className="px-4 py-2.5 font-mono uppercase text-cyan-300">{r.agent}</td>
                        <td className="px-4 py-2.5 font-mono">
                          <Link href={`/tasks/${r.task_id}`} className="text-slate-300 hover:text-cyan-400 underline">
                            {r.task_id.slice(0, 8)}
                          </Link>
                        </td>
                        <td className="px-4 py-2.5 font-mono text-slate-200">{r.status}</td>
                        <td className="px-4 py-2.5 font-mono text-slate-300">
                          {(r.input_tokens + r.output_tokens).toLocaleString()}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-slate-400">{r.duration_seconds}s</td>
                        <td className="px-4 py-2.5 font-mono text-slate-300">${r.cost_usd.toFixed(5)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      ) : null}
    </div>
  );
}
