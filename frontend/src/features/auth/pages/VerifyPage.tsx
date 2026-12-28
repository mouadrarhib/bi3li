import { ShieldCheckIcon } from "@phosphor-icons/react";
import { Checkbox } from "../../../components/ui/Checkbox";
import { OTPInput } from "../../../components/ui/OTPInput";
import { AuthForm } from "../components/AuthForm";
import { AuthLink } from "../components/AuthLink";
import { AuthScreen, BackToLogin } from "../components/AuthScreen";
import { useAuth } from "../hooks/authContext";

export function VerifyPage() {
  const { state, verify } = useAuth();
  return (
    <AuthScreen
      icon={ShieldCheckIcon}
      title="Verify it’s you"
      description="Enter the six-digit code shown in your authenticator app."
    >
      <AuthForm
        action="Verify code"
        onSubmit={(data) => verify(String(data.get("code") ?? ""), data.has("rememberBrowser"))}
        validate={(data) => /^[0-9]{6}$/.test(String(data.get("code") ?? ""))
          ? {}
          : { code: "Enter all six digits." }}
      >
        {(errors) => (
          <>
            <OTPInput label="Verification code" name="code" error={errors.code} />
            <Checkbox
              name="rememberBrowser"
              label="Remember this browser"
              hint="Only choose this on a device you trust."
            />
          </>
        )}
      </AuthForm>
      <div className="auth-help">
        {state.status === "mfa" && state.canRecover && (
          <AuthLink className="auth-inline-link" to="/auth/recovery">Use a recovery code</AuthLink>
        )}
        <BackToLogin />
      </div>
    </AuthScreen>
  );
}
