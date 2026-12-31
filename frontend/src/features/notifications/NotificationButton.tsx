import { BellIcon } from "@phosphor-icons/react";
import { useContext } from "react";
import { NotificationContext } from "./notificationContext";

export function NotificationButton({ compact = false }: { compact?: boolean }) {
  const notifications = useContext(NotificationContext);
  if (!notifications) return null;
  const count = notifications.unread;
  return <button type="button" aria-label="Notifications"
    aria-description={count === undefined ? "Nombre de notifications non lues indisponible" : `${count} non lues`}
    aria-haspopup="dialog" title="Notifications" onClick={notifications.open}
    className={compact ? "ui-icon-button notifications-chat-button" : "notifications-nav-button"}>
    <span className="notification-glyph">
      <BellIcon size={22} aria-hidden="true" />
      {count !== undefined && count > 0 && <span className="notification-badge" aria-hidden="true">
        {count > 99 ? "99+" : count}
      </span>}
    </span>
    {!compact && <span>Alertes</span>}
  </button>;
}
