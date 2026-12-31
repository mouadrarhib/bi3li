import { useCallback, useMemo, useState } from "react";
import { Outlet } from "react-router";
import { WorkspaceRealtimeContext, type WorkspaceRealtimeListener } from "../../components/workspace/realtimeContext";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { WorkspaceNotifications } from "../notifications/WorkspaceNotifications";
import { DraftContext, type WorkspaceDrafts } from "./draftContext";
import { OutboxContext, useOutbox } from "./useOutbox";
import { useRealtimeConnection } from "./useRealtime";

function SessionOutbox() {
  const { expireSession } = useAuth();
  const outbox = useOutbox((error) => {
    if (error instanceof ApiError && error.status === 401) expireSession();
  });
  const [drafts] = useState<WorkspaceDrafts>(() => new Map());
  const [listeners] = useState(() => new Set<WorkspaceRealtimeListener>());
  const subscribe = useCallback((listener: WorkspaceRealtimeListener) => {
    listeners.add(listener);
    return () => { listeners.delete(listener); };
  }, [listeners]);
  const connected = useRealtimeConnection(
    (changes) => listeners.forEach((listener) => listener.sync(changes)),
    expireSession,
    (update) => {
      outbox.receive(update);
      listeners.forEach((listener) => listener.delivery?.(update));
    },
    (id) => listeners.forEach((listener) => listener.inbound?.(id)),
  );
  const realtime = useMemo(() => ({ subscribe, connected }), [subscribe, connected]);
  return <OutboxContext value={outbox}>
    <DraftContext value={drafts}>
      <WorkspaceRealtimeContext value={realtime}>
        <WorkspaceNotifications><Outlet /></WorkspaceNotifications>
      </WorkspaceRealtimeContext>
    </DraftContext>
  </OutboxContext>;
}

export function WorkspaceOutbox() {
  const { state } = useAuth();
  return state.status === "authenticated" && !state.recoveryCodes
    ? <SessionOutbox key={state.user.id} />
    : <Outlet />;
}
