import { ApiContractError, ApiError } from "../../../lib/api";

export class AuthSubmissionInProgress extends Error {}

export function authErrorMessage(error: unknown): string {
  if (error instanceof AuthSubmissionInProgress) return "Wait for the current authentication request to finish.";
  if (error instanceof ApiContractError) return error.message;
  if (error instanceof TypeError) return "Couldn’t reach Bi3Li. Check your connection and try again.";
  if (!(error instanceof ApiError)) return "Couldn’t complete the request. Try again.";

  if (error.detail === "Invalid credentials") return "The email or password is incorrect.";
  if (error.detail === "Invalid verification code") {
    return "That code is incorrect or was already used. Try a fresh code from your app.";
  }
  if (error.detail === "Invalid recovery code") return "That recovery code is invalid or already used.";
  if (error.detail === "Invalid login challenge") return "This sign-in has expired. Sign in again.";
  if (error.detail === "Verification attempt limit reached") {
    return "Too many attempts for this sign-in. Sign in again.";
  }
  if (error.detail === "Recent MFA required") {
    return "This action requires recent MFA. Sign out and forget this browser, then sign in and verify a fresh code.";
  }
  if (error.detail === "Untrusted request origin") {
    return "This site address isn’t allowed for sign-in. Open Bi3Li at its configured address.";
  }
  if (error.status === 429) {
    const seconds = error.retryAfterSeconds;
    return seconds === undefined
      ? "Too many attempts. Wait before trying again."
      : `Too many attempts. Try again in ${seconds} ${seconds === 1 ? "second" : "seconds"}.`;
  }
  if (error.status === 401) return "Your session has expired. Sign in again.";
  if (error.status === 422) return "Check the information you entered and try again.";
  if (error.detail === "MFA unavailable") return "The authenticator service is unavailable. Try again later.";
  if (error.status >= 500) return "Bi3Li is temporarily unavailable. Try again.";
  return "Couldn’t complete the request. Try again.";
}
