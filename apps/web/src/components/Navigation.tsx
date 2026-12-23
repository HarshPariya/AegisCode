"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  Bot,
  Building2,
  FolderGit2,
  GitPullRequest,
  History,
  LayoutDashboard,
  LogOut,
  Menu,
  Plus,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  X,
} from "lucide-react";
import {
  api,
  getActiveOrganizationId,
  getToken,
  OrganizationItem,
  setActiveOrganizationId,
  UserProfile,
} from "@/lib/api";

const NAV_ITEMS = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { href: "/tasks", label: "Tasks", icon: Terminal },
  { href: "/repositories", label: "Repositories", icon: FolderGit2 },
  { href: "/approvals", label: "Approvals", icon: ShieldAlert },
  { href: "/pull-requests", label: "Pull Requests", icon: GitPullRequest },
  { href: "/agents", label: "Agents", icon: Bot },
  { href: "/history", label: "History", icon: History },
  { href: "/settings", label: "Settings", icon: Settings },
];

export function Navigation() {
  const pathname = usePathname() || "/";
  const router = useRouter();
  const [hasToken, setHasToken] = useState(false);
  const [user, setUser] = useState<UserProfile | null>(null);
  const [orgs, setOrgs] = useState<OrganizationItem[]>([]);
  const [activeOrgId, setActiveOrgIdState] = useState<string>("");
  const [mobileOpen, setMobileOpen] = useState(false);

  useEffect(() => {
    const token = getToken();
    setHasToken(!!token);
    if (token && pathname !== "/login" && pathname !== "/signup") {
      Promise.all([api.auth.me(), api.organizations.list().catch(() => [])])
        .then(([me, orgList]) => {
          setUser(me);
          setOrgs(orgList);
          const stored = getActiveOrganizationId();
          const validIds = new Set(orgList.map((o) => o.id));
          const resolved =
            stored && (validIds.size === 0 || validIds.has(stored))
              ? stored
              : me.organization_id || orgList[0]?.id || "";
          if (resolved) {
            setActiveOrganizationId(resolved);
            setActiveOrgIdState(resolved);
          }
        })
        .catch(() => {
          setUser(null);
          setOrgs([]);
        });
    } else {
      setUser(null);
      setOrgs([]);
    }
    setMobileOpen(false);
  }, [pathname]);

  const handleSwitchOrg = (newOrgId: string) => {
    if (!newOrgId || newOrgId === activeOrgId) return;
    setActiveOrganizationId(newOrgId);
    setActiveOrgIdState(newOrgId);
    window.location.reload();
  };

  if (pathname === "/login" || pathname === "/signup") {
    return null;
  }

  const handleLogout = async () => {
    await api.auth.logout();
    setHasToken(false);
    setUser(null);
    router.push("/login");
  };

  return (
    <header className="sticky top-0 z-40 border-b border-[#1e2d45] bg-[#080b11]/90 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-2 px-3 py-2.5 sm:px-6">
        <div className="flex flex-1 items-center gap-2.5 min-w-0 overflow-hidden">
          <Link href="/" className="flex items-center gap-2 shrink-0 group">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-cyan-500/30 bg-cyan-500/10 text-cyan-400 group-hover:border-cyan-400/60 transition-colors">
              <ShieldCheck className="h-4.5 w-4.5" />
            </div>
            <div className="flex flex-col leading-none">
              <span className="text-sm font-semibold tracking-tight text-slate-100">
                Aegis<span className="text-cyan-400">Code</span>
              </span>
              <span className="hidden 2xl:block text-[10px] font-mono uppercase tracking-wider text-slate-400 whitespace-nowrap">
                AI Software Engineer
              </span>
            </div>
          </Link>

          {hasToken && (
            <nav className="hidden xl:flex items-center gap-0.5 min-w-0 overflow-x-auto" aria-label="Main navigation">
              {NAV_ITEMS.map((item) => {
                const active =
                  pathname === item.href ||
                  (item.href !== "/dashboard" && pathname.startsWith(`${item.href}/`));
                const Icon = item.icon;
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={`flex items-center gap-1 whitespace-nowrap rounded-lg px-2 py-1.5 text-xs font-medium transition-colors shrink-0 ${
                      active
                        ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/30"
                        : "text-slate-400 hover:bg-[#0d1321] hover:text-slate-100 border border-transparent"
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5 shrink-0" />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
            </nav>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {hasToken ? (
            <>
              {orgs.length > 0 && (
                <label className="hidden md:inline-flex items-center gap-1.5 rounded-lg border border-[#1e2d45] bg-[#0d1321] px-2 py-1 text-xs text-slate-300">
                  <Building2 className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
                  <select
                    aria-label="Active workspace organization"
                    value={activeOrgId}
                    onChange={(e) => handleSwitchOrg(e.target.value)}
                    className="max-w-[125px] truncate bg-transparent text-xs text-slate-200 focus:outline-none cursor-pointer"
                  >
                    {orgs.map((o) => (
                      <option key={o.id} value={o.id} className="bg-[#080b11] text-slate-200">
                        {o.name}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              <Link
                href="/tasks/new"
                className="hidden sm:inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 transition-colors"
              >
                <Plus className="h-3.5 w-3.5 shrink-0" />
                <span>New Task</span>
              </Link>

              {user && (
                <Link
                  href="/settings"
                  className="hidden 2xl:flex items-center gap-2 whitespace-nowrap rounded-lg border border-[#1e2d45] bg-[#0d1321] px-2.5 py-1.5 text-xs text-slate-300 hover:border-cyan-500/40"
                >
                  <Activity className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
                  <span className="max-w-[100px] truncate">{user.username}</span>
                </Link>
              )}

              <button
                type="button"
                onClick={handleLogout}
                title="Sign out"
                className="hidden sm:inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border border-[#1e2d45] bg-[#0d1321] px-2.5 py-1.5 text-xs text-slate-300 hover:border-rose-500/40 hover:text-rose-300 transition-colors"
              >
                <LogOut className="h-3.5 w-3.5 shrink-0" />
                <span className="hidden 2xl:inline">Sign Out</span>
              </button>

              <button
                type="button"
                onClick={() => setMobileOpen((prev) => !prev)}
                className="xl:hidden inline-flex items-center justify-center rounded-lg border border-[#1e2d45] bg-[#0d1321] p-2 text-slate-300 hover:text-cyan-300"
                aria-label="Toggle navigation menu"
              >
                {mobileOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
              </button>
            </>
          ) : (
            <div className="flex items-center gap-2">
              <Link
                href="/login"
                className="whitespace-nowrap rounded-lg border border-[#1e2d45] bg-[#0d1321] px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/40"
              >
                Sign In
              </Link>
              <Link
                href="/signup"
                className="whitespace-nowrap rounded-lg bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 transition-colors"
              >
                Get Started
              </Link>
            </div>
          )}
        </div>
      </div>

      {hasToken && mobileOpen && (
        <div className="xl:hidden border-t border-[#1e2d45] bg-[#0d1321] px-4 py-3 space-y-2">
          {orgs.length > 0 && (
            <label className="flex items-center gap-2 rounded-lg border border-[#1e2d45] bg-[#080b11] px-3 py-2 text-xs text-slate-300">
              <Building2 className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
              <select
                aria-label="Active workspace mobile"
                value={activeOrgId}
                onChange={(e) => handleSwitchOrg(e.target.value)}
                className="w-full bg-transparent text-xs text-slate-200 focus:outline-none"
              >
                {orgs.map((o) => (
                  <option key={o.id} value={o.id} className="bg-[#080b11] text-slate-200">
                    {o.name} ({o.role || "OWNER"})
                  </option>
                ))}
              </select>
            </label>
          )}
          <Link
            href="/tasks/new"
            className="flex items-center justify-center gap-2 rounded-lg bg-cyan-500 px-3 py-2 text-xs font-semibold text-slate-950 mb-2"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New Engineering Task</span>
          </Link>
          <div className="grid grid-cols-2 gap-1.5">
            {NAV_ITEMS.map((item) => {
              const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
              const Icon = item.icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`flex items-center gap-2 rounded-lg px-3 py-2 text-xs font-medium ${
                    active
                      ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/30"
                      : "text-slate-300 hover:bg-[#080b11]"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </div>
          <div className="pt-2 mt-2 border-t border-[#1e2d45] flex items-center justify-between">
            <span className="text-xs text-slate-400 truncate">
              {user ? `${user.email} (${user.role})` : "Workspace active"}
            </span>
            <button
              type="button"
              onClick={handleLogout}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1 text-xs text-rose-300"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span>Sign Out</span>
            </button>
          </div>
        </div>
      )}
    </header>
  );
}

export default Navigation;
