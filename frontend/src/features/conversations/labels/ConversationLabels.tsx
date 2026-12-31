import { ArrowUpRightIcon, HeadsetIcon, TagIcon } from "@phosphor-icons/react";
import { useState } from "react";
import { Button } from "../../../components/ui/Button";
import { Alert } from "../../../components/ui/Feedback";
import { Input } from "../../../components/ui/Input";
import { resolveAssistance, setContactLabel, type Assistance, type Conversation, type Message } from "../api";
import { CatalogStatus, CustomChips, LabelChip, LabelDialog, type CatalogView } from "./LabelUI";
import { useLabelAction } from "./useLabelAction";
import { reasonLabels } from "../actionTarget";
const date = new Intl.DateTimeFormat("fr", { dateStyle: "medium", timeStyle: "short" });

function AssignLabels({ conversation, catalog, changed, close, onError }: {
  conversation: Conversation; catalog: CatalogView;
  changed: () => void; close: () => void; onError: (error: unknown) => void;
}) {
  const action = useLabelAction(onError);
  const [search, setSearch] = useState("");
  const [pending, setPending] = useState<{
    snapshot: Conversation["labels"]; values: Record<string, boolean>;
  }>();
  const custom = catalog.data?.filter((label) => label.kind === "custom") ?? [];
  const names = new Set(conversation.labels.filter(({ kind }) => kind === "custom").map(({ id }) => id));
  const optimistic = pending?.snapshot === conversation.labels ? pending.values : undefined;
  const visible = custom.filter(({ name }) => name.toLocaleLowerCase("fr").includes(search.trim().toLocaleLowerCase("fr")));
  return <LabelDialog title="Étiquettes du client" busy={action.busy} close={close}>
    <div className="library-dialog-body">
      <p>Ces étiquettes s’appliquent à toutes les conversations de ce client, quel que soit le compte WhatsApp.</p>
      {custom.length > 6 && <Input label="Rechercher une étiquette" type="search" value={search}
        onChange={(event) => setSearch(event.target.value)} />}
      <CatalogStatus catalog={catalog} />
      {action.error && <Alert tone="error">{action.error}</Alert>}
      {!catalog.loading && !catalog.error && !visible.length &&
        <p>{custom.length ? "Aucune étiquette ne correspond à la recherche." : "Créez d’abord une étiquette depuis la liste des conversations."}</p>}
      <fieldset className="label-assignments" aria-busy={action.busy}>
        <legend className="ui-visually-hidden">Étiquettes personnalisées</legend>
        {visible.map((label) => <label key={label.id}>
          <input type="checkbox" checked={optimistic?.[label.id] ?? names.has(label.id)}
            aria-disabled={action.busy || undefined} onChange={(event) => {
            const contactId = conversation.contact.id;
            if (!contactId) return;
            const assigned = event.target.checked;
            void action.run(async (signal) => {
              setPending({ snapshot: conversation.labels, values: { ...optimistic, [label.id]: assigned } });
              try {
                await setContactLabel(contactId, label.id, assigned, signal);
                if (!signal.aborted) changed();
              } catch (error) {
                if (!signal.aborted) setPending(undefined);
                throw error;
              }
            });
          }} />
          <LabelChip label={label} />
        </label>)}
      </fieldset>
    </div>
  </LabelDialog>;
}

function AssistanceDialog({ id, assistance, messages, changed, close, onError, onSource, target }: {
  id: string; assistance: Assistance | null; messages: readonly Message[]; changed: () => void;
  close: () => void; onError: (error: unknown) => void; onSource: (messageId: string) => void;
  target?: string;
}) {
  const action = useLabelAction(onError);
  // Keep a successful resolution visible until REST catches up. A higher revision always wins.
  const [resolved, setResolved] = useState<Assistance>();
  const [conflictedRevision, setConflictedRevision] = useState<number>();
  const current = !resolved || (assistance && assistance.revision >= resolved.revision) ? assistance : resolved;
  // The API orders the triggers by revision; the first trigger opened this episode.
  const differentEpisode = target !== undefined && target !== String(current?.triggers[0]?.revision);
  if (differentEpisode) return <LabelDialog title="Assistance humaine" busy={action.busy} close={close}>
    <div className="library-dialog-body">
      <p>Cette demande d’assistance n’est plus disponible. Fermez cette fenêtre pour consulter la conversation à jour.</p>
    </div>
  </LabelDialog>;
  const sources = new Map<string, { reasons: string[]; triggeredAt: string }>();
  for (const trigger of current?.triggers ?? []) {
    const reason = Object.hasOwn(reasonLabels, trigger.reason)
      ? reasonLabels[trigger.reason] : "Intervention du conseiller";
    const source = sources.get(trigger.messageId);
    if (!source) sources.set(trigger.messageId, { reasons: [reason], triggeredAt: trigger.triggeredAt });
    else if (!source.reasons.includes(reason)) source.reasons.push(reason);
  }
  return <LabelDialog title="Assistance humaine" busy={action.busy} close={close}>
    <div className="library-dialog-body">
      {current ? <>
        <div className="label-assistance-status" data-active={current.status === "active"} role="status">
          <HeadsetIcon size={22} aria-hidden="true" />
          <div><strong>{current.status === "active" ? "Intervention en attente" : "Assistance résolue"}</strong>
            <small>Ouverte le <time dateTime={current.openedAt}>{date.format(new Date(current.openedAt))}</time></small>
          </div>
        </div>
        <h3>Motifs et messages sources</h3>
        <ul className="label-sources">
          {[...sources].map(([messageId, source]) => {
            const message = messages.find((item) => item.id === messageId);
            return <li key={messageId}>
              <strong>{source.reasons.join(" · ")}</strong>
              {message?.text && <p dir="auto">{message.text}</p>}
              <small>Signalée le <time dateTime={source.triggeredAt}>{date.format(new Date(source.triggeredAt))}</time></small>
              <Button variant="quiet" disabled={action.busy}
                aria-label={`Voir le message : ${source.reasons.join(", ")}`} onClick={(event) => {
                event.currentTarget.closest("dialog")?.close();
                onSource(messageId);
              }}>Voir le message <ArrowUpRightIcon size={16} aria-hidden="true" /></Button>
            </li>;
          })}
        </ul>
      </> : <p>Aucune demande d’assistance pour cette conversation.</p>}
      {action.error && <Alert tone="error">{action.error}</Alert>}
      {conflictedRevision === current?.revision && conflictedRevision !== undefined &&
        <Button variant="quiet" onClick={changed}>Actualiser les détails</Button>}
    </div>
    {current?.status === "active" && <footer className="library-dialog-actions">
      <Button loading={action.busy} loadingLabel="Résolution…" disabled={conflictedRevision === current.revision}
        onClick={() => void action.run(async (signal) => {
        const result = await resolveAssistance(id, current.revision, signal);
        if (!signal.aborted) { setResolved(result); changed(); }
      }, () => {
        setConflictedRevision(current.revision);
        changed();
        return "L’assistance a été mise à jour. Vérifiez les nouveaux éléments avant de réessayer.";
      })}>Résoudre l’assistance</Button>
    </footer>}
  </LabelDialog>;
}

export function ConversationLabels({ conversation, assistance, catalog, messages, changed, onError, onSource, assistanceTarget }: {
  conversation: Conversation; assistance: Assistance | null; catalog: CatalogView; messages: readonly Message[];
  changed: () => void; onError: (error: unknown) => void; onSource: (messageId: string) => void;
  assistanceTarget?: string;
}) {
  const [open, setOpen] = useState<"labels" | "assistance" | "target" | undefined>(assistanceTarget ? "target" : undefined);
  const close = () => setOpen(undefined);
  const empty = !conversation.labels.length && assistance?.status !== "active";
  return <>
    <section className="chat-label-strip" aria-label="Étiquettes de la conversation" lang="fr">
      {assistance?.status === "active" && <button className="chat-assistance-trigger" type="button"
        aria-haspopup="dialog" onClick={() => setOpen("assistance")}>
        <HeadsetIcon size={18} aria-hidden="true" /> Assistance humaine
      </button>}
      <CustomChips labels={conversation.labels} limit={2} />
      <button className="ui-icon-button chat-label-trigger" data-empty={empty} type="button" aria-haspopup="dialog"
        title="Étiquettes du client" aria-label="Étiquettes du client" disabled={!conversation.contact.id}
        onClick={() => setOpen("labels")}><TagIcon size={20} aria-hidden="true" />
        {empty && <span>Étiquettes</span>}</button>
    </section>
    {open === "labels" && <AssignLabels conversation={conversation} catalog={catalog}
      changed={changed} onError={onError} close={close} />}
    {(open === "assistance" || open === "target") && <AssistanceDialog id={conversation.id} assistance={assistance} messages={messages}
      changed={changed} onError={onError} onSource={onSource} close={close} target={open === "target" ? assistanceTarget : undefined} />}
  </>;
}
