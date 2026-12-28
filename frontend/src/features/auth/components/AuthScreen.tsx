import { useEffect, useRef, type ReactNode } from "react";
import type { Icon } from "@phosphor-icons/react";
import { ArrowLeftIcon } from "@phosphor-icons/react";
import { useAuth } from "../hooks/authContext";
import { AuthLink } from "./AuthLink";

export function AuthScreen({
  icon: Icon,
  title,
  description,
  children,
}: {
  icon: Icon;
  title: string;
  description: string;
  children: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);

  return (
    <div className="auth-screen">
      <header className="auth-heading">
        <span className="auth-heading-icon" aria-hidden="true"><Icon weight="duotone" /></span>
        <h1 ref={heading} id="auth-title" tabIndex={-1}>{title}</h1>
        <p>{description}</p>
      </header>
      {children}
    </div>
  );
}

export function BackToLogin() {
  const { leaveMfa } = useAuth();
  return (
    <AuthLink className="auth-inline-link" to="/auth/login" replace onClick={leaveMfa}>
      <ArrowLeftIcon className="auth-direction-icon" aria-hidden="true" /> Back to sign in
    </AuthLink>
  );
}
