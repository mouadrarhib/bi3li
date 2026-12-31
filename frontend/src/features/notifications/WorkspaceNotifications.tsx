import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useWorkspaceRealtime } from "../../components/workspace/realtimeContext";
import { useAuth } from "../auth/hooks/authContext";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { loadUnread } from "./api";
import { NotificationCenter } from "./NotificationCenter";
import { NotificationContext } from "./notificationContext";
import "./notifications.css";

export function WorkspaceNotifications({ children }: { children: ReactNode }) {
  const { expireSession } = useAuth();
  const [open, setOpen] = useState(false);
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const connected = useWorkspaceRealtime((changes) => {
    if (!changes || changes.notifications) refresh();
  });
  const count = useLibraryQuery(loadUnread, expireSession, true, String(revision));
  useEffect(() => {
    const visible = () => { if (document.visibilityState === "visible") refresh(); };
    document.addEventListener("visibilitychange", visible);
    return () => document.removeEventListener("visibilitychange", visible);
  }, [refresh]);
  const context = useMemo(() => ({ unread: count.data, open: () => setOpen(true) }), [count.data]);
  return <NotificationContext value={context}>
    {children}
    {open && <NotificationCenter connected={connected} revision={revision} invalidate={refresh}
      close={() => setOpen(false)} onExpired={expireSession} />}
  </NotificationContext>;
}
