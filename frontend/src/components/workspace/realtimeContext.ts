import { createContext, useContext, useEffect, useEffectEvent } from "react";
import type { DeliveryUpdate } from "../../features/conversations/api";
import type { RealtimeChanges } from "../../features/conversations/useRealtime";

export type WorkspaceRealtimeListener = {
  sync: (changes: RealtimeChanges | null) => void;
  delivery?: (update: DeliveryUpdate) => void;
  inbound?: (id: string) => void;
};

export const WorkspaceRealtimeContext = createContext<{
  subscribe: (listener: WorkspaceRealtimeListener) => () => void;
  connected: boolean;
} | null>(null);

export function useWorkspaceRealtime(
  onSync: WorkspaceRealtimeListener["sync"],
  onDelivery?: WorkspaceRealtimeListener["delivery"],
  onInbound?: WorkspaceRealtimeListener["inbound"],
) {
  const context = useContext(WorkspaceRealtimeContext);
  if (!context) throw new Error("Workspace realtime is required.");
  const { subscribe, connected } = context;
  const sync = useEffectEvent(onSync);
  const delivery = useEffectEvent((update: DeliveryUpdate) => onDelivery?.(update));
  const inbound = useEffectEvent((id: string) => onInbound?.(id));
  useEffect(() => subscribe({
    sync: (changes) => sync(changes),
    delivery: (update) => delivery(update),
    inbound: (id) => inbound(id),
  }), [subscribe]);
  return connected;
}
