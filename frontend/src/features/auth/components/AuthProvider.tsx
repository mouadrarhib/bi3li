import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../../../lib/api";
import { clearSignedOutDevice } from "../../notifications/pwa";
import * as api from "../api/authApi";
import { AuthSubmissionInProgress, authErrorMessage } from "../api/authErrors";
import { AuthContext } from "../hooks/authContext";
import type { AuthState, LoginCredentials } from "../types/auth";

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "checking" });
  const [submitting, setSubmitting] = useState(false);
  const checkRequest = useRef<AbortController | null>(null);
  const setupRequest = useRef<{ controller: AbortController; promise: Promise<string> } | null>(null);
  const pendingCodes = useRef<string[] | undefined>(undefined);
  const submissionInFlight = useRef(false);
  const isSubmitting = useCallback(() => submissionInFlight.current, []);

  const clearSetup = useCallback(() => {
    setupRequest.current?.controller.abort();
    setupRequest.current = null;
  }, []);

  const resetSession = useCallback((notice?: string) => {
    checkRequest.current?.abort();
    pendingCodes.current = undefined;
    clearSetup();
    setState({ status: "anonymous", notice });
  }, [clearSetup]);

  const expireSession = useCallback(() => {
    resetSession("Your session has expired. Sign in again.");
  }, [resetSession]);

  const checkSession = useCallback(async ({
    background = false,
    afterSignIn = false,
  }: { background?: boolean; afterSignIn?: boolean } = {}) => {
    checkRequest.current?.abort();
    const controller = new AbortController();
    checkRequest.current = controller;

    try {
      const user = await api.getMe(controller.signal);
      if (controller.signal.aborted) return;
      const codes = pendingCodes.current;
      pendingCodes.current = undefined;
      setState((current) => ({
        status: "authenticated",
        user,
        recoveryCodes: codes ?? (current.status === "authenticated" && current.user.id === user.id
          ? current.recoveryCodes
          : undefined),
      }));
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) {
        pendingCodes.current = undefined;
        setState({
          status: "anonymous",
          notice: afterSignIn
            ? "Bi3Li couldn’t confirm your session. Check that cookies are enabled and sign in again."
            : background ? "Your session has expired. Sign in again." : undefined,
        });
      } else if (!background) {
        setState({ status: "unavailable", message: authErrorMessage(error) });
      }
    } finally {
      if (checkRequest.current === controller) checkRequest.current = null;
    }
  }, []);

  useEffect(() => {
    void checkSession();
    return () => {
      checkRequest.current?.abort();
      clearSetup();
    };
  }, [checkSession, clearSetup]);

  const authenticated = state.status === "authenticated";
  useEffect(() => {
    if (!authenticated) return;
    // /me refreshes the server's inactivity timer, so don't poll it in the background.
    function resume() {
      if (document.visibilityState === "visible" && !checkRequest.current) {
        void checkSession({ background: true });
      }
    }
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("focus", resume);
    return () => {
      document.removeEventListener("visibilitychange", resume);
      window.removeEventListener("focus", resume);
    };
  }, [authenticated, checkSession]);

  function retrySession() {
    setState({ status: "checking" });
    void checkSession();
  }

  async function confirmAuthentication(codes?: string[]) {
    clearSetup();
    pendingCodes.current = codes;
    setState({ status: "checking" });
    await checkSession({ afterSignIn: true });
  }

  async function submitOnce<T>(action: () => Promise<T>): Promise<T> {
    if (submissionInFlight.current) throw new AuthSubmissionInProgress();
    submissionInFlight.current = true;
    setSubmitting(true);
    try {
      return await action();
    } finally {
      submissionInFlight.current = false;
      setSubmitting(false);
    }
  }

  function signIn(credentials: LoginCredentials) {
    return submitOnce(async () => {
      const status = await api.login(credentials);
      if (status === "authenticated") {
        await confirmAuthentication();
      } else {
        clearSetup();
        pendingCodes.current = undefined;
        setState({
          status: "mfa",
          step: status === "mfa_setup_required" ? "setup" : "verify",
          canRecover: status === "mfa_required",
        });
      }
      return status;
    });
  }

  function leaveMfa() {
    clearSetup();
    setState((current) => current.status === "mfa" ? { status: "anonymous" } : current);
  }

  function continueToVerification() {
    clearSetup();
    setState((current) => current.status === "mfa" ? { ...current, step: "verify" } : current);
  }

  const loadSetupQr = useCallback(() => {
    if (!setupRequest.current) {
      const controller = new AbortController();
      const promise = api.setupMfa(controller.signal);
      setupRequest.current = { controller, promise };
      void promise.catch(() => {
        if (setupRequest.current?.controller === controller) setupRequest.current = null;
      });
    }
    return setupRequest.current.promise;
  }, []);

  const handleMfaError = useCallback((error: unknown) => {
    if (!(error instanceof ApiError)) return;
    if (error.detail === "Invalid login challenge" || error.detail === "Verification attempt limit reached") {
      resetSession(authErrorMessage(error));
    } else if (error.detail === "MFA setup required" || error.detail === "MFA is already enabled") {
      clearSetup();
      const step = error.detail === "MFA setup required" ? "setup" : "verify";
      setState({ status: "mfa", step, canRecover: step === "verify" });
    }
  }, [clearSetup, resetSession]);

  function verify(code: string, rememberBrowser: boolean) {
    return submitOnce(async () => {
      const codes = await api.verifyMfa(code, rememberBrowser).catch((error: unknown) => {
        handleMfaError(error);
        throw error;
      });
      await confirmAuthentication(codes);
    });
  }

  function recover(code: string) {
    return submitOnce(async () => {
      await api.recoverMfa(code).catch((error: unknown) => {
        handleMfaError(error);
        throw error;
      });
      clearSetup();
      setState({ status: "mfa", step: "setup", canRecover: false });
    });
  }

  function finishRecoveryCodes() {
    setState((current) => current.status === "authenticated"
      ? { ...current, recoveryCodes: undefined }
      : current);
  }

  async function protectedRequest<T>(action: () => Promise<T>): Promise<T> {
    try {
      return await action();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) resetSession(authErrorMessage(error));
      throw error;
    }
  }

  async function regenerateCodes() {
    if (state.status !== "authenticated") return;
    const userId = state.user.id;
    const codes = await protectedRequest(api.regenerateRecoveryCodes);
    setState((current) => current.status === "authenticated" && current.user.id === userId
      ? { ...current, recoveryCodes: codes }
      : current);
  }

  async function revokeBrowsers() {
    await protectedRequest(api.revokeTrustedBrowsers);
  }

  async function signOut(forgetBrowser: boolean) {
    await protectedRequest(() => api.logout(forgetBrowser));
    resetSession();
    void clearSignedOutDevice().catch(() => undefined);
  }

  return (
    <AuthContext.Provider value={{
      state, submitting, isSubmitting, retrySession, expireSession, signIn, leaveMfa, continueToVerification, loadSetupQr,
      handleMfaError, verify, recover, finishRecoveryCodes, regenerateCodes, revokeBrowsers, signOut,
    }}>
      {children}
    </AuthContext.Provider>
  );
}
