import { ApiContractError, isRecord, requestJson } from "../../lib/api";

const root = "/api/v1/whatsapp/gowa/connections" as const;
export const connectionLabels = {
  connected: "Connecté",
  reconnecting: "Reconnexion en cours",
  disconnected: "Déconnecté",
  qr_required: "Code QR requis",
  verification_required: "Association à vérifier",
  mismatch: "Numéro différent du numéro attendu",
  unavailable: "État indisponible",
} as const;

export type ConnectionState = keyof typeof connectionLabels;
export type ConnectionAction = "reconnect" | "pair" | "verify" | "disconnect";
export type ConnectionAccount = { id: string; number: string; manageable: boolean };
type PairingQR = { src: string; expiresAt: number };
export type ConnectionStatus = {
  state: ConnectionState; connectedNumber: string | null; canReconnect: boolean; qr: PairingQR | null;
};
export type ConnectionSetup = { enabled: boolean; number: string | null };

function connectionAccount(value: unknown): ConnectionAccount {
  if (!isRecord(value) || typeof value.id !== "string" || typeof value.number !== "string"
    || typeof value.manageable !== "boolean") throw new ApiContractError();
  return { id: value.id, number: value.number, manageable: value.manageable };
}

function connectionStatus(value: unknown): ConnectionStatus {
  if (!isRecord(value) || typeof value.state !== "string"
    || !Object.hasOwn(connectionLabels, value.state)
    || typeof value.can_reconnect !== "boolean"
    || (value.connected_number !== null && typeof value.connected_number !== "string")) {
    throw new ApiContractError();
  }
  let qr = null;
  if (value.qr != null) {
    if (!isRecord(value.qr) || typeof value.qr.png !== "string"
      || value.qr.png.length > 175_000 || !/^iVBORw0KGg[o-r][A-Za-z0-9+/]*={0,2}$/.test(value.qr.png)
      || typeof value.qr.expires_at !== "string") throw new ApiContractError();
    const expiresAt = Date.parse(value.qr.expires_at);
    if (!Number.isFinite(expiresAt)) throw new ApiContractError();
    qr = { src: `data:image/png;base64,${value.qr.png}`, expiresAt };
  }
  return {
    state: value.state as ConnectionState, connectedNumber: value.connected_number,
    canReconnect: value.can_reconnect, qr,
  };
}

export function listConnections(signal?: AbortSignal) {
  return requestJson(root, (value): ConnectionAccount[] => {
    if (!Array.isArray(value)) throw new ApiContractError();
    return value.map(connectionAccount);
  }, { signal });
}

export function readConnectionSetup(signal?: AbortSignal) {
  return requestJson(`${root}/setup`, (value): ConnectionSetup => {
    if (!isRecord(value) || typeof value.enabled !== "boolean"
      || (value.number !== null && typeof value.number !== "string")) throw new ApiContractError();
    return { enabled: value.enabled, number: value.number };
  }, { signal });
}

export function startConnectionSetup(signal: AbortSignal) {
  return requestJson(`${root}/setup`, (value) => {
    if (!isRecord(value)) throw new ApiContractError();
    return { account: connectionAccount(value.account), status: connectionStatus(value.connection) };
  }, { method: "POST", signal });
}

export function readConnection(id: string, signal?: AbortSignal) {
  return requestJson(`${root}/${encodeURIComponent(id)}`, connectionStatus, { signal });
}

export function changeConnection(id: string, action: ConnectionAction, signal?: AbortSignal) {
  return requestJson(`${root}/${encodeURIComponent(id)}/${action}`, connectionStatus, {
    method: "POST", body: { confirm: action === "disconnect" }, signal,
  });
}
