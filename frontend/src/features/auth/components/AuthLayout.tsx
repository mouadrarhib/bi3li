import { useCallback, useEffect } from "react";
import { LockKeyIcon } from "@phosphor-icons/react";
import { Outlet, useBlocker, useLocation, type BlockerFunction } from "react-router";
import { useAuth } from "../hooks/authContext";
import { AuthLink } from "./AuthLink";
import "./auth.css";

export function AuthLayout() {
  const { pathname, search } = useLocation();
  const { isSubmitting, leaveMfa } = useAuth();
  // Keep the current form during Back/Forward without blocking redirects from the auth result.
  const blockHistory = useCallback<BlockerFunction>(
    ({ historyAction }) => historyAction === "POP" && isSubmitting(),
    [isSubmitting],
  );
  const blocker = useBlocker(blockHistory);

  useEffect(() => {
    if (blocker.state === "blocked") blocker.reset();
  }, [blocker]);

  return (
    <div className="auth-layout">
      <header className="auth-topbar auth-frame">
        <AuthLink className="auth-logo" to="/" aria-label="Bi3Li home" onClick={leaveMfa}>
          <span className="auth-logo-mark" aria-hidden="true"><span /></span>
          <span>Bi3Li</span>
        </AuthLink>
        <span className="auth-access-label"><LockKeyIcon aria-hidden="true" /> Account access</span>
      </header>
      <div className="auth-stage auth-frame">
        <aside className="auth-brand-panel" aria-label="About Bi3Li">
          <div className="auth-brand-copy">
            <span className="auth-brand-line" aria-hidden="true" />
            <h2>Your business.<br /><span>Your space.</span></h2>
            <p>A workspace for Moroccan merchants.</p>
          </div>
          <p className="auth-brand-caption"><LockKeyIcon aria-hidden="true" /> Bi3Li account access</p>
        </aside>
        <main className="auth-main" key={`${pathname}${search}`}>
          <Outlet />
        </main>
      </div>
      <footer className="auth-footer auth-frame">
        <p>Bi3Li account security</p>
      </footer>
    </div>
  );
}
