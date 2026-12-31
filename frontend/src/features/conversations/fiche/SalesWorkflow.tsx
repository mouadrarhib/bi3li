import { useEffect, useRef, useState, type FormEvent } from "react";
import { Button } from "../../../components/ui/Button";
import { Alert } from "../../../components/ui/Feedback";
import { ApiError } from "../../../lib/api";
import { documentStatuses, saveSalesEntry, taskActions, taskStatuses,
  type Document, type Fiche, type SalesEntry, type SalesRecord, type Task } from "./api";
import { displayDate } from "./presentation";

const actionLabels: Record<Task["action"], string> = {
  callback: "Rappel téléphonique", await_information: "Information demandée",
  quotation: "Préparation de devis", follow_up: "Suivi commercial",
};
const statusLabels: Record<SalesEntry["status"], string> = {
  pending: "En attente", scheduled: "Planifié", completed: "Terminé", cancelled: "Annulé",
  requested: "Demandé", received: "Reçu", verified: "Vérifié",
};
const active = (status: Task["status"]) => status === "pending" || status === "scheduled";
const emptyTask: Task = {
  kind: "task", title: "", notes: null, opportunity_id: null, action: "follow_up", due_at: null, status: "pending",
};
const emptyDocument: Document = {
  kind: "document", title: "", notes: null, opportunity_id: null, status: "requested",
};

function localDate(value: string | null) {
  if (!value) return "";
  const date = new Date(value);
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

type Props = { data: Fiche; reload: () => void; onError: (error: unknown) => void; targetId?: string };
type EditorProps = Props & { initial: SalesEntry; id: string | null; done: () => void };

function Editor({ data, initial, id, reload, onError, done }: EditorProps) {
  const [draft, setDraft] = useState(initial);
  const [due, setDue] = useState(() => initial.kind === "task" ? localDate(initial.due_at) : "");
  const [revision, setRevision] = useState(data.revision);
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | undefined>(undefined);
  useEffect(() => () => pending.current?.abort(), []);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (pending.current || conflict) return;
    const title = draft.title.trim();
    if (!title) { setError("Indiquez un intitulé."); return; }
    if (draft.kind === "task" && draft.status === "scheduled" && !due) {
      setError("Indiquez la date du rappel ou de l’action."); return;
    }
    const entry = { ...draft, title, notes: draft.notes?.trim() || null };
    if (entry.kind === "task") entry.due_at = due ? new Date(due).toISOString() : null;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    try {
      await saveSalesEntry(data.conversation_id, revision, entry, id, controller.signal);
      if (!controller.signal.aborted) { reload(); done(); }
    } catch (failure) {
      if (controller.signal.aborted) return;
      onError(failure);
      if (failure instanceof ApiError && failure.status === 409) {
        setConflict(true);
        reload();
      } else setError("Modification refusée. Vérifiez le statut, la date et l’autorisation de rappel.");
    } finally {
      if (!controller.signal.aborted) {
        pending.current = undefined;
        setBusy(false);
      }
    }
  }

  return <form className="fiche-editor" onSubmit={save} aria-label={draft.kind === "task" ? "Modifier une action" : "Modifier un document"}>
    <label>{draft.kind === "task" ? "Intitulé de l’action" : "Nom du document"}
      <input required maxLength={120} value={draft.title} dir="auto" disabled={busy}
        onChange={(event) => setDraft({ ...draft, title: event.target.value })} />
    </label>
    {!id && data.opportunities.length > 0 && <label>Projet associé
      <select value={draft.opportunity_id ?? ""} disabled={busy}
        onChange={(event) => setDraft({ ...draft, opportunity_id: event.target.value || null })}>
        <option value="">Toute la conversation</option>
        {data.opportunities.map((project, index) => <option key={project.id} value={project.id}>Projet {index + 1}</option>)}
      </select>
    </label>}
    {draft.kind === "task" && <>
      {!id && <label>Type d’action
        <select value={draft.action} disabled={busy}
          onChange={(event) => setDraft({ ...draft, action: event.target.value as Task["action"] })}>
          {taskActions.map((action) => <option key={action} value={action}
            disabled={action === "callback" && data.sales?.callback_permission !== true}>{actionLabels[action]}</option>)}
        </select>
      </label>}
      <label>Statut
        <select value={draft.status} disabled={busy || (initial.kind === "task" && !active(initial.status))}
          onChange={(event) => setDraft({ ...draft, status: event.target.value as Task["status"] })}>
          {taskStatuses.filter((status) => id || active(status)).map((status) =>
            <option key={status} value={status}>{statusLabels[status]}</option>)}
        </select>
      </label>
      <label>Échéance
        <input type="datetime-local" required={draft.status === "scheduled"} value={due} disabled={busy}
          onChange={(event) => setDue(event.target.value)} />
      </label>
    </>}
    {draft.kind === "document" && initial.kind === "document" && id && <label>Statut
      <select value={draft.status} disabled={busy}
        onChange={(event) => setDraft({ ...draft, status: event.target.value as Document["status"] })}>
        {documentStatuses.filter((status) =>
          Math.abs(documentStatuses.indexOf(status) - documentStatuses.indexOf(initial.status)) <= 1
        ).map((status) => <option key={status} value={status}>{statusLabels[status]}</option>)}
      </select>
    </label>}
    <label>Notes <small>Facultatif</small>
      <textarea rows={2} maxLength={500} value={draft.notes ?? ""} dir="auto" disabled={busy}
        onChange={(event) => setDraft({ ...draft, notes: event.target.value || null })} />
    </label>
    {conflict && <Alert tone="error">
      La fiche a changé. Vérifiez les valeurs actuelles avant de reprendre votre saisie.
      <Button variant="quiet" disabled={data.revision <= revision}
        onClick={() => { setRevision(data.revision); setConflict(false); }}>Reprendre avec la fiche actualisée</Button>
    </Alert>}
    {error && <Alert tone="error">{error}</Alert>}
    <div className="fiche-editor-actions">
      <Button type="submit" loading={busy} loadingLabel="Enregistrement…" disabled={conflict}>Enregistrer</Button>
      <Button variant="quiet" disabled={busy} onClick={done}>Fermer l’édition</Button>
    </div>
  </form>;
}

function RecordRow({ record, data, onEdit, editing, targeted }: {
  record: SalesRecord; data: Fiche; onEdit: () => void; editing: boolean; targeted: boolean;
}) {
  const { entry } = record;
  const index = data.opportunities.findIndex((project) => project.id === entry.opportunity_id);
  const blocked = entry.kind === "task" && entry.action === "callback" && active(entry.status)
    && data.sales?.callback_permission !== true;
  return <li className="fiche-sales-record" data-action-target={targeted ? "" : undefined}>
    <div className="fiche-sales-heading">
      <div><strong dir="auto">{entry.title}</strong>
        <small>{statusLabels[entry.status]}{entry.kind === "task" && ` · ${actionLabels[entry.action]}`}
          {index >= 0 && ` · Projet ${index + 1}`}</small></div>
      <Button variant="quiet" disabled={editing} onClick={onEdit} aria-label={`Modifier : ${entry.title}`}>Modifier</Button>
    </div>
    {entry.kind === "task" && entry.due_at && <time dateTime={entry.due_at}>{displayDate(entry.due_at)}</time>}
    {entry.notes && <p dir="auto">{entry.notes}</p>}
    {blocked && <p>Rappel bloqué : autorisation absente ou retirée.</p>}
    <details className="fiche-original-summary">
      <summary>Historique</summary>
      <ol>{record.history.slice().reverse().map(({ entry: previous, recorded_at }, index) => (
        <li key={`${recorded_at}-${index}`}>
          <time dateTime={recorded_at}>{displayDate(recorded_at)}</time> · {statusLabels[previous.status]}
          {previous.title !== entry.title && <> · <bdi>{previous.title}</bdi></>}
          {previous.kind === "task" && previous.due_at && <> · Échéance : {displayDate(previous.due_at)}</>}
          {previous.notes && <p dir="auto">{previous.notes}</p>}
        </li>
      ))}</ol>
    </details>
  </li>;
}

export function SalesWorkflow(props: Props) {
  const { data } = props;
  const [editing, setEditing] = useState<{ entry: SalesEntry; id: string | null }>();
  const sales = data.sales;
  if (!sales) return null;
  return <>
    {(["task", "document"] as const).map((kind) => {
      const tasks = kind === "task";
      const records = sales.records.filter((record) => record.entry.kind === kind).slice().reverse();
      return <div className="fiche-sales-group" key={kind}>
        <div className="fiche-sales-heading">
          <h4>{tasks ? "Actions à suivre" : "Documents"}</h4>
          <Button variant="quiet" disabled={Boolean(editing)}
            onClick={() => setEditing({ entry: tasks ? emptyTask : emptyDocument, id: null })}>
            {tasks ? "Ajouter une action" : "Ajouter un document"}</Button>
        </div>
        {!records.length && <p className="fiche-muted">{tasks ? "Aucune action enregistrée." : "Aucun document suivi."}</p>}
        {records.length > 0 && <ul className="fiche-sales-list">
          {records.map((record) => <RecordRow key={record.id} record={record} data={data} editing={Boolean(editing)}
            targeted={record.id === props.targetId}
            onEdit={() => setEditing({ entry: record.entry, id: record.id })} />)}
        </ul>}
        {editing?.entry.kind === kind && <Editor key={editing.id ?? kind} {...props} initial={editing.entry}
          id={editing.id} done={() => setEditing(undefined)} />}
      </div>;
    })}
  </>;
}
