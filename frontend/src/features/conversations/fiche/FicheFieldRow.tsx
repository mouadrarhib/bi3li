import { ClockCounterClockwiseIcon, LockSimpleIcon, PencilSimpleIcon, QuotesIcon } from "@phosphor-icons/react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "../../../components/ui/Button";
import { Alert } from "../../../components/ui/Feedback";
import { Spinner } from "../../../components/ui/Spinner";
import { ApiError } from "../../../lib/api";
import { editField, getFieldHistory, type Change, type Edit, type Evidence, type FicheField, type History } from "./api";
import { displayDate, draftValue, enumLabels, fieldLabels, fieldText, integerFields, isCalendarDate, moneyFields, speaker, statusText, textAreas } from "./presentation";

export type EvidenceNavigation = (messageId: string) => void;
const historyLabels: Record<string, string> = {
  set_fact: "Information relevée", correct_fact: "Correction issue d’un échange", clear_fact: "Valeur retirée de l’analyse",
  retract: "Observation retirée", manual_city: "Correction manuelle", manual_set: "Valeur saisie et verrouillée",
  manual_clear: "Valeur effacée et verrouillée", manual_unlock: "Verrou retiré",
  manual_accept_city: "Ville confirmée et verrouillée", manual_reject_city: "Proposition de ville refusée",
};

export function Source({ value, onSource }: { value: Evidence; onSource: EvidenceNavigation }) {
  const mode = { explicit: "", inferred: "Inféré", question: "Question", planned: "Prévu" }[value.mode];
  return <div className="fiche-source">
    <small>{value.part === "voice_transcript" ? "Transcription vocale" : "Message"} · {speaker(value)}
      {mode && ` · ${mode}`}
      {" · "}<time dateTime={value.timestamp}>{displayDate(value.timestamp)}</time></small>
    <blockquote dir="auto">{value.excerpt}</blockquote>
    <Button variant="quiet" onClick={() => onSource(value.message_id)}>Voir dans la conversation</Button>
  </div>;
}

function ChangeEntry({ change, field, conflict, onSource, controls }: {
  change: Change; field: string; conflict: boolean; onSource: EvidenceNavigation; controls?: ReactNode;
}) {
  const timestamp = change.recorded_at ?? change.evidence?.timestamp;
  const result = change.result ?? change.fact;
  const pendingCity = field === "city" && conflict;
  return <li className="fiche-change">
    <div><strong>{historyLabels[change.action] ?? "Événement"}</strong>
      {timestamp && <small><time dateTime={timestamp}>{displayDate(timestamp)}</time></small>}</div>
    {(conflict || change.status === "historical") && <small>{conflict ? "Valeur en conflit" : "Historique"}</small>}
    {change.previous && <p>{pendingCity ? "Ville que la proposition vise à remplacer : " : "Avant : "}
      <bdi>{fieldText(field, change.previous.value, change.previous.currency)}</bdi></p>}
    {result && <p>{pendingCity ? "Ville proposée : " : change.previous ? "Après : " : ""}
      <bdi>{fieldText(field, result.value, result.currency)}</bdi></p>}
    {change.reason && <p dir="auto">{change.reason}</p>}
    {change.verification_reference && <p>Référence du prêteur : <bdi>{change.verification_reference}</bdi></p>}
    {change.evidence && <Source value={change.evidence} onSource={onSource} />}
    {controls}
  </li>;
}

type FieldProps = {
  conversationId: string; field: FicheField; revision: number;
  reload: () => void; onError: (error: unknown) => void; onSource: EvidenceNavigation;
};

function FieldHistory({ conversationId, field, revision, reload, onError, onSource }: FieldProps) {
  const [result, setResult] = useState<{ data?: History; error?: boolean }>();
  const [retry, setRetry] = useState(0);
  const [decision, setDecision] = useState<string>();
  const [decisionError, setDecisionError] = useState("");
  const request = useRef<AbortController | null>(null);
  const id = field.id;
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    const controller = new AbortController();
    void getFieldHistory(conversationId, id, controller.signal).then((data) => {
      if (!controller.signal.aborted) {
        setResult((current) => current?.data && current.data.revision > data.revision ? current : { data });
      }
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return;
      onError(error);
      setResult((current) => ({ ...current, error: true }));
    });
    return () => controller.abort();
  }, [conversationId, id, revision, retry, onError]);
  const conflicts = new Set(result?.data?.current.conflicting_observation_ids ?? field.conflicting_observation_ids);
  const changes = result?.data?.history ?? [];
  const disputed = changes.filter((change) => conflicts.has(change.id)).reverse();
  const otherChanges = changes.filter((change) => !conflicts.has(change.id)).reverse();
  async function review(proposalId: string, action: "accept_city" | "reject_city") {
    if (request.current || result?.data?.revision !== revision) return;
    const controller = new AbortController();
    request.current = controller;
    setDecision(proposalId);
    setDecisionError("");
    try {
      const data = await editField(conversationId, id, {
        action, proposal_id: proposalId, expected_revision: revision,
      }, controller.signal);
      if (!controller.signal.aborted) {
        setResult({ data });
        reload();
      }
    } catch (failure) {
      if (controller.signal.aborted) return;
      onError(failure);
      const stale = failure instanceof ApiError && failure.status === 409;
      setDecisionError(stale ? "La fiche a changé. Vérifiez la proposition actualisée." : "La décision n’a pas pu être enregistrée.");
      if (stale) { setResult(undefined); setRetry((value) => value + 1); reload(); }
    } finally {
      if (!controller.signal.aborted) { request.current = null; setDecision(undefined); }
    }
  }

  return <div className="fiche-history">
    {!result && <p role="status"><Spinner /> Chargement de l’historique…</p>}
    {result?.error && <Alert tone="error">Historique indisponible.
      <Button variant="quiet" onClick={() => { setResult(undefined); setRetry((value) => value + 1); }}>Réessayer</Button>
    </Alert>}
    {decisionError && <Alert tone="error">{decisionError}</Alert>}
    {field.field === "city" && disputed.length > 0 && <p>
      La ville affichée est conservée. Confirmer une proposition enregistre et verrouille la nouvelle ville.
    </p>}
    {disputed.length > 0 && <>
      <h4>{field.field === "city" ? "Propositions à vérifier" : "Déclarations en conflit"}</h4>
      <ol>{disputed.map((change) => <ChangeEntry key={change.id} change={change}
        field={field.field} conflict onSource={onSource}
        controls={field.field === "city" && <div className="fiche-editor-actions">
            <Button variant="quiet" disabled={Boolean(decision) || result?.data?.revision !== revision}
              aria-label={`Confirmer la ville proposée : ${String(change.fact?.value ?? "")}`}
              onClick={() => void review(change.id, "accept_city")}>Confirmer</Button>
            <Button variant="quiet" disabled={Boolean(decision) || result?.data?.revision !== revision}
              aria-label={`Refuser la ville proposée : ${String(change.fact?.value ?? "")}`}
              onClick={() => void review(change.id, "reject_city")}>Refuser</Button>
        </div>} />)}</ol>
    </>}
    {result?.data && (otherChanges.length > 0 || disputed.length === 0) && <>
      <h4>{disputed.length ? "Autres corrections" : "Historique des corrections"}</h4>
      {!otherChanges.length && <p>Aucune modification enregistrée.</p>}
      <ol>{otherChanges.map((change) => (
        <ChangeEntry key={change.id} change={change} field={field.field} conflict={false} onSource={onSource} />
      ))}</ol>
    </>}
  </div>;
}

function FieldEditor({ conversationId, field, revision, reload, onError, done }: FieldProps & { done: () => void }) {
  const name = field.field;
  const label = fieldLabels[name];
  const choice = enumLabels[name] ?? (name === "has_trade_in" || name === "is_competitor" ? { true: "Oui", false: "Non" } : undefined);
  const [draft, setDraft] = useState(() => Array.isArray(field.value) ? field.value.join("\n") : String(field.value ?? ""));
  const [useDate, setUseDate] = useState(() => name === "purchase_timeline" && isCalendarDate(draft));
  const [expected, setExpected] = useState(revision);
  const [reason, setReason] = useState("");
  const [reference, setReference] = useState(field.verification_reference ?? "");
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  const input = useId();
  useEffect(() => () => request.current?.abort(), []);
  const blocked = busy || conflict;

  async function apply(action: Exclude<Edit["action"], "accept_city" | "reject_city">) {
    if (request.current || conflict) return;
    const common = { expected_revision: expected, reason: reason.trim() || undefined };
    let edit: Edit;
    try {
      if (action === "set") {
        if (name === "lender_decision" && !reference.trim()) throw new Error("Indiquez la référence du prêteur.");
        if (name === "financing_eligibility" && !reason.trim()) throw new Error("Indiquez le motif de la décision.");
        edit = { ...common, action, value: draftValue(name, draft),
          verification_reference: name === "lender_decision" ? reference.trim() : undefined };
      } else edit = { ...common, action };
    } catch (invalid) {
      setError(invalid instanceof Error ? invalid.message : "Vérifiez la valeur saisie.");
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      await editField(conversationId, field.id, edit, controller.signal);
      if (controller.signal.aborted) return;
      reload();
      done();
    } catch (failure) {
      if (controller.signal.aborted) return;
      onError(failure);
      if (failure instanceof ApiError && failure.status === 409) {
        setConflict(true);
        reload();
      } else {
        setError(failure instanceof ApiError && failure.status === 422
          ? "Valeur refusée. Vérifiez le format, les limites et les justificatifs."
          : "La modification n’a pas pu être enregistrée. Réessayez.");
      }
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        setBusy(false);
      }
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void apply("set");
  }

  return <form className="fiche-editor" onSubmit={submit} aria-label={`Modifier : ${label}`}>
    <label htmlFor={input}>{label}</label>
    {choice ? <select id={input} value={draft} onChange={(event) => setDraft(event.target.value)} disabled={busy}>
      <option value="">Sélectionner</option>
      {Object.entries(choice).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
    </select> : textAreas.has(name) ? <textarea id={input} rows={3} maxLength={name === "desired_options" ? 6012 : 500}
      value={draft} onChange={(event) => setDraft(event.target.value)} dir="auto" disabled={busy} />
      : <input id={input} type={useDate ? "date" : integerFields.has(name) ? "number" : "text"}
        inputMode={moneyFields.has(name) ? "decimal" : undefined} min={integerFields.has(name) ? 1 : undefined}
        value={draft} maxLength={moneyFields.has(name) ? 18 : 500} dir="auto" disabled={busy}
        onChange={(event) => setDraft(event.target.value)} />}
    {name === "desired_options" && <small>Une option par ligne.</small>}
    {name === "purchase_timeline" && <Button variant="quiet" disabled={busy} onClick={() => {
      setUseDate(!useDate);
      if (!useDate && !isCalendarDate(draft)) setDraft("");
    }}>{useDate ? "Saisir en texte libre" : "Choisir une date"}</Button>}
    <label>Motif {name !== "financing_eligibility" && <small>facultatif</small>}
      <input value={reason} onChange={(event) => setReason(event.target.value)} maxLength={500} disabled={busy} />
    </label>
    {name === "lender_decision" && <label>Référence du prêteur
      <input value={reference} onChange={(event) => setReference(event.target.value)} maxLength={500} disabled={busy} />
    </label>}
    {conflict && <Alert tone="error">
      La fiche a changé depuis l’ouverture. Votre saisie est conservée.
      <p>Valeur actuelle : <bdi>{fieldText(name, field.value, field.currency)}</bdi></p>
      <Button variant="quiet" disabled={revision <= expected} onClick={() => {
        setExpected(revision);
        setConflict(false);
      }}>Utiliser la version actuelle</Button>
      {revision <= expected && <Button variant="quiet" onClick={reload}>Actualiser</Button>}
    </Alert>}
    {error && <Alert tone="error">{error}</Alert>}
    <div className="fiche-editor-actions">
      <Button type="submit" loading={busy} loadingLabel="Enregistrement…" disabled={blocked}>Enregistrer et verrouiller</Button>
      <Button variant="quiet" disabled={blocked || (field.locked && field.value === null)} onClick={() => void apply("clear")}>Effacer</Button>
      {field.locked && <Button variant="quiet" disabled={blocked} onClick={() => void apply("unlock")}>Déverrouiller</Button>}
      <Button variant="quiet" disabled={busy} onClick={done}>Fermer l’édition</Button>
    </div>
  </form>;
}

export function FicheFieldRow(props: FieldProps) {
  const { field, onSource } = props;
  const label = fieldLabels[field.field];
  const [edit, setEdit] = useState(false);
  const [history, setHistory] = useState(false);
  const [source, setSource] = useState(false);
  const feedback = useRef<HTMLButtonElement>(null);
  const editable = field.editable && field.owner.kind !== "contact";
  const conflicts = field.conflicting_observation_ids.length;
  if (!label) return null;
  return <div className="fiche-field">
    <div className="fiche-field-main">
      <div><span className="fiche-field-label">{label}</span>
        <div dir="auto" className="fiche-field-value" data-unknown={field.value === null}>
          {field.value === null && field.locked ? "Valeur effacée" : fieldText(field.field, field.value, field.currency)}
        </div>
        <small className="fiche-field-status">
          {field.locked && <LockSimpleIcon aria-hidden="true" />}{statusText(field)}
          {conflicts > 0 && field.status !== "disputed" && " · Information contestée"}
          {field.budget_range_conflict && " · Fourchette incohérente"}
        </small>
      </div>
      <div className="fiche-field-tools">
        {(field.evidence || field.intelligence?.evidence) && <button type="button" className="ui-icon-button"
          aria-expanded={source} aria-label={`Voir la source : ${label}`} title="Voir la source"
          onClick={() => setSource(!source)}><QuotesIcon size={18} /></button>}
        {(field.evidence || field.intelligence?.evidence || conflicts > 0 || field.locked || editable) &&
          <button type="button" className="ui-icon-button" aria-expanded={history}
            aria-label={`Historique : ${label}`} onClick={() => setHistory(!history)}><ClockCounterClockwiseIcon size={18} /></button>}
        {editable && <button ref={feedback} type="button" className="ui-icon-button" aria-expanded={edit}
          aria-label={`Modifier : ${label}`} onClick={() => setEdit(!edit)}><PencilSimpleIcon size={17} /></button>}
      </div>
    </div>
    {source && field.evidence && <Source value={field.evidence} onSource={onSource} />}
    {source && field.intelligence?.evidence && <div>
      <small>{field.field === "city" && field.intelligence.status === "disputed" ? "Ville proposée" : "Valeur issue des échanges"} :{" "}
        <bdi>{fieldText(field.field, field.intelligence.value, field.intelligence.currency)}</bdi></small>
      <Source value={field.intelligence.evidence} onSource={onSource} />
    </div>}
    {field.verification_reference && <small>Référence du prêteur : <bdi>{field.verification_reference}</bdi></small>}
    {edit && <FieldEditor {...props} done={() => { setEdit(false); feedback.current?.focus(); }} />}
    {history && <FieldHistory {...props} />}
  </div>;
}
