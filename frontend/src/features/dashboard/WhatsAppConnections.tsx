import { useCallback, useEffect, useId, useRef, useState } from "react";
import { WhatsappLogoIcon } from "@phosphor-icons/react";
import { Button } from "../../components/ui/Button";
import { Alert, Card } from "../../components/ui/Feedback";
import { ApiError } from "../../lib/api";
import { maskedAccountNumber } from "../../lib/whatsappAccount";
import {
  changeConnection, connectionLabels, listConnections, readConnection, readConnectionSetup,
  startConnectionSetup, type ConnectionAccount, type ConnectionAction, type ConnectionSetup,
  type ConnectionStatus,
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

function ConnectionCard({ account, initialStatus, onInitialQRClosed }: {
  account: ConnectionAccount; initialStatus?: ConnectionStatus; onInitialQRClosed?: () => void;
}) {
  const [status, setStatus] = useState<Omit<ConnectionStatus, "qr"> | undefined>(
    initialStatus && {
      state: initialStatus.state, connectedNumber: initialStatus.connectedNumber,
      canReconnect: initialStatus.canReconnect,
    },
  );
  const [qr, setQr] = useState(initialStatus?.qr ?? null);
  const [expired, setExpired] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const dialog = useRef<HTMLDialogElement>(null);
  const confirmationId = useId();
  const request = useRef<AbortController | null>(null);
  const [watchUntil, setWatchUntil] = useState(0);
  const state = status?.state;
  const { id, manageable, number } = account;
  const identity = state === "connected" ? maskedAccountNumber(number) : null;
  const alreadyLoaded = initialStatus !== undefined;

  useEffect(() => {
    const controller = new AbortController();
    if (!alreadyLoaded) void readConnection(id, controller.signal).then((observed) => {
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
  }, [id, alreadyLoaded]);

  useEffect(() => {
    if (qr === null) return;
    const timer = window.setTimeout(() => {
      setQr(null);
      setExpired(true);
      onInitialQRClosed?.();
    }, Math.max(0, qr.expiresAt - Date.now()));
    return () => window.clearTimeout(timer);
  }, [qr, onInitialQRClosed]);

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
          onInitialQRClosed?.();
          setWatchUntil(0);
          return;
        }
        schedule();
      } catch (failure) {
        if (controller.signal.aborted) return;
        setError(errorMessage(failure));
        setQr(null);
        onInitialQRClosed?.();
        setWatchUntil(0);
      }
    }
    schedule();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [id, busy, qr, watchUntil, onInitialQRClosed]);

  async function run(action?: ConnectionAction) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setError(undefined);
    setBusy(true);
    try {
      const { qr: nextQR, ...observed } = action
        ? await changeConnection(id, action, controller.signal)
        : await readConnection(id, controller.signal);
      if (controller.signal.aborted) return;
      setStatus(observed);
      setQr(nextQR);
      if (nextQR) setExpired(false);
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
        <strong dir="ltr" title="GoWA">{identity ?? "Compte WhatsApp"}</strong>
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
            {expired ? "Renouveler le code QR" : "Connecter WhatsApp"}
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
        <p>{identity ? <>Le téléphone <bdi dir="ltr">{identity}</bdi></> : "Ce compte WhatsApp"} ne sera plus lié à Bi3Li. Un nouveau code QR sera nécessaire pour l’associer à nouveau.</p>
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
  const [setup, setSetup] = useState<ConnectionSetup>();
  const [created, setCreated] = useState<{ account: ConnectionAccount; status: ConnectionStatus }>();
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string>();
  const [attempt, setAttempt] = useState(0);
  const setupRequest = useRef<AbortController | null>(null);
  const clearInitialQR = useCallback(() => {
    setCreated((current) => current?.status.qr
      ? { ...current, status: { ...current.status, qr: null } }
      : current);
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void Promise.all([listConnections(controller.signal), readConnectionSetup(controller.signal)]).then(([list, eligibility]) => {
      if (controller.signal.aborted) return;
      setAccounts(list);
      setSetup(eligibility);
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    });
    return () => {
      controller.abort();
      setupRequest.current?.abort();
    };
  }, [attempt]);

  async function start() {
    if (setupRequest.current) return;
    const controller = new AbortController();
    setupRequest.current = controller;
    setStarting(true);
    setError(undefined);
    try {
      const result = await startConnectionSetup(controller.signal);
      if (!controller.signal.aborted) setCreated(result);
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    } finally {
      setupRequest.current = null;
      if (!controller.signal.aborted) setStarting(false);
    }
  }

  const assigned = setup?.number;
  const canStart = assigned && !created && !accounts?.some((item) => item.number === assigned);
  return (
    <section className="dashboard-section" aria-labelledby="dashboard-whatsapp">
      <header className="dashboard-section-heading">
        <h2 id="dashboard-whatsapp">Connexion WhatsApp</h2>
        <p>Consultez et gérez vos connexions GoWA.</p>
      </header>
      <div className="dashboard-section-content">
        {error && (
          <Alert title="Connexion WhatsApp" tone="error">
            {error} {!accounts && <Button variant="secondary" onClick={() => { setError(undefined); setAttempt(attempt + 1); }}>Réessayer</Button>}
          </Alert>
        )}
        {!accounts && !error && <p role="status">Chargement…</p>}
        {accounts?.length === 0 && !assigned && (
          <Card className="dashboard-card dashboard-whatsapp-card">
            <p>{setup?.enabled
              ? "Aucun numéro ne vous a été attribué. Demandez à votre administrateur de préparer la connexion."
              : "La gestion des connexions WhatsApp est désactivée sur cette installation."}</p>
          </Card>
        )}
        {canStart && (
          <Card className="dashboard-card dashboard-whatsapp-card">
            <p>Connectez le numéro <bdi dir="ltr">+{assigned}</bdi> attribué à votre compte.</p>
            <div className="dashboard-whatsapp-actions">
              <Button loading={starting} loadingLabel="Ouverture de la connexion…" onClick={() => void start()}>
                Connecter WhatsApp
              </Button>
            </div>
          </Card>
        )}
        {accounts?.map((account) => <ConnectionCard key={account.id} account={account} />)}
        {created && (
          <ConnectionCard account={created.account} initialStatus={created.status}
            onInitialQRClosed={clearInitialQR} />
        )}
      </div>
    </section>
  );
}
