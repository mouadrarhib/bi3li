import { ArrowRightIcon, BellIcon, CheckCircleIcon, WarningCircleIcon } from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Spinner } from "../../components/ui/Spinner";
import { ApiError } from "../../lib/api";
import { useCursorPages } from "../conversations/useCursorPages";
import { LibraryDialog } from "../resources/LibraryDialog";
import { loadNotifications, markAllNotifications, markNotification, notificationLabels, type NotificationItem } from "./api";
import { DevicePushPreferences } from "./DevicePushPreferences";

const dateTime = new Intl.DateTimeFormat("fr-MA", {
  dateStyle: "medium", timeStyle: "short", timeZone: "Africa/Casablanca",
});
const number = new Intl.NumberFormat("fr-MA");
const callLabels = {
  allowed: "Appel autorisé",
  refused: "Rappel bloqué · Autorisation refusée",
  unknown: "Rappel bloqué · Autorisation non renseignée",
};

function NotificationRow({ item, busy, toggle, close }: {
  item: NotificationItem; busy: boolean; toggle: () => void; close: () => void;
}) {
  const search = new URLSearchParams({ action: item.control, record: item.recordId });
  const blocked = item.callStatus !== null && item.callStatus !== "allowed";
  return <li className="notification-row" data-unread={!item.read}>
    <div className="notification-details">
      <span className="notification-kind"><BellIcon size={16} aria-hidden="true" />
        {notificationLabels[item.kind]}{!item.read && <span className="notification-unread-label">Non lue</span>}
      </span>
      {item.title && <strong dir="auto">{item.title}</strong>}
      <p><bdi>{item.customer}</bdi> · <bdi>{item.account}</bdi></p>
      <p>{item.dueAt ? "Échéance · " : ""}<time dateTime={item.dueAt ?? item.publishedAt}>
        {dateTime.format(new Date(item.dueAt ?? item.publishedAt))}
      </time></p>
      {item.callStatus && <span className="notification-call" data-blocked={blocked}>
        {blocked && <WarningCircleIcon size={16} aria-hidden="true" />}{callLabels[item.callStatus]}
      </span>}
      {item.state === "inactive" && <p>Action clôturée ou modifiée</p>}
      {item.state === "checking" && <p>Vérification de l’action en cours</p>}
    </div>
    <div className="notification-row-actions">
      <Link to={`/conversations/${item.conversation}?${search}`} state={{ notification: item.id }}
        onClick={(event) => { if (!event.metaKey && !event.altKey && !event.ctrlKey && !event.shiftKey) close(); }}
        aria-label={`Ouvrir : ${item.title ?? notificationLabels[item.kind]}, ${item.customer}`}>
        Ouvrir <ArrowRightIcon size={16} aria-hidden="true" />
      </Link>
      <Button variant="quiet" disabled={busy} onClick={toggle}>
        {item.read ? "Marquer non lue" : "Marquer lue"}
      </Button>
    </div>
  </li>;
}

export function NotificationCenter({ connected, revision, invalidate, close, onExpired }: {
  connected: boolean; revision: number; invalidate: () => void; close: () => void; onExpired: () => void;
}) {
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [busy, setBusy] = useState(false);
  const [mutationError, setMutationError] = useState(false);
  const request = useRef<AbortController | null>(null);
  const load = useCallback((cursor: string | null, signal: AbortSignal) =>
    loadNotifications(unreadOnly, cursor, signal), [unreadOnly]);
  const onError = useCallback((error: unknown) => {
    if (error instanceof ApiError && error.status === 401) onExpired();
  }, [onExpired]);
  const list = useCursorPages(String(unreadOnly), load, onError);
  const { refresh } = list;
  const lastRevision = useRef(revision);
  useEffect(() => {
    if (lastRevision.current !== revision) refresh();
    lastRevision.current = revision;
  }, [refresh, revision]);
  useEffect(() => () => request.current?.abort(), []);

  async function mutate(action: (signal: AbortSignal) => Promise<void>) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setMutationError(false);
    try {
      await action(controller.signal);
      if (!controller.signal.aborted) invalidate();
    } catch (error) {
      if (!controller.signal.aborted) {
        onError(error);
        setMutationError(true);
      }
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        setBusy(false);
      }
    }
  }

  const count = list.snapshot?.context?.unread;
  return <LibraryDialog title="Notifications" close={close} closeLabel="Fermer les notifications"
    lang="fr" className="notifications-dialog" busy={busy}>
    <div className="notification-toolbar">
      <p aria-live="polite">{count === undefined ? "— non lues" : `${number.format(count)} non lue${count === 1 ? "" : "s"}`}</p>
      <Button variant="quiet" disabled={busy || !count} onClick={() => void mutate(markAllNotifications)}>
        <CheckCircleIcon size={18} aria-hidden="true" /> Tout marquer comme lu
      </Button>
      <div className="notification-filters" aria-label="Filtrer les notifications" role="group">
        <Button variant="quiet" aria-pressed={!unreadOnly} onClick={() => setUnreadOnly(false)}>Toutes</Button>
        <Button variant="quiet" aria-pressed={unreadOnly} onClick={() => setUnreadOnly(true)}>Non lues</Button>
      </div>
    </div>
    <div className="library-dialog-body notification-body">
      <DevicePushPreferences />
      {!connected && <p className="notification-meta" role="status">Reconnexion en cours…</p>}
      {mutationError && <Alert tone="error">Impossible de modifier l’état de lecture. Réessayez.</Alert>}
      {list.error ? <Alert tone="error">
        {list.snapshot ? "Les notifications affichées peuvent être périmées." : "Impossible de charger les notifications."}
        <Button variant="quiet" onClick={refresh}>Réessayer</Button>
      </Alert> : !list.snapshot && <p className="notification-meta" role="status"><Spinner /> Chargement des notifications…</p>}
      {list.snapshot && <>
        {!list.snapshot.items.length && !list.error && <p className="notification-empty">
          {unreadOnly ? "Aucune notification non lue." : "Aucune notification pour le moment."}
        </p>}
        <ul className="notification-list">
          {list.snapshot.items.map((item) => <NotificationRow key={item.id} item={item} busy={busy} close={close}
            toggle={() => void mutate((signal) => markNotification(item.id, !item.read, signal))} />)}
        </ul>
        {list.snapshot.next && <Button variant="secondary" loading={list.loadingMore} loadingLabel="Chargement…"
          onClick={list.more}>Afficher plus de notifications</Button>}
      </>}
    </div>
  </LibraryDialog>;
}
