import { useState } from "react";
import { CopySimpleIcon, DownloadSimpleIcon, VaultIcon } from "@phosphor-icons/react";
import { Button } from "../../../components/ui/Button";
import { Alert, Card, Toast } from "../../../components/ui/Feedback";
import { AuthScreen } from "../components/AuthScreen";
import { useAuth } from "../hooks/authContext";

export function RecoveryCodesPage() {
  const [toast, setToast] = useState<{ message: string; tone: "success" | "error" }>();
  const { state, finishRecoveryCodes } = useAuth();
  const codes = state.status === "authenticated" ? state.recoveryCodes : undefined;
  if (!codes) return null;
  const text = codes.join("\n");

  async function copyCodes() {
    try {
      await navigator.clipboard.writeText(text);
      setToast({ message: "Recovery codes copied.", tone: "success" });
    } catch {
      setToast({ message: "Couldn’t copy. Select the codes to copy them manually.", tone: "error" });
    }
  }

  function downloadCodes() {
    const url = URL.createObjectURL(new Blob([`${text}\n`], { type: "text/plain;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "bi3li-recovery-codes.txt";
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return (
    <AuthScreen
      icon={VaultIcon}
      title="Save your recovery codes"
      description="If you lose access to your authenticator, you can use a recovery code once."
    >
      <Alert title="Keep these codes private" tone="notice">
        You won’t see this set again after leaving this screen.
      </Alert>
      <Card className="auth-code-card">
        <ul className="auth-code-list" aria-label="Recovery codes" dir="ltr">
          {codes.map((code) => <li key={code}><code>{code}</code></li>)}
        </ul>
        <div className="auth-code-actions">
          <Button variant="secondary" onClick={() => { void copyCodes(); }}>
            <CopySimpleIcon aria-hidden="true" /> Copy codes
          </Button>
          <Button variant="secondary" onClick={downloadCodes}>
            <DownloadSimpleIcon aria-hidden="true" /> Download
          </Button>
        </div>
      </Card>
      <Button onClick={finishRecoveryCodes}>Done</Button>
      {toast && <Toast {...toast} onDismiss={() => setToast(undefined)} />}
    </AuthScreen>
  );
}
