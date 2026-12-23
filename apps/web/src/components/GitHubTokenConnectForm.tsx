"use client";

import React, { useState } from "react";
import { ExternalLink, Eye, EyeOff, KeyRound, Loader2 } from "lucide-react";
import { api } from "@/lib/api";

const CLASSIC_PAT_URL =
  "https://github.com/settings/tokens/new?description=AegisCode%20AI%20Engineer&scopes=repo,read:org";
const FINE_GRAINED_PAT_URL = "https://github.com/settings/personal-access-tokens/new";

interface GitHubTokenConnectFormProps {
  compact?: boolean;
  submitLabel?: string;
  onSuccess: (message: string) => Promise<void> | void;
  onError: (message: string | null) => void;
}

export function GitHubTokenConnectForm({
  compact = false,
  submitLabel = "Connect & Sync",
  onSuccess,
  onError,
}: GitHubTokenConnectFormProps) {
  const [token, setToken] = useState("");
  const [showToken, setShowToken] = useState(false);
  const [connecting, setConnecting] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = token.trim();
    if (!cleaned) return;
    setConnecting(true);
    onError(null);
    try {
      const res = await api.github.connectPat({ personal_access_token: cleaned });
      setToken("");
      setShowToken(false);
      await onSuccess(
        `Connected GitHub account '${res.installation.account_login}' and synced ${res.synced_count} repositories.`
      );
    } catch (err) {
      onError(err instanceof Error ? err.message : "Failed to connect GitHub Personal Access Token.");
    } finally {
      setConnecting(false);
    }
  };

  return (
    <form
      onSubmit={handleSubmit}
      className={
        compact
          ? "pt-3 space-y-3 border-t border-[#1e2d45]"
          : "rounded-xl border border-[#1e2d45] bg-[#0d1321] p-5 space-y-3.5"
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-slate-100">
          Connect via Encrypted Personal Access Token
        </h2>
        <span className="rounded border border-cyan-500/25 bg-cyan-500/10 px-2 py-0.5 text-[10px] font-mono text-cyan-300">
          Fernet Encrypted
        </span>
      </div>

      <p className="text-xs text-slate-400">
        Generate a scoped token directly on GitHub, paste it below, and sync your authorized repositories.
        Tokens are encrypted server-side and never exposed to browsers or agent sandboxes.
      </p>

      {/* Direct GitHub Token Generation Links */}
      <div className="rounded-lg border border-[#1e2d45] bg-[#080b11] p-3 space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <a
            href={CLASSIC_PAT_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25 transition-colors whitespace-nowrap"
          >
            <span>1. Generate Classic Token (Pre-filled Scopes)</span>
            <ExternalLink className="h-3 w-3" />
          </a>

          <a
            href={FINE_GRAINED_PAT_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/40 transition-colors whitespace-nowrap"
          >
            <span>Fine-Grained Token</span>
            <ExternalLink className="h-3 w-3" />
          </a>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
          <span>Required permissions:</span>
          <code className="rounded bg-[#0d1321] px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
            repo (Classic)
          </code>
          <span>or</span>
          <code className="rounded bg-[#0d1321] px-1.5 py-0.5 font-mono text-[10px] text-slate-200">
            Contents: Read &amp; Write
          </code>
          <code className="rounded bg-[#0d1321] px-1.5 py-0.5 font-mono text-[10px] text-slate-200">
            Pull requests: Read &amp; Write
          </code>
        </div>
      </div>

      <div className="flex flex-col sm:flex-row gap-2">
        <div className="relative flex-1">
          <KeyRound className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
          <input
            type={showToken ? "text" : "password"}
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="2. Paste ghp_... or github_pat_... token here"
            autoComplete="off"
            spellCheck={false}
            className="w-full rounded-lg border border-[#1e2d45] bg-[#080b11] py-2 pl-9 pr-9 text-xs text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none font-mono"
          />
          <button
            type="button"
            onClick={() => setShowToken((prev) => !prev)}
            aria-label={showToken ? "Hide token" : "Show token"}
            title={showToken ? "Hide token" : "Show token"}
            className="absolute right-2.5 top-2 text-slate-500 hover:text-slate-300"
          >
            {showToken ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
          </button>
        </div>
        <button
          type="submit"
          disabled={connecting || !token.trim()}
          className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50 whitespace-nowrap"
        >
          {connecting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
          <span>{connecting ? "Connecting..." : submitLabel}</span>
        </button>
      </div>
    </form>
  );
}
