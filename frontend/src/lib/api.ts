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
  method?: "GET" | "POST";
  body?: object;
  signal?: AbortSignal;
};

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function apiRequest(path: `/api/v1/${string}`, options: ApiOptions): Promise<Response> {
  const { method = "GET", body, signal } = options;
  // FastAPI validates the browser-generated Origin on POST. Never forge it or send cookies off-origin.
  const response = await fetch(path, {
    method,
    mode: "same-origin",
    credentials: "same-origin",
    redirect: "error",
    cache: "no-store",
    headers: {
      Accept: "application/json",
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });

  if (!response.ok) {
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
  decode: (value: unknown) => T,
  options: ApiOptions = {},
): Promise<T> {
  const response = await apiRequest(path, options);
  const value: unknown = await response.json().catch(() => { throw new ApiContractError(); });
  return decode(value);
}

export async function requestNoContent(path: `/api/v1/${string}`, body?: object): Promise<void> {
  const response = await apiRequest(path, { method: "POST", body });
  if (response.status !== 204) throw new ApiContractError();
}
