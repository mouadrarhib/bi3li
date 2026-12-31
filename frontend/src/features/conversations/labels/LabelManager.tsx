import { LockSimpleIcon, PencilSimpleIcon, PlusIcon, TagIcon, TrashIcon } from "@phosphor-icons/react";
import { useState, type FormEvent } from "react";
import { Button } from "../../../components/ui/Button";
import { Alert } from "../../../components/ui/Feedback";
import { Input } from "../../../components/ui/Input";
import {
  assistanceLabelId, createLabel, deleteLabel, labelColors, updateLabel, type CatalogLabel, type LabelFields,
} from "../api";
import { CatalogStatus, ColorDot, colorNames, LabelDialog, type CatalogView } from "./LabelUI";
import { useLabelAction } from "./useLabelAction";

type View = { mode: "list" } | { mode: "form"; original?: CatalogLabel; fields: LabelFields }
  | { mode: "delete"; label: CatalogLabel };
const number = new Intl.NumberFormat("fr");
const customers = (count: number) => `${number.format(count)} ${count === 1 ? "client" : "clients"}`;

export function LabelManager({ catalog, close, changed, onError }: {
  catalog: CatalogView; close: () => void; changed: () => void; onError: (error: unknown) => void;
}) {
  const [view, setView] = useState<View>({ mode: "list" });
  const [search, setSearch] = useState("");
  const action = useLabelAction(onError);
  const system = catalog.data?.find(({ id }) => id === assistanceLabelId);
  const custom = catalog.data?.filter(({ kind }) => kind === "custom") ?? [];
  const visible = custom.filter(({ name }) =>
    name.toLocaleLowerCase("fr").includes(search.trim().toLocaleLowerCase("fr")));
  const go = (next: View) => { action.clearError(); setView(next); };
  const edit = (label?: CatalogLabel) => go({
    mode: "form", original: label,
    fields: label ? { name: label.name, color: label.color } : { name: "", color: "teal" },
  });
  const title = view.mode === "delete" ? "Supprimer l’étiquette"
    : view.mode === "form" ? view.original ? "Modifier l’étiquette" : "Créer une étiquette"
    : "Gérer les étiquettes";

  function save(event: FormEvent) {
    event.preventDefault();
    if (view.mode !== "form" || !view.fields.name.trim()) return;
    const fields = { ...view.fields, name: view.fields.name.trim() };
    const original = view.original;
    void action.run(async (signal) => {
      if (original) {
        const changes: Partial<LabelFields> = {};
        if (fields.name !== original.name) changes.name = fields.name;
        if (fields.color !== original.color) changes.color = fields.color;
        await updateLabel(original.id, changes, signal);
      } else await createLabel(fields, signal);
      if (!signal.aborted) { changed(); go({ mode: "list" }); }
    });
  }

  return <LabelDialog title={title} close={close} busy={action.busy}>
    {view.mode === "list" && <div className="library-dialog-body">
      <div className="label-system-record">
        <ColorDot color="amber" />
        <div>
          <strong>Assistance humaine</strong>
          <small>Étiquette système · {system ? customers(system.customerCount) : "nombre indisponible"}</small>
        </div>
        <LockSimpleIcon size={18} aria-hidden="true" />
      </div>
      <div className="label-section-heading">
        <h3>Étiquettes personnalisées</h3>
        <Button variant="secondary" autoFocus onClick={() => edit()}><PlusIcon size={17} aria-hidden="true" /> Nouvelle étiquette</Button>
      </div>
      <CatalogStatus catalog={catalog} />
      {custom.length > 6 && <Input label="Rechercher une étiquette" type="search" value={search}
        onChange={(event) => setSearch(event.target.value)} />}
      {!catalog.loading && !catalog.error && !visible.length &&
        <p>{custom.length ? "Aucune étiquette ne correspond à la recherche." : "Aucune étiquette personnalisée."}</p>}
      <ul className="label-records">
        {visible.map((label) => <li key={label.id}>
          <ColorDot color={label.color} />
          <div className="label-record-name"><strong dir="auto">{label.name}</strong>
            <small>{customers(label.customerCount)}</small></div>
          <button className="ui-icon-button" type="button" onClick={() => edit(label)}
            aria-label={`Modifier ${label.name}`}><PencilSimpleIcon size={19} aria-hidden="true" /></button>
          <button className="ui-icon-button label-delete" type="button" onClick={() => go({ mode: "delete", label })}
            aria-label={`Supprimer ${label.name}`}><TrashIcon size={19} aria-hidden="true" /></button>
        </li>)}
      </ul>
    </div>}
    {view.mode === "form" && <form onSubmit={save}>
      <div className="library-dialog-body">
        <Input label="Nom de l’étiquette" autoFocus required maxLength={80} dir="auto" disabled={action.busy}
          value={view.fields.name} onChange={(event) => setView({
            ...view, fields: { ...view.fields, name: event.target.value },
          })} />
        <fieldset disabled={action.busy} className="label-palette">
          <legend>Couleur</legend>
          <div>{labelColors.map((color) => <label key={color} data-color={color}>
            <input type="radio" name="label-color" value={color} checked={view.fields.color === color}
              onChange={() => setView({ ...view, fields: { ...view.fields, color } })} />
            <ColorDot color={color} />{colorNames[color]}
          </label>)}</div>
        </fieldset>
        {action.error && <Alert tone="error">{action.error}</Alert>}
      </div>
      <footer className="library-dialog-actions">
        <Button variant="secondary" disabled={action.busy} onClick={() => go({ mode: "list" })}>Annuler</Button>
        <Button type="submit" loading={action.busy} loadingLabel="Enregistrement…"
          disabled={!view.fields.name.trim() || (view.fields.name.trim() === view.original?.name
            && view.fields.color === view.original.color)}>
          {view.original ? "Enregistrer" : "Créer l’étiquette"}
        </Button>
      </footer>
    </form>}
    {view.mode === "delete" && <>
      <div className="library-dialog-body">
        <div className="label-delete-preview"><TagIcon size={19} aria-hidden="true" /><strong dir="auto">{view.label.name}</strong></div>
        <p>Cette étiquette sera retirée de tous les clients, sur tous les comptes WhatsApp. Les conversations seront conservées.</p>
        {action.error && <Alert tone="error">{action.error}</Alert>}
      </div>
      <footer className="library-dialog-actions">
        <Button variant="secondary" autoFocus disabled={action.busy} onClick={() => go({ mode: "list" })}>Annuler</Button>
        <Button variant="secondary" className="label-delete" loading={action.busy} loadingLabel="Suppression…"
          onClick={() => void action.run(async (signal) => {
            await deleteLabel(view.label.id, signal);
            if (!signal.aborted) { changed(); go({ mode: "list" }); }
          })}>Supprimer définitivement</Button>
      </footer>
    </>}
  </LabelDialog>;
}
