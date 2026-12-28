import { useEffect, useState } from "react";
import { ArrowRightIcon, QrCodeIcon } from "@phosphor-icons/react";
import { Button } from "../../../components/ui/Button";
import { Alert, Card } from "../../../components/ui/Feedback";
import { Spinner } from "../../../components/ui/Spinner";
import { authErrorMessage } from "../api/authErrors";
import { AuthScreen, BackToLogin } from "../components/AuthScreen";
import { useAuth } from "../hooks/authContext";

type QrState =
  | { status: "loading" }
  | { status: "ready"; base64: string }
  | { status: "failed"; message: string };

export function SetupPage() {
  const { loadSetupQr, handleMfaError, continueToVerification } = useAuth();
  const [qr, setQr] = useState<QrState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    void loadSetupQr().then((base64) => {
      if (active) setQr({ status: "ready", base64 });
    }, (error: unknown) => {
      if (!active) return;
      handleMfaError(error);
      setQr({ status: "failed", message: authErrorMessage(error) });
    });
    return () => { active = false; };
  }, [attempt, handleMfaError, loadSetupQr]);

  function retry() {
    setQr({ status: "loading" });
    setAttempt((count) => count + 1);
  }

  return (
    <AuthScreen
      icon={QrCodeIcon}
      title="Set up your authenticator"
      description="Add a second step to protect your Bi3Li account."
    >
      {qr.status === "failed" && <Alert tone="error">{qr.message}</Alert>}
      <Card className="auth-setup-card" aria-busy={qr.status === "loading"}>
        <div className="auth-qr-frame">
          {qr.status === "ready"
            ? <img
                src={`data:image/png;base64,${qr.base64}`}
                alt="Bi3Li authenticator enrollment QR code"
                className="auth-qr-image"
                width={112}
                height={112}
              />
            : qr.status === "loading"
              ? <><Spinner label="Loading QR code" /><span>Loading QR code</span></>
              : <><QrCodeIcon size={52} weight="thin" aria-hidden="true" /><span>QR unavailable</span></>}
        </div>
        <ol>
          <li>Open your authenticator app.</li>
          <li>Add an account and scan the Bi3Li QR code.</li>
          <li>Enter the six-digit code from the app on the next screen.</li>
        </ol>
      </Card>
      {qr.status === "failed" ? (
        <Button onClick={retry}>Try again</Button>
      ) : (
        <Button disabled={qr.status !== "ready"} onClick={continueToVerification}>
          Continue <ArrowRightIcon className="auth-direction-icon" aria-hidden="true" />
        </Button>
      )}
      <BackToLogin />
    </AuthScreen>
  );
}
