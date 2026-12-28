import { KeyIcon } from "@phosphor-icons/react";
import { Input } from "../../../components/ui/Input";
import { recoveryCodePattern } from "../api/authApi";
import { AuthForm } from "../components/AuthForm";
import { AuthScreen, BackToLogin } from "../components/AuthScreen";
import { useAuth } from "../hooks/authContext";

export function RecoveryPage() {
  const { recover } = useAuth();
  return (
    <AuthScreen
      icon={KeyIcon}
      title="Recover your account"
      description="Enter one of the recovery codes you saved when setting up your authenticator."
    >
      <AuthForm
        action="Continue"
        onSubmit={(data) => recover(String(data.get("recoveryCode") ?? "").trim())}
        validate={(data) => recoveryCodePattern.test(String(data.get("recoveryCode") ?? "").trim())
          ? {}
          : { recoveryCode: "Enter a recovery code in the format XXXX-XXXX-XXXX-XXXX." }}
      >
        {(errors) => (
          <Input
            name="recoveryCode"
            label="Recovery code"
            className="auth-recovery-field"
            dir="ltr"
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            placeholder="XXXX-XXXX-XXXX-XXXX"
            error={errors.recoveryCode}
            hint="Recovery codes can only be used once."
            leading={<KeyIcon />}
            required
          />
        )}
      </AuthForm>
      <BackToLogin />
    </AuthScreen>
  );
}
