import { ApiContractError, isRecord, requestJson, requestNoContent } from "../../../lib/api";
import type { LoginCredentials, LoginStatus, UserProfile } from "../types/auth";

const AUTH = "/api/v1/auth";

export const recoveryCodePattern = /^[A-Z2-7]{4}(?:-[A-Z2-7]{4}){3}$/i;

function decodeRecoveryCodes(value: unknown): string[] {
  if (
    !Array.isArray(value) ||
    value.length !== 6 ||
    !value.every((code): code is string => typeof code === "string" && recoveryCodePattern.test(code))
  ) {
    throw new ApiContractError();
  }
  return value;
}

export function getMe(signal: AbortSignal): Promise<UserProfile> {
  return requestJson(`${AUTH}/me`, (value) => {
    if (
      !isRecord(value) ||
      typeof value.id !== "string" ||
      typeof value.email !== "string" ||
      typeof value.full_name !== "string"
    ) {
      throw new ApiContractError();
    }
    return { id: value.id, email: value.email, full_name: value.full_name, is_admin: value.is_admin === true };
  }, { signal });
}

export function login(credentials: LoginCredentials): Promise<LoginStatus> {
  return requestJson(`${AUTH}/login`, (value) => {
    if (
      !isRecord(value) ||
      (value.status !== "authenticated" && value.status !== "mfa_setup_required" && value.status !== "mfa_required")
    ) {
      throw new ApiContractError();
    }
    return value.status;
  }, { method: "POST", body: credentials });
}

export function setupMfa(signal: AbortSignal): Promise<string> {
  return requestJson(`${AUTH}/mfa/setup`, (value) => {
    if (
      !isRecord(value) ||
      typeof value.qr_code_base64 !== "string" ||
      !/^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/.test(value.qr_code_base64)
    ) {
      throw new ApiContractError();
    }
    return value.qr_code_base64;
  }, { method: "POST", signal });
}

export function verifyMfa(code: string, rememberBrowser: boolean): Promise<string[] | undefined> {
  return requestJson(`${AUTH}/mfa/verify`, (value) => {
    if (!isRecord(value) || value.status !== "authenticated") throw new ApiContractError();
    return value.recovery_codes === undefined ? undefined : decodeRecoveryCodes(value.recovery_codes);
  }, { method: "POST", body: { code, remember_browser: rememberBrowser } });
}

export function recoverMfa(code: string): Promise<void> {
  return requestJson(`${AUTH}/mfa/recover`, (value) => {
    if (!isRecord(value) || value.status !== "mfa_setup_required") throw new ApiContractError();
  }, { method: "POST", body: { code } });
}

export function regenerateRecoveryCodes(): Promise<string[]> {
  return requestJson(`${AUTH}/mfa/recovery-codes/regenerate`, (value) => {
    if (!isRecord(value)) throw new ApiContractError();
    return decodeRecoveryCodes(value.recovery_codes);
  }, { method: "POST" });
}

export function revokeTrustedBrowsers(): Promise<void> {
  return requestNoContent(`${AUTH}/trusted-browsers/revoke-all`);
}

export function logout(forgetBrowser: boolean): Promise<void> {
  return requestNoContent(`${AUTH}/logout`, { forget_browser: forgetBrowser });
}
