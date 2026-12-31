export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail?: string,
    readonly retryAfterSeconds?: number,
  ) {
    super(`API request failed (${status})`);
  }
}

export class ApiContractError extends Error {
  constructor() {
    super("Bi3Li returned an unexpected API response.");
  }
}

type ApiOptions = {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: object;
  signal?: AbortSignal;
  idempotencyKey?: string;
  acceptedStatus?: number;
};

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function apiRequest(path: `/api/v1/${string}`, options: ApiOptions): Promise<Response> {
  const { method = "GET", body, signal, idempotencyKey, acceptedStatus } = options;
  // FastAPI validates the browser-generated Origin on writes.
  const response = await fetch(path, {
    method,
    mode: "same-origin",
    credentials: "same-origin",
    redirect: "error",
    cache: "no-store",
    headers: {
      Accept: "application/json",
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      ...(idempotencyKey === undefined ? {} : { "Idempotency-Key": idempotencyKey }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });

  if (!response.ok && response.status !== acceptedStatus) {
    const payload: unknown = await response.json().catch(() => undefined);
    const detail = isRecord(payload) && typeof payload.detail === "string" ? payload.detail : undefined;
    const retryAfter = Number(response.headers.get("Retry-After"));
    throw new ApiError(response.status, detail, retryAfter > 0 && Number.isFinite(retryAfter)
      ? Math.ceil(retryAfter)
      : undefined);
  }
  return response;
}

export async function requestJson<T>(
  path: `/api/v1/${string}`,
  decode: (value: unknown, headers: Headers) => T,
  options: ApiOptions = {},
): Promise<T> {
  const response = await apiRequest(path, options);
  const value: unknown = await response.json().catch(() => { throw new ApiContractError(); });
  return decode(value, response.headers);
}

export async function requestNoContent(
  path: `/api/v1/${string}`, body?: object, signal?: AbortSignal, method: "POST" | "PATCH" | "PUT" | "DELETE" = "POST",
): Promise<void> {
  const response = await apiRequest(path, { method, body, signal });
  if (response.status !== 204) throw new ApiContractError();
}

export function uploadMultipart<T>(
  path: `/api/v1/${string}`, body: FormData, key: string | undefined, signal: AbortSignal,
  onProgress: (progress: number) => void, decode: (value: unknown) => T,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const abort = () => request.abort();
    const cleanup = () => signal.removeEventListener("abort", abort);
    if (signal.aborted) {
      reject(new DOMException("Upload cancelled", "AbortError"));
      return;
    }
    request.open("POST", path);
    request.responseType = "json";
    request.timeout = 180_000;
    request.setRequestHeader("Accept", "application/json");
    if (key !== undefined) request.setRequestHeader("Idempotency-Key", key);
    // The browser supplies the same-origin session cookie, Origin, and multipart boundary.
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(Math.min(1, event.loaded / event.total));
    };
    request.upload.onload = () => onProgress(1);
    request.onload = () => {
      const value: unknown = request.response;
      if (request.responseURL !== new URL(path, window.location.href).href) {
        reject(new ApiContractError());
      } else if ((request.status >= 200 && request.status < 300) || (key !== undefined && request.status === 502
        && isRecord(value) && value.status === "failed")) {
        try { resolve(decode(value)); } catch (error) { reject(error); }
      } else {
        const detail = isRecord(value) && typeof value.detail === "string" ? value.detail : undefined;
        reject(new ApiError(request.status, detail));
      }
    };
    request.onerror = request.ontimeout = () => reject(new TypeError("Upload connection interrupted"));
    request.onabort = () => reject(new DOMException("Upload cancelled", "AbortError"));
    request.onloadend = cleanup;
    signal.addEventListener("abort", abort, { once: true });
    try { request.send(body); } catch (error) { cleanup(); reject(error); }
  });
}
