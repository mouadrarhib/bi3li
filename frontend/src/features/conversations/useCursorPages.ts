import { useCallback, useEffect, useRef, useState } from "react";
import type { Page } from "./api";

export type LoadedPage<T, Context> = Page<T> & { context?: Context };
type Snapshot<T, Context> = LoadedPage<T, Context> & { depth: number };
type View<T, Context> = {
  scope: string; snapshot: Snapshot<T, Context> | null; loadingMore: boolean; error: unknown;
};

function unique<T extends { id: string }>(items: T[]): T[] {
  const seen = new Set<string>();
  return items.filter(({ id }) => {
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

export function useCursorPages<T extends { id: string }, Context = never>(
  scope: string,
  load: (cursor: string | null, signal: AbortSignal) => Promise<LoadedPage<T, Context>>,
  onError: (error: unknown) => void,
  onItems?: (items: T[]) => void,
  initialDepth = 1,
  enabled = true,
) {
  const [view, setView] = useState<View<T, Context>>();
  const actions = useRef<{ refresh: () => void; more: () => void } | null>(null);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    let snapshot: Snapshot<T, Context> | null = null;
    let busy = false;
    let refreshPending = false;

    async function refresh() {
      if (busy) {
        refreshPending = true;
        return;
      }
      busy = true;
      try {
        const first = await load(null, signal);
        let next = first.next;
        let depth = 1;
        const items = [...first.items];
        const previousDepth = snapshot?.depth ?? initialDepth;
        while (next && depth < previousDepth && !signal.aborted) {
          const older = await load(next, signal);
          items.push(...older.items);
          next = older.next;
          depth += 1;
        }
        publish({ items: unique(items), next, depth, context: first.context });
      } catch (error) {
        fail(error);
      } finally {
        finish();
      }
    }

    async function more() {
      if (busy || !snapshot?.next) return;
      busy = true;
      setView({ scope, snapshot, loadingMore: true, error: undefined });
      try {
        const page = await load(snapshot.next, signal);
        publish({
          ...snapshot, items: unique([...snapshot.items, ...page.items]),
          depth: snapshot.depth + 1, next: page.next,
        });
      } catch (error) {
        fail(error);
      } finally {
        finish();
      }
    }

    function publish(result: Snapshot<T, Context>) {
      if (signal.aborted) return;
      snapshot = result;
      onItems?.(result.items);
      setView({ scope, snapshot, loadingMore: false, error: undefined });
    }

    function fail(error: unknown) {
      if (signal.aborted) return;
      onError(error);
      setView({ scope, snapshot, loadingMore: false, error });
    }

    function finish() {
      busy = false;
      if (refreshPending && !signal.aborted) {
        refreshPending = false;
        void refresh();
      }
    }

    actions.current = { refresh: () => void refresh(), more: () => void more() };
    void refresh();
    return () => {
      controller.abort();
      actions.current = null;
    };
  }, [enabled, initialDepth, load, onError, onItems, scope]);

  const refresh = useCallback(() => actions.current?.refresh(), []);
  const more = useCallback(() => actions.current?.more(), []);
  const current = view?.scope === scope ? view : undefined;
  return { ...current, refresh, more };
}
