"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import Script from "next/script";
import { AlertTriangle } from "lucide-react";
import { api, setToken } from "@/lib/api";

declare global {
  interface Window {
    google?: {
      accounts: {
        id: {
          initialize: (cfg: {
            client_id: string;
            callback: (resp: { credential?: string }) => void;
            use_fedcm_for_prompt?: boolean;
          }) => void;
          renderButton: (el: HTMLElement, opts: Record<string, unknown>) => void;
        };
      };
    };
  }
}

interface GoogleSignInButtonProps {
  redirectTarget?: string;
  mode?: "signin" | "signup";
  onBusyChange?: (busy: boolean) => void;
  onError: (msg: string | null) => void;
}

export function GoogleSignInButton({
  redirectTarget = "/dashboard",
  mode = "signin",
  onBusyChange,
  onError,
}: GoogleSignInButtonProps) {
  const router = useRouter();
  const buildClientId = process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID || "";
  const [googleClientId, setGoogleClientId] = useState("");
  const [googleEnabled, setGoogleEnabled] = useState<boolean>(false);
  const [configLoaded, setConfigLoaded] = useState<boolean>(false);
  const [configValid, setConfigValid] = useState<boolean>(false);
  const [configError, setConfigError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [rendered, setRendered] = useState(false);
  const [scriptFailed, setScriptFailed] = useState(false);

  useEffect(() => {
    router.prefetch(redirectTarget);
  }, [redirectTarget, router]);

  useEffect(() => {
    let active = true;
    api.auth
      .config()
      .then((cfg) => {
        if (!active) return;
        const enabled = Boolean(cfg.google_enabled);
        setGoogleEnabled(enabled);
        if (!enabled) {
          setGoogleClientId("");
        } else {
          setGoogleClientId(cfg.google_client_id || buildClientId || "");
        }
        setConfigValid(Boolean(cfg.google_client_valid));
        setConfigError(cfg.google_error);
        setConfigLoaded(true);
      })
      .catch(() => {
        if (!active) return;
        setGoogleEnabled(false);
        setConfigValid(false);
        setConfigLoaded(true);
      });
    return () => {
      active = false;
    };
  }, [buildClientId]);

  const handleGoogleCallback = useCallback(
    async (response: { credential?: string }) => {
      if (!response?.credential) return;
      onError(null);
      onBusyChange?.(true);
      try {
        const res = await api.auth.googleLogin({ credential: response.credential });
        setToken(res.access_token);
        router.replace(redirectTarget);
      } catch (err) {
        onError(err instanceof Error ? err.message : "Google authentication failed.");
        onBusyChange?.(false);
      }
    },
    [onBusyChange, onError, redirectTarget, router]
  );

  const renderGsiButton = useCallback(() => {
    if (!configValid || !googleClientId || !window.google?.accounts?.id || !containerRef.current) {
      return false;
    }
    const target = containerRef.current;
    const measuredWidth = Math.min(368, Math.max(220, Math.floor(target.clientWidth || 320)));
    target.innerHTML = "";
    window.google.accounts.id.initialize({
      client_id: googleClientId,
      callback: handleGoogleCallback,
    });
    window.google.accounts.id.renderButton(target, {
      theme: "filled_black",
      size: "large",
      width: measuredWidth,
      text: mode === "signup" ? "signup_with" : "continue_with",
      shape: "rectangular",
      logo_alignment: "left",
    });
    setRendered(true);
    return true;
  }, [configValid, googleClientId, handleGoogleCallback, mode]);

  useEffect(() => {
    if (!configValid || !googleClientId) return;
    if (renderGsiButton()) return;
    const poll = window.setInterval(() => {
      if (renderGsiButton()) {
        window.clearInterval(poll);
      }
    }, 100);
    const stopTimeout = window.setTimeout(() => window.clearInterval(poll), 5000);
    return () => {
      window.clearInterval(poll);
      window.clearTimeout(stopTimeout);
    };
  }, [configValid, googleClientId, renderGsiButton]);

  if (!configLoaded || !googleEnabled || !googleClientId) {
    return null;
  }

  return (
    <>
      {configValid && (
        <Script
          id="google-gsi-client"
          src="https://accounts.google.com/gsi/client"
          strategy="afterInteractive"
          onReady={() => {
            renderGsiButton();
          }}
          onLoad={() => {
            renderGsiButton();
          }}
          onError={() => setScriptFailed(true)}
        />
      )}

      <div className="space-y-3">
        <div className="relative flex items-center py-1">
          <div className="flex-grow border-t border-[#1e2d45]" />
          <span className="mx-3 text-[11px] font-mono uppercase text-slate-500">or</span>
          <div className="flex-grow border-t border-[#1e2d45]" />
        </div>

        {!configValid && configError ? (
          <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200">
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-400" />
            <div className="space-y-1">
              <p className="font-medium text-amber-100">Google OAuth Client Not Active</p>
              <p className="text-[11px] leading-relaxed text-amber-200/90">{configError}</p>
            </div>
          </div>
        ) : (
          <div className="relative w-full min-h-[42px] flex items-center justify-center">
            <div
              ref={containerRef}
              className="w-full flex justify-center overflow-hidden"
              aria-label="Continue with Google"
            />
            {!rendered && !scriptFailed && (
              <div className="pointer-events-none absolute inset-0 flex items-center justify-center rounded-lg border border-[#1e2d45] bg-[#080b11] text-xs font-medium text-slate-300">
                Loading Google Sign-In...
              </div>
            )}
          </div>
        )}

        {scriptFailed && (
          <p className="text-center text-[11px] text-amber-300">
            Google Sign-In could not load (`accounts.google.com`). Check network or browser tracker blocking.
          </p>
        )}
      </div>
    </>
  );
}
