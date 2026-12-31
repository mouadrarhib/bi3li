import { BooksIcon, ChatsCircleIcon, GearSixIcon, ListChecksIcon, ShieldCheckIcon } from "@phosphor-icons/react";
import { Link } from "react-router";
import { NotificationButton } from "../../features/notifications/NotificationButton";
import { useAuth } from "../../features/auth/hooks/authContext";
import { initials } from "../../lib/initials";
import "./workspace.css";

export function WorkspaceSidebar({ name, active }: { name: string; active: "inbox" | "resources" | "account" | "commercial" | "operations" | "administration" }) {
  const { state } = useAuth();
  const canAdminister = state.status === "authenticated" && state.user.is_admin;
  return (
    <aside className="workspace-sidebar">
      <Link className="auth-logo workspace-brand" to="/conversations" aria-label="Bi3Li conversations">
        <span className="auth-logo-mark" aria-hidden="true"><span /></span>
        <span>Bi3Li</span>
      </Link>
      <nav className="workspace-nav" aria-label="Workspace">
        <span className="workspace-nav-label" aria-hidden="true">Workspace</span>
        <Link to="/conversations" aria-current={active === "inbox" ? "page" : undefined}>
          <ChatsCircleIcon size={22} weight={active === "inbox" ? "duotone" : "regular"} aria-hidden="true" /><span>Inbox</span>
        </Link>
        <Link to="/pilotage" aria-current={active === "commercial" ? "page" : undefined}>
          <ListChecksIcon size={22} weight={active === "commercial" ? "duotone" : "regular"} aria-hidden="true" /><span>Pilotage</span>
        </Link>
        <Link to="/resources" aria-current={active === "resources" ? "page" : undefined}>
          <BooksIcon size={22} weight={active === "resources" ? "duotone" : "regular"} aria-hidden="true" /><span>Resources</span>
        </Link>
        <NotificationButton />
        <Link to="/dashboard" aria-current={active === "account" ? "page" : undefined}>
          <ShieldCheckIcon size={22} weight={active === "account" ? "duotone" : "regular"} aria-hidden="true" /><span>Account</span>
        </Link>
        {canAdminister && <Link to="/administration" aria-label="Administration"
          aria-current={active === "administration" || active === "operations" ? "page" : undefined}>
          <GearSixIcon size={22} aria-hidden="true" /><span>Admin</span>
        </Link>}
      </nav>
      <div className="workspace-sidebar-footer">
        <span className="workspace-user-mark" aria-hidden="true">{initials(name)}</span>
        <div className="workspace-identity">
          <span className="workspace-user" title={name} dir="auto">{name}</span>
          <span className="workspace-user-caption">Signed in</span>
        </div>
      </div>
    </aside>
  );
}
