import { createContext, useContext } from "react";
import type { AuthState, LoginCredentials, LoginStatus } from "../types/auth";

export type AuthContextValue = {
  state: AuthState;
  submitting: boolean;
  isSubmitting: () => boolean;
  retrySession: () => void;
  expireSession: () => void;
  signIn: (credentials: LoginCredentials) => Promise<LoginStatus>;
  leaveMfa: () => void;
  continueToVerification: () => void;
  loadSetupQr: () => Promise<string>;
  handleMfaError: (error: unknown) => void;
  verify: (code: string, rememberBrowser: boolean) => Promise<void>;
  recover: (code: string) => Promise<void>;
  finishRecoveryCodes: () => void;
  regenerateCodes: () => Promise<void>;
  revokeBrowsers: () => Promise<void>;
  signOut: (forgetBrowser: boolean) => Promise<void>;
};

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const auth = useContext(AuthContext);
  if (!auth) throw new Error("AuthProvider is required.");
  return auth;
}
