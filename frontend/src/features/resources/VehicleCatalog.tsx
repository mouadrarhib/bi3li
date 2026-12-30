import { ArchiveBoxIcon, CarProfileIcon, CaretRightIcon, PencilSimpleIcon, PlusIcon } from "@phosphor-icons/react";
import { useState } from "react";
import { Button } from "../../components/ui/Button";
import { coverUrl, updateVehicle, type Vehicle } from "./api";
import { EmptyLibrary } from "./LibraryControls";
import { LibraryForm } from "./LibraryDialog";
import { VehicleEditor } from "./VehicleEditor";

function VehicleCover({ model }: { model: Vehicle }) {
  const [failed, setFailed] = useState(false);
  return <div className="library-cover">
    {model.cover_id && !failed
      ? <img src={coverUrl(model)} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} />
      : <CarProfileIcon size={48} weight="duotone" aria-hidden="true" />}
  </div>;
}

export function VehicleCatalog({ vehicles, changed, openResources }: {
  vehicles: Vehicle[]; changed: () => void; openResources: (model: Vehicle) => void;
}) {
  const [archived, setArchived] = useState(false);
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState<Vehicle | "new">();
  const [changingStatus, setChangingStatus] = useState<Vehicle>();
  const visible = vehicles.filter((model) => model.archived === archived
    && `${model.make} ${model.model}`.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));

  return <section className="library-section" aria-labelledby="vehicle-catalog-heading">
    <header className="library-section-head">
      <div><h2 id="vehicle-catalog-heading">Vehicle models</h2><p>Manage your models and their cover images.</p></div>
      <Button onClick={() => setEditing("new")}><PlusIcon size={18} aria-hidden="true" /> New model</Button>
    </header>
    <div className="library-toolbar">
      <label className="library-field library-grow">Find a model
        <input type="search" value={search} dir="auto" placeholder="Search make or model"
          onChange={(event) => setSearch(event.target.value)} />
      </label>
      <div className="library-switch" role="group" aria-label="Vehicle status">
        <button type="button" aria-pressed={!archived} onClick={() => setArchived(false)}>Active</button>
        <button type="button" aria-pressed={archived} onClick={() => setArchived(true)}>Archived</button>
      </div>
    </div>
    {visible.length === 0 ? (
      <EmptyLibrary title={search.trim() ? "No matching models" : archived ? "No archived models" : "No vehicle models yet"}>
        {search.trim() ? "Try another make or model." : archived
          ? "Archived models appear here and can be restored." : "Add a model to organize its resources in one place."}
      </EmptyLibrary>
    ) : (
      <ul className="library-vehicles">
        {visible.map((model) => <li key={model.id} className="library-vehicle">
          <VehicleCover key={model.cover_id ?? "none"} model={model} />
          <div className="library-vehicle-body">
            <div className="library-row">
              <h3 dir="auto">{model.make} {model.model}</h3>
              <div className="library-actions">
                <button type="button" className="ui-icon-button library-icon" title="Edit model"
                  aria-label={`Edit ${model.make} ${model.model}`} onClick={() => setEditing(model)}>
                  <PencilSimpleIcon size={20} />
                </button>
                <button type="button" className="ui-icon-button library-icon"
                  title={model.archived ? "Restore model" : "Archive model"}
                  aria-label={`${model.archived ? "Restore" : "Archive"} ${model.make} ${model.model}`}
                  onClick={() => setChangingStatus(model)}><ArchiveBoxIcon size={20} /></button>
              </div>
            </div>
            <Button variant="quiet" className="library-vehicle-link" onClick={() => openResources(model)}>
              View resources <CaretRightIcon className="library-directional" size={16} aria-hidden="true" />
            </Button>
          </div>
        </li>)}
      </ul>
    )}
    {editing && <VehicleEditor vehicle={editing === "new" ? undefined : editing}
      changed={changed} close={() => setEditing(undefined)} />}
    {changingStatus && <LibraryForm title={changingStatus.archived ? "Restore model?" : "Archive model?"}
      action={changingStatus.archived ? "Restore model" : "Archive model"} close={() => setChangingStatus(undefined)}
      submit={async (_fields, signal) => {
        await updateVehicle(changingStatus.id, { archived: !changingStatus.archived }, signal);
        if (!signal.aborted) changed();
      }}>
      <p><bdi>{changingStatus.make} {changingStatus.model}</bdi>{changingStatus.archived
        ? " will be available for new resources again."
        : " will be hidden from active models. Its cover and existing resources will be kept."}</p>
    </LibraryForm>}
  </section>;
}
