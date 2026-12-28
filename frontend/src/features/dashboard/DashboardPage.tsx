import { useState } from "react";
import { ShieldCheckIcon } from "@phosphor-icons/react";
import { Button } from "../../components/ui/Button";
import { Checkbox } from "../../components/ui/Checkbox";
import { Alert, Card, Toast } from "../../components/ui/Feedback";
import { AuthScreen } from "../auth/components/AuthScreen";
import { useAuth } from "../auth/hooks/authContext";
import { useAuthAction } from "../auth/hooks/useAuthAction";
import "./dashboard.css";

export function DashboardPage() {
  const { state, regenerateCodes, revokeBrowsers, signOut } = useAuth();
  const { busy, error, run } = useAuthAction();
  const [forgetBrowser, setForgetBrowser] = useState(false);
  const [notice, setNotice] = useState<string>();

  if (state.status !== "authenticated") return null;

  function regenerate() {
    if (!window.confirm("Replace your recovery codes? Your old codes will stop working.")) return;
    void run(regenerateCodes);
  }

  function revoke() {
    if (!window.confirm("Revoke all trusted browsers for your account?")) return;
    void run(async () => {
      await revokeBrowsers();
      setNotice("All trusted browsers were revoked.");
    });
  }

  return (
    <AuthScreen
      icon={ShieldCheckIcon}
      title="Your workspace"
      description={`Signed in as ${state.user.full_name} (${state.user.email}).`}
    >
      {error && <Alert title="Couldn’t complete the action" tone="error">{error}</Alert>}
      <Card className="dashboard-security">
        <h2>Account security</h2>
        <p>These actions require a recent authenticator verification.</p>
        <Button variant="secondary" disabled={busy} onClick={regenerate}>Regenerate recovery codes</Button>
        <Button variant="secondary" disabled={busy} onClick={revoke}>Revoke trusted browsers</Button>
      </Card>
      <Checkbox
        label="Forget this browser on sign out"
        checked={forgetBrowser}
        disabled={busy}
        onChange={(event) => setForgetBrowser(event.currentTarget.checked)}
      />
      <Button disabled={busy} onClick={() => { void run(() => signOut(forgetBrowser)); }}>Sign out</Button>
      <span className="ui-visually-hidden" role="status">{busy ? "Working" : ""}</span>
      {notice && <Toast message={notice} onDismiss={() => setNotice(undefined)} />}
    </AuthScreen>
  );
}
