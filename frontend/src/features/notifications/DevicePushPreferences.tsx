import { useCallback, useRef, useState } from "react";
import { Button } from "../../components/ui/Button";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { clearDeviceNotifications, loadDevice, pushSupported, revokeDevice, saveDevice } from "./pwa";

export function DevicePushPreferences() {
  const { state, expireSession } = useAuth();
  const supported = pushSupported();
  const userId = state.status === "authenticated" ? state.user.id : undefined;
  const load = useCallback(async (signal: AbortSignal) => {
    const result = await loadDevice(signal);
    if (result.userId !== userId) throw new ApiError(401);
    return result;
  }, [userId]);
  const [revision, setRevision] = useState(0);
  const device = useLibraryQuery(load, expireSession, supported && Boolean(userId), String(revision));
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const data = device.data;
  const permission = supported ? Notification.permission : undefined;

  async function changePreference() {
    if (!data || pending.current) return;
    pending.current = true;
    setBusy(true);
    setFeedback("");
    let subscription = data.subscription;
    try {
      if (subscription && data.enabled) {
        await revokeDevice(subscription.endpoint, data.sessionId);
        // Server revocation is authoritative even if browser cleanup fails.
        await Promise.allSettled([subscription.unsubscribe(), clearDeviceNotifications(data.worker)]);
      } else if (data.key) {
        if (subscription) {
          // A browser can retain an endpoint after the server has revoked it or received a 410.
          if (await subscription.unsubscribe()) {
            setFeedback("L’abonnement a été réinitialisé. Appuyez à nouveau sur « Activer ».");
          } else {
            setFeedback("Impossible de réinitialiser l’abonnement. Réessayez.");
          }
          return;
        }
        const key = Uint8Array.from(atob(data.key.replace(/-/g, "+").replace(/_/g, "/")),
          (character) => character.charCodeAt(0));
        // Call subscribe directly from the tap so Safari can request permission.
        subscription = await data.worker.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
        await saveDevice(subscription, data.sessionId);
      }
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        expireSession();
      } else if (error instanceof ApiError && error.status === 409 && subscription) {
        const reset = await subscription.unsubscribe().catch(() => false);
        setFeedback(reset
          ? "L’abonnement a été réinitialisé. Appuyez à nouveau sur « Activer »."
          : "Impossible de réinitialiser l’abonnement. Réessayez.");
      } else if (Notification.permission === "denied") {
        setFeedback("Les notifications sont bloquées. Modifiez l’autorisation dans les réglages de votre appareil.");
      } else {
        setFeedback("Impossible de modifier les notifications sur cet appareil. Réessayez.");
      }
    } finally {
      pending.current = false;
      setBusy(false);
      setRevision((value) => value + 1);
    }
  }

  return <section className="notification-device" aria-label="Notifications sur cet appareil">
    <div>
      <h3>Notifications sur cet appareil</h3>
      <p role="status">{feedback || (
        !supported ? "Notifications indisponibles ici. Sur iPhone, ajoutez Bi3Li à l’écran d’accueil depuis Safari."
          : device.error ? "Impossible de vérifier les notifications sur cet appareil."
          : device.loading ? "Vérification en cours…"
          : permission === "denied" ? "Notifications bloquées dans les réglages de votre appareil."
          : !data?.key ? "Les notifications mobiles ne sont pas disponibles actuellement."
          : data.enabled ? "Activées pour cette session."
          : "Recevez les nouveaux messages et les alertes sans aperçu des données client."
      )}</p>
    </div>
    {supported && (device.error
      ? <Button variant="quiet" onClick={device.reload}>Réessayer</Button>
      : data && (data.enabled || (data.key && permission !== "denied"))
        ? <Button variant="secondary" loading={busy} loadingLabel="Enregistrement…" disabled={device.loading}
            onClick={() => void changePreference()}>{data.enabled ? "Désactiver" : "Activer"}</Button>
        : null)}
  </section>;
}
