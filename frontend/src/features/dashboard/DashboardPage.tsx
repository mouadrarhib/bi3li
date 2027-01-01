import { useEffect, useRef, useState } from "react";
import { FingerprintIcon, KeyIcon, SignOutIcon } from "@phosphor-icons/react";
import { Button } from "../../components/ui/Button";
import { Checkbox } from "../../components/ui/Checkbox";
import { Alert, Card, Toast } from "../../components/ui/Feedback";
import { WorkspaceSidebar } from "../../components/workspace/WorkspaceSidebar";
import { initials } from "../../lib/initials";
import { useAuth } from "../auth/hooks/authContext";
import { useAuthAction } from "../auth/hooks/useAuthAction";
import { RecommendationFeedback } from "./RecommendationFeedback";
import { ReplyPreparationSettings } from "./ReplyPreparationSettings";
import { ReplyBatches } from "./ReplyBatches";
import { WhatsAppConnections } from "./WhatsAppConnections";
import "./dashboard.css";

const securityActions = {
  codes: {
    icon: KeyIcon,
    heading: "Recovery codes",
    description: "Use a recovery code if you lose access to your authenticator.",
    label: "Regenerate codes",
    confirmation: "Your current recovery codes will stop working. Save the new codes when they’re shown.",
  },
  browsers: {
    icon: FingerprintIcon,
    heading: "Trusted browsers",
    description: "Trusted browsers skip the authenticator prompt at sign-in.",
    label: "Revoke trust",
    confirmation: "All trusted browsers will need authenticator verification the next time they sign in.",
  },
} as const;
type SecurityAction = keyof typeof securityActions;

export function DashboardPage() {
  const { state, regenerateCodes, revokeBrowsers, signOut } = useAuth();
  const { busy, error, run } = useAuthAction();
  const [forgetBrowser, setForgetBrowser] = useState(false);
  const [notice, setNotice] = useState<string>();
  const [confirming, setConfirming] = useState<SecurityAction | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    if (confirming && dialog.current && !dialog.current.open) dialog.current.showModal();
  }, [confirming]);

  useEffect(() => {
    if (state.status === "authenticated" && window.location.hash === "#dashboard-whatsapp") {
      document.getElementById("dashboard-whatsapp")?.scrollIntoView();
    }
  }, [state.status]);

  if (state.status !== "authenticated") return null;
  const { user } = state;
  const confirmation = confirming ? securityActions[confirming] : null;

  function applySecurityAction(action: SecurityAction) {
    dialog.current?.close();
    void run(async () => {
      if (action === "codes") {
        await regenerateCodes();
      } else {
        await revokeBrowsers();
        setNotice("All trusted browsers were revoked.");
      }
    });
  }

  return (
    <div className="dashboard workspace-shell">
      <WorkspaceSidebar name={user.full_name} active="account" />
      <main className="dashboard-main">
        <div className="dashboard-content">
          <header className="dashboard-heading">
            <h1>Account settings</h1>
            <p>Manage your profile, sign-in security, and reply preferences.</p>
          </header>
          {error && <Alert title="Couldn’t complete the action" tone="error">{error}</Alert>}
          <div className="dashboard-grid">
            <section className="dashboard-section" aria-labelledby="dashboard-profile">
              <header className="dashboard-section-heading">
                <h2 id="dashboard-profile">Profile</h2>
                <p>Your identity in Bi3Li.</p>
              </header>
              <Card className="dashboard-card">
                <div className="dashboard-profile-body">
                  <span className="dashboard-avatar" aria-hidden="true">{initials(user.full_name)}</span>
                  <dl className="dashboard-profile-details">
                    <div><dt className="ui-visually-hidden">Full name</dt><dd className="dashboard-profile-name" dir="auto">{user.full_name}</dd></div>
                    <div><dt>Email address</dt><dd dir="auto">{user.email}</dd></div>
                  </dl>
                </div>
              </Card>
            </section>

            <WhatsAppConnections key={user.id} />

            <section className="dashboard-section" aria-labelledby="dashboard-security">
              <header className="dashboard-section-heading">
                <h2 id="dashboard-security">Sign-in security</h2>
                <p>These actions require recent authenticator verification.</p>
              </header>
              <Card className="dashboard-card">
                {(Object.keys(securityActions) as SecurityAction[]).map((action) => {
                  const { icon: Icon, heading, description, label } = securityActions[action];
                  return (
                    <div className="dashboard-setting" key={action}>
                      <span className="dashboard-setting-icon"><Icon size={21} aria-hidden="true" /></span>
                      <div className="dashboard-setting-copy">
                        <h3>{heading}</h3>
                        <p>{description}</p>
                      </div>
                      <Button variant="secondary" disabled={busy} onClick={() => setConfirming(action)}>{label}</Button>
                    </div>
                  );
                })}
              </Card>
            </section>

            <ReplyPreparationSettings />
            <ReplyBatches />

            <section className="dashboard-section" aria-labelledby="dashboard-session">
              <header className="dashboard-section-heading">
                <h2 id="dashboard-session">Current session</h2>
                <p>Manage your sign-in on this browser.</p>
              </header>
              <Card className="dashboard-card">
                <div className="dashboard-session-body">
                  <Checkbox
                    label="Forget this browser"
                    hint="Require authenticator verification next time you sign in here."
                    checked={forgetBrowser}
                    disabled={busy}
                    onChange={(event) => setForgetBrowser(event.currentTarget.checked)}
                  />
                  <Button variant="secondary" className="dashboard-sign-out" disabled={busy}
                    onClick={() => { void run(() => signOut(forgetBrowser)); }}>
                    <SignOutIcon size={18} aria-hidden="true" /> Sign out
                  </Button>
                </div>
              </Card>
            </section>
            <RecommendationFeedback key={user.id} />
          </div>
          <span className="ui-visually-hidden" role="status">{busy ? "Working" : ""}</span>
          {notice && <Toast message={notice} onDismiss={() => setNotice(undefined)} />}
        </div>
      </main>
      <dialog className="dashboard-dialog" ref={dialog} onClose={() => setConfirming(null)}
        aria-labelledby="dashboard-confirm-title" aria-describedby="dashboard-confirm-description">
        {confirmation && confirming && (
          <>
            <h2 id="dashboard-confirm-title">{confirmation.label}?</h2>
            <p id="dashboard-confirm-description">{confirmation.confirmation}</p>
            <div className="dashboard-dialog-actions">
              <Button variant="secondary" onClick={() => dialog.current?.close()}>Cancel</Button>
              <Button onClick={() => applySecurityAction(confirming)}>{confirmation.label}</Button>
            </div>
          </>
        )}
      </dialog>
    </div>
  );
}
