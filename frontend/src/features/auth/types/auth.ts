export type UserProfile = { id: string; email: string; full_name: string; is_admin: boolean };
export type LoginCredentials = { email: string; password: string };
export type LoginStatus = "authenticated" | "mfa_setup_required" | "mfa_required";
export type MfaStep = "setup" | "verify";

export type AuthState =
  | { status: "checking" }
  | { status: "unavailable"; message: string }
  | { status: "anonymous"; notice?: string }
  | { status: "mfa"; step: MfaStep; canRecover: boolean }
  | { status: "authenticated"; user: UserProfile; recoveryCodes?: string[] };
