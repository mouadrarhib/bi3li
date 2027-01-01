import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { Button } from "../../components/ui/Button";
import { Checkbox } from "../../components/ui/Checkbox";
import { Card } from "../../components/ui/Feedback";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { approveBatch, cancelBatch, loadLatestBatch, previewBatch, type Batch, type BatchMode } from "./replyBatches";

const modes = { draft: "Préparer les réponses", send: "Répondre automatiquement" };
const labels: Record<string, string> = {
  eligible: "Éligible", excluded: "Exclue", queued: "En attente", processing: "En cours",
  prepared: "Brouillon prêt", submitted: "Soumis à WhatsApp", review: "À vérifier",
  skipped: "Ignorée", failed: "Échec", running: "En cours", completed: "Terminé",
  cancelled: "Annulé", blocked: "Arrêté", history: "Historique importé ou récupéré",
  no_inbound: "Aucun message client", unresolved_send: "Envoi précédent à confirmer",
  already_answered: "Déjà répondue", transcript_unavailable: "Transcription indisponible",
  burst_too_large: "Trop de messages à traiter ensemble", unsupported_burst: "Messages non pris en charge",
  already_queued: "Préparation déjà en cours", already_prepared: "Brouillon déjà disponible",
  sending_inactive: "Envoi automatique désactivé", unauthorized_recipient: "Destinataire non autorisé",
  window_closed: "Fenêtre WhatsApp de 24 heures fermée", already_attempted: "Envoi déjà tenté",
  batch_limit: "Limite de 150 conversations atteinte", changed: "Conversation modifiée",
  ai_unavailable: "IA indisponible : budget, autorisation ou tarif",
  consent_withdrawn: "Consentement retiré", human_review: "Intervention humaine requise",
  delivery_blocked: "Envoi précédent à vérifier", uncertain: "Résultat de l’envoi incertain",
  stopped: "Autorisation interrompue", interrupted: "Traitement interrompu",
  processing_review: "Analyse à vérifier", evidence_unresolved: "Contexte client à vérifier",
  approval_changed: "Approbation de la ressource modifiée", catalog_changed: "Catalogue modifié",
  outdated: "Conversation modifiée", unauthorized: "Destinataire non autorisé",
  owner_inactive: "Compte inactif", lease_expired: "Traitement interrompu",
  no_reply: "Aucune réponse nécessaire",
  storage_paused: "Stockage critique : traitement suspendu",
};
const cost = new Intl.NumberFormat("fr", {
  style: "currency", currency: "USD", maximumFractionDigits: 6,
});

function ConversationList({ title, conversations }: { title: string; conversations: Batch["conversations"] }) {
  return <details className="dashboard-batch-list">
    <summary>{title} ({conversations.length})</summary>
    <ul>
      {conversations.map((item) => <li key={item.id}>
        <Link to={`/conversations/${item.id}`} dir="auto">{item.name}</Link>
        <small>{item.provider === "gowa" ? "GoWA" : "Meta"} · {labels[item.status]}
          {item.reason && ` · ${labels[item.reason] ?? "À vérifier"}`}</small>
      </li>)}
    </ul>
  </details>;
}

export function ReplyBatches() {
  const { expireSession } = useAuth();
  const [mode, setMode] = useState<BatchMode>("draft");
  const [draft, setDraft] = useState<Batch>();
  const [latest, setLatest] = useState<Batch | null>();
  const [authorized, setAuthorized] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mutation = useRef<AbortController | null>(null);
  const running = latest?.status === "running";
  const inFlight = latest?.conversations.some((item) => item.status === "processing") ?? false;
  const eligible = draft?.conversations.filter((item) => item.status === "eligible") ?? [];
  const included = latest?.conversations.filter((item) => item.status !== "excluded") ?? [];
  const completed = included.filter((item) => item.status !== "queued" && item.status !== "processing").length;
  const [reload, setReload] = useState(0);

  useEffect(() => () => mutation.current?.abort(), []);
  useEffect(() => {
    if (busy) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const batch = await loadLatestBatch(controller.signal);
        if (controller.signal.aborted) return;
        setLatest(batch);
        if (batch?.status === "running" || batch?.conversations.some((item) => item.status === "processing")) {
          timer = setTimeout(() => void refresh(), 2500);
        }
      } catch (cause) {
        if (controller.signal.aborted) return;
        if (cause instanceof ApiError && cause.status === 401) expireSession();
        setError("Impossible de charger le suivi. Réessayez.");
      }
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [busy, expireSession, reload]);

  async function run(action: (signal: AbortSignal) => Promise<Batch>, isPreview = false) {
    if (mutation.current) return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy(true);
    setError("");
    if (isPreview) {
      setAuthorized(false);
      setDraft(undefined);
    }
    try {
      const batch = await action(controller.signal);
      if (controller.signal.aborted) return;
      if (isPreview) setDraft(batch);
      else {
        setLatest(batch);
        setDraft(undefined);
        setAuthorized(false);
      }
    } catch (cause) {
      if (controller.signal.aborted) return;
      if (cause instanceof ApiError && cause.status === 401) expireSession();
      setError(cause instanceof ApiError && cause.status === 409
        ? "Cet aperçu ne peut plus être validé. Vérifiez le budget, le suivi et l’envoi automatique, puis refaites l’aperçu."
        : "Impossible de terminer cette action. Réessayez.");
    } finally {
      mutation.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section className="dashboard-section" aria-labelledby="dashboard-reply-batches">
    <header className="dashboard-section-heading">
      <h2 id="dashboard-reply-batches">Traiter les conversations en attente</h2>
      <p>Vérifiez les conversations et le coût estimé avant de lancer le traitement.</p>
    </header>
    <Card className="dashboard-card">
      <div className="dashboard-feedback-body dashboard-batch">
        {!running && !inFlight && <>
          <label className="dashboard-batch-field">
            Mode de traitement
            <select value={mode} disabled={busy} onChange={(event) => {
              setMode(event.target.value === "send" ? "send" : "draft");
              setDraft(undefined);
              setAuthorized(false);
              setError("");
            }}>
              <option value="draft">{modes.draft}</option>
              <option value="send">{modes.send}</option>
            </select>
          </label>
          <p>{mode === "draft"
            ? "Met à jour les fiches clients et prépare des brouillons dans la messagerie."
            : "Envoie uniquement au destinataire de test autorisé, selon les règles d’envoi existantes."}</p>
          <div><Button variant="secondary" disabled={busy}
            onClick={() => void run((signal) => previewBatch(mode, signal), true)}>Afficher l’aperçu</Button></div>
        </>}
        {draft && !running && <section className="dashboard-batch-summary" aria-label="Aperçu du traitement">
          <h3>Aperçu · {modes[draft.mode]}</h3>
          <p>{eligible.length} éligible(s) sur {draft.conversations.length} examinée(s) sur cette page.</p>
          <p>{draft.reason ? labels[draft.reason] : <>
            Estimation maximale : <strong>{cost.format(draft.estimatedCost / 1e9)}</strong>.
            Les analyses déjà disponibles et les verrous de budget peuvent réduire le coût réel.
          </>}</p>
          <ConversationList title="Conversations éligibles" conversations={eligible} />
          <ConversationList title="Conversations exclues"
            conversations={draft.conversations.filter((item) => item.status === "excluded")} />
          {draft.nextCursor !== null && <div><Button variant="secondary" disabled={busy}
            onClick={() => void run((signal) => previewBatch(mode, signal, draft.nextCursor ?? undefined), true)}>
            Voir les conversations plus anciennes
          </Button></div>}
          {eligible.length > 0 && !draft.reason && <>
            <Checkbox checked={authorized} disabled={busy} onChange={(event) => setAuthorized(event.target.checked)}
              label={mode === "send" ? "J’autorise le traitement et l’envoi WhatsApp des réponses éligibles."
                : "J’autorise la mise à jour des fiches et la préparation des brouillons."} />
            <div><Button disabled={!authorized || busy}
              onClick={() => void run((signal) => approveBatch(draft, signal))}>
              {mode === "send" ? "Autoriser le traitement et l’envoi" : "Lancer la préparation"}
            </Button></div>
          </>}
        </section>}
        {latest && <section className="dashboard-batch-summary" aria-label="Suivi du traitement">
          <h3>Dernier traitement · {modes[latest.mode]}</h3>
          <p role="status">{labels[latest.status]} · {completed} sur {included.length} traitée(s)
            {latest.reason && ` · ${labels[latest.reason] ?? "À vérifier"}`}</p>
          <progress aria-label="Conversations traitées" max={included.length || 1} value={completed} />
          <ConversationList title="Résultats par conversation" conversations={included} />
          {running && <div><Button variant="secondary" disabled={busy}
            onClick={() => void run((signal) => cancelBatch(latest, signal))}>Annuler le traitement</Button></div>}
        </section>}
        {busy && <p role="status">Mise à jour en cours…</p>}
        {error && <p role="alert">{error}{" "}
          <Button variant="quiet" disabled={busy} onClick={() => { setError(""); setReload((value) => value + 1); }}>
            Actualiser le suivi
          </Button></p>}
      </div>
    </Card>
  </section>;
}
