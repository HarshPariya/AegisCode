"use client";

import React, { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { getToken } from "@/lib/api";

const PUBLIC_ROUTES = new Set(["/", "/login", "/signup"]);

export function AuthGuard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() || "/";
  const router = useRouter();
  const [authorized, setAuthorized] = useState<boolean>(() =>
    PUBLIC_ROUTES.has(pathname),
  );

  useEffect(() => {
    const token = getToken();
    if (pathname === "/") {
      setAuthorized(true);
      return;
    }

    if (pathname === "/login" || pathname === "/signup") {
      if (token) {
        router.replace("/dashboard");
      }
      setAuthorized(true);
      return;
    }

    if (!token) {
      setAuthorized(false);
      router.replace(`/login?redirect=${encodeURIComponent(pathname)}`);
    } else {
      setAuthorized(true);
    }
  }, [pathname, router]);

  if (pathname === "/login" || pathname === "/signup") {
    return <>{children}</>;
  }

  if (!authorized && pathname !== "/") {
    return (
      <div className="min-h-screen bg-[#080b11] flex items-center justify-center">
        <div className="flex flex-col items-center gap-3 text-slate-400">
          <div className="h-8 w-8 rounded-full border-2 border-cyan-500/30 border-t-cyan-400 animate-spin" />
          <span className="text-xs font-mono uppercase tracking-wider">Verifying session...</span>
        </div>
      </div>
    );
  }

  return <>{children}</>;
}

export default AuthGuard;
