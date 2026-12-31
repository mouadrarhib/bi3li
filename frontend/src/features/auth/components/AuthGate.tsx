import type { ReactNode } from "react";
import { LockKeyIcon } from "@phosphor-icons/react";
import { Navigate } from "react-router";
import { Button } from "../../../components/ui/Button";
import { Alert } from "../../../components/ui/Feedback";
import { Spinner } from "../../../components/ui/Spinner";
import { useAuth } from "../hooks/authContext";
import { AuthScreen } from "./AuthScreen";

type Screen = "login" | "setup" | "verify" | "recovery" | "codes" | "dashboard" | "conversations" | "resources" | "commercial" | "operations" | "administration";

export function AuthGate({ screen, children }: { screen: Screen; children: ReactNode }) {
  const { state, retrySession } = useAuth();
  if (state.status === "checking") {
    return (
      <AuthScreen icon={LockKeyIcon} title="Checking your session" description="This may take a moment.">
        <Spinner label="Checking your session" />
      </AuthScreen>
    );
  }
  if (state.status === "unavailable") {
    return (
      <AuthScreen icon={LockKeyIcon} title="Couldn’t check your session" description="Try connecting again.">
        <Alert tone="error">{state.message}</Alert>
        <Button onClick={retrySession}>Try again</Button>
      </AuthScreen>
    );
  }
  if (state.status === "authenticated") {
    if (state.recoveryCodes) {
      return screen === "codes" ? children : <Navigate replace to="/auth/recovery-codes" />;
    }
    if (screen === "administration" || screen === "operations") {
      return state.user.is_admin ? children : <Navigate replace to="/conversations" />;
    }
    return screen === "dashboard" || screen === "conversations" || screen === "resources" || screen === "commercial"
      ? children : <Navigate replace to="/conversations" />;
  }
  if (screen === "login") return children;

  if (state.status === "mfa") {
    if (screen === state.step || (screen === "recovery" && state.canRecover)) return children;
    return <Navigate replace to={`/auth/${state.step}`} />;
  }
  return <Navigate replace to={screen === "recovery" ? "/auth/login?intent=recovery" : "/auth/login"} />;
}
