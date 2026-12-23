"use client";

import React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ShieldCheck } from "lucide-react";

export function Footer() {
  const pathname = usePathname() || "/";
  if (pathname === "/login" || pathname === "/signup") {
    return null;
  }

  return (
    <footer className="border-t border-[#1e2d45] bg-[#080b11] py-6 px-4 sm:px-6">
      <div className="mx-auto flex max-w-7xl flex-col gap-3 sm:flex-row sm:items-center sm:justify-between text-xs text-slate-400">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-cyan-400" />
          <span className="font-semibold text-slate-200">AegisCode</span>
          <span className="text-slate-500">Autonomous AI Software Engineering Platform</span>
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <Link href="/dashboard" className="hover:text-cyan-400 transition-colors">
            Dashboard
          </Link>
          <Link href="/repositories" className="hover:text-cyan-400 transition-colors">
            Repositories
          </Link>
          <Link href="/approvals" className="hover:text-cyan-400 transition-colors">
            Approvals
          </Link>
          <Link href="/agents" className="hover:text-cyan-400 transition-colors">
            Agents
          </Link>
          <Link href="/settings" className="hover:text-cyan-400 transition-colors">
            Settings
          </Link>
        </div>
      </div>
    </footer>
  );
}

export default Footer;
