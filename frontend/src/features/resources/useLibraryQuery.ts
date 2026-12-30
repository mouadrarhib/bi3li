import { useEffect, useState } from "react";
import { ApiError } from "../../lib/api";

export function libraryError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 401) return "Your session expired. Sign in again.";
    if (error.status === 403) return "This request was blocked. Reopen Bi3Li and try again.";
    if (error.status === 413) return "This file is too large.";
    if (error.status === 503) return "The library is temporarily unavailable. Try again.";
    if (error.detail) return error.detail;
  }
  return "Couldn’t complete the request. Check your connection and try again.";
}

type QueryState<T> = { data?: T; error?: string; loading: boolean };

export function useLibraryQuery<T>(
  load: (signal: AbortSignal) => Promise<T>, onExpired: () => void, enabled = true, refreshKey?: string,
) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<{
    load: typeof load; revision: number; refreshKey?: string; state: QueryState<T>;
  }>();

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    void load(signal).then((data) => {
      if (!signal.aborted) setResult({ load, revision, refreshKey, state: { data, loading: false } });
    }).catch((error: unknown) => {
      if (signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) onExpired();
      setResult({ load, revision, refreshKey, state: { loading: false, error: libraryError(error) } });
    });
    return () => controller.abort();
  }, [load, revision, onExpired, enabled, refreshKey]);

  const current: QueryState<T> = result?.load === load && result.refreshKey === refreshKey
    && (result.revision === revision || result.state.data !== undefined)
    ? result.state : { loading: true };
  return { ...current, reload: () => setRevision((value) => value + 1) };
}
