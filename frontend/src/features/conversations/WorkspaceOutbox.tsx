import { Outlet } from "react-router";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { OutboxContext, useOutbox } from "./useOutbox";

function SessionOutbox() {
  const { expireSession } = useAuth();
  const outbox = useOutbox((error) => {
    if (error instanceof ApiError && error.status === 401) expireSession();
  });
  return <OutboxContext value={outbox}><Outlet /></OutboxContext>;
}

export function WorkspaceOutbox() {
  const { state } = useAuth();
  return state.status === "authenticated"
    ? <SessionOutbox key={state.user.id} />
    : <Outlet />;
}
