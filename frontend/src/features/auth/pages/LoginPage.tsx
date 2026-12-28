import { EnvelopeSimpleIcon, LockKeyIcon, SignInIcon } from "@phosphor-icons/react";
import { useNavigate, useSearchParams } from "react-router";
import { Alert } from "../../../components/ui/Feedback";
import { Input, PasswordInput } from "../../../components/ui/Input";
import { AuthForm } from "../components/AuthForm";
import { AuthLink } from "../components/AuthLink";
import { AuthScreen } from "../components/AuthScreen";
import { useAuth } from "../hooks/authContext";

export function LoginPage() {
  const { signIn, state } = useAuth();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const recovering = params.get("intent") === "recovery";

  async function submit(data: FormData) {
    const status = await signIn({
      email: String(data.get("email") ?? "").trim(),
      password: String(data.get("password") ?? ""),
    });
    if (status === "mfa_setup_required") void navigate("/auth/setup", { replace: true });
    if (status === "mfa_required") {
      void navigate(recovering ? "/auth/recovery" : "/auth/verify", { replace: true });
    }
  }

  return (
    <AuthScreen
      icon={SignInIcon}
      title="Sign in to Bi3Li"
      description="Enter your email and password to access your workspace."
    >
      {state.status === "anonymous" && state.notice && <Alert>{state.notice}</Alert>}
      {recovering && (
        <Alert title="Using a recovery code?">
          Sign in with your email and password first. If this browser is remembered, use a private window.
        </Alert>
      )}
      <AuthForm action="Sign in" onSubmit={submit} validate={(data) => {
        const errors: Record<string, string> = {};
        const email = String(data.get("email") ?? "").trim();
        if (!email) errors.email = "Enter your email address.";
        else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
          errors.email = "Enter a valid email address.";
        }
        const password = String(data.get("password") ?? "");
        if (!password) errors.password = "Enter your password.";
        else if ([...password].length > 128) errors.password = "Use 128 characters or fewer.";
        return errors;
      }}>
        {(errors) => (
          <>
            <Input
              label="Email address"
              name="email"
              type="email"
              dir="ltr"
              autoComplete="username"
              spellCheck={false}
              placeholder="you@example.com"
              leading={<EnvelopeSimpleIcon />}
              error={errors.email}
              required
            />
            <PasswordInput
              label="Password"
              name="password"
              autoComplete="current-password"
              placeholder="Enter your password"
              leading={<LockKeyIcon />}
              error={errors.password}
              required
            />
          </>
        )}
      </AuthForm>
      <div className="auth-help">
        <p>Can’t use your authenticator?</p>
        {recovering
          ? <AuthLink className="auth-inline-link" to="/auth/login" replace>Back to sign in</AuthLink>
          : <AuthLink className="auth-inline-link" to="/auth/login?intent=recovery">Use a recovery code</AuthLink>}
      </div>
    </AuthScreen>
  );
}
