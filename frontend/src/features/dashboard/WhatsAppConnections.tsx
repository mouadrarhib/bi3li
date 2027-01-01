import { useEffect, useId, useRef, useState } from "react";
import { WhatsappLogoIcon } from "@phosphor-icons/react";
import { Button } from "../../components/ui/Button";
import { Alert, Card } from "../../components/ui/Feedback";
import { ApiError } from "../../lib/api";
import {
  changeConnection, connectionLabels, listConnections, readConnection,
  type ConnectionAccount, type ConnectionAction, type ConnectionStatus,
} from "./whatsappConnectionApi";

function errorMessage(error: unknown) {
  if (error instanceof ApiError && error.status === 403) {
    return "Déconnectez-vous en oubliant ce navigateur, puis reconnectez-vous avec votre application d’authentification.";
  }
  if (error instanceof ApiError && error.status === 409) {
    return "L’action n’est plus disponible. Actualisez l’état avant de réessayer.";
  }
  return "Impossible de vérifier la connexion. Réessayez dans un instant.";
}

function ConnectionCard({ account }: { account: ConnectionAccount }) {
  const [status, setStatus] = useState<ConnectionStatus>();
  const [qr, setQr] = useState<ConnectionStatus["qr"]>(null);
  const [expired, setExpired] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const dialog = useRef<HTMLDialogElement>(null);
  const confirmationId = useId();
  const request = useRef<AbortController | null>(null);
  const [watchUntil, setWatchUntil] = useState(0);
  const state = status?.state;
  const { id, manageable, number } = account;

  useEffect(() => {
    const controller = new AbortController();
    void readConnection(id, controller.signal).then((observed) => {
      if (controller.signal.aborted) return;
      setStatus(observed);
      if (observed.state === "reconnecting") setWatchUntil(Date.now() + 45_000);
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    });
    return () => {
      controller.abort();
      request.current?.abort();
    };
  }, [id]);

  useEffect(() => {
    if (qr === null) return;
    const timer = window.setTimeout(() => {
      setQr(null);
      setExpired(true);
    }, Math.max(0, qr.expiresAt - Date.now()));
    return () => window.clearTimeout(timer);
  }, [qr]);

  useEffect(() => {
    const deadline = qr?.expiresAt ?? watchUntil;
    if (!deadline || busy) return;
    const controller = new AbortController();
    let timer: number;
    function schedule() {
      if (!controller.signal.aborted && Date.now() < deadline) {
        timer = window.setTimeout(() => { void poll(); }, 2_000);
      }
    }
    async function poll() {
      if (Date.now() >= deadline) {
        if (!qr) setWatchUntil(0);
        return;
      }
      if (document.hidden) { schedule(); return; }
      try {
        let observed = await readConnection(id, controller.signal);
        if (controller.signal.aborted) return;
        if (qr && observed.state === "verification_required" && Date.now() < deadline) {
          observed = await changeConnection(id, "verify", controller.signal);
        }
        if (controller.signal.aborted) return;
        setStatus(observed);
        if (observed.state === "connected" || observed.state === "mismatch"
          || (!qr && observed.state === "qr_required")) {
          setQr(null);
          setWatchUntil(0);
          return;
        }
        schedule();
      } catch (failure) {
        if (controller.signal.aborted) return;
        setError(errorMessage(failure));
        setQr(null);
        setWatchUntil(0);
      }
    }
    schedule();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [id, busy, qr, watchUntil]);

  async function run(action?: ConnectionAction) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setError(undefined);
    setBusy(true);
    try {
      const observed = action
        ? await changeConnection(id, action, controller.signal)
        : await readConnection(id, controller.signal);
      if (controller.signal.aborted) return;
      setStatus(observed);
      setQr(observed.qr);
      if (observed.qr) setExpired(false);
      setWatchUntil(observed.state === "reconnecting" ? Date.now() + 45_000 : 0);
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <Card className="dashboard-card dashboard-whatsapp-card">
      <div className="dashboard-auto-send-title">
        <WhatsappLogoIcon size={22} aria-hidden="true" />
        <strong dir="ltr">+{status?.connectedNumber ?? number}</strong>
        <span className="dashboard-auto-send-status" data-enabled={state === "connected"} role="status">
          {state ? connectionLabels[state] : error ? "État indisponible" : "Vérification…"}
        </span>
      </div>
      {state === "mismatch" && <p>Le compte WhatsApp détecté n’a pas été associé. Contactez l’administrateur.</p>}
      {state === "verification_required" && <p>L’association doit être vérifiée dans la session qui a généré le code.</p>}
      {!manageable && <p>Consultation uniquement.</p>}
      {error && <Alert title="Connexion WhatsApp" tone="error">{error}</Alert>}
      {qr && (
        <div className="dashboard-whatsapp-pairing">
          <p>Sur le téléphone du numéro affiché, ouvrez WhatsApp → Appareils connectés → Connecter un appareil, puis scannez ce code.</p>
          <img src={qr.src} width={224} height={224} alt="Code QR d’association WhatsApp" />
        </div>
      )}
      {expired && state === "qr_required" && !qr && <p>Le code QR a expiré.</p>}
      <div className="dashboard-whatsapp-actions">
        {!qr && <Button variant="secondary" disabled={busy || (!state && !error)} onClick={() => void run()}>Actualiser l’état</Button>}
        {manageable && state === "qr_required" && !qr && (
          <Button disabled={busy} onClick={() => void run("pair")}>
            {expired ? "Renouveler le code QR" : "Afficher le code QR"}
          </Button>
        )}
        {manageable && status?.canReconnect && (
          <Button disabled={busy} onClick={() => void run("reconnect")}>Reconnecter</Button>
        )}
        {manageable && state === "verification_required" && !qr && (
          <Button disabled={busy} onClick={() => void run("verify")}>Vérifier l’association</Button>
        )}
        {manageable && (state === "connected" || state === "disconnected" || state === "verification_required") && !qr && (
          <Button variant="quiet" className="dashboard-sign-out" disabled={busy}
            onClick={() => dialog.current?.showModal()}>Déconnecter</Button>
        )}
      </div>
      <dialog ref={dialog} className="dashboard-dialog" aria-labelledby={confirmationId}>
        <h2 id={confirmationId}>Déconnecter WhatsApp ?</h2>
        <p>Le téléphone <bdi dir="ltr">+{number}</bdi> ne sera plus lié à Bi3Li. Un nouveau code QR sera nécessaire pour l’associer à nouveau.</p>
        <div className="dashboard-dialog-actions">
          <Button variant="secondary" onClick={() => dialog.current?.close()}>Annuler</Button>
          <Button onClick={() => { dialog.current?.close(); void run("disconnect"); }}>Déconnecter</Button>
        </div>
      </dialog>
    </Card>
  );
}

export function WhatsAppConnections() {
  const [accounts, setAccounts] = useState<ConnectionAccount[]>();
  const [error, setError] = useState<string>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void listConnections(controller.signal).then(setAccounts).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    });
    return () => controller.abort();
  }, [attempt]);

  return (
    <section className="dashboard-section" aria-labelledby="dashboard-whatsapp">
      <header className="dashboard-section-heading">
        <h2 id="dashboard-whatsapp">Connexion WhatsApp</h2>
        <p>Consultez et gérez vos connexions GoWA.</p>
      </header>
      <div className="dashboard-section-content">
        {error && (
          <Alert title="Connexion WhatsApp" tone="error">
            {error} <Button variant="secondary" onClick={() => { setError(undefined); setAttempt(attempt + 1); }}>Réessayer</Button>
          </Alert>
        )}
        {!accounts && !error && <p role="status">Chargement…</p>}
        {accounts?.length === 0 && <p>Aucune connexion GoWA configurée pour ce compte.</p>}
        {accounts?.map((account) => <ConnectionCard key={account.id} account={account} />)}
      </div>
    </section>
  );
}
