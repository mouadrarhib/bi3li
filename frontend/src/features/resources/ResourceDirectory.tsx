import { BooksIcon, CaretRightIcon, CheckCircleIcon, FunnelSimpleIcon, MagnifyingGlassIcon, PlusIcon } from "@phosphor-icons/react";
import { useCallback, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { Button } from "../../components/ui/Button";
import { loadResources, pageSize, type Resource, type SearchFilters, type Vehicle } from "./api";
import { BulkApprovalDialog } from "./BulkApprovalDialog";
import { EmptyLibrary, ItemFilterFields, LibraryState, Pagination } from "./LibraryControls";
import { ResourceEditor } from "./ResourceEditor";
import { useLibraryQuery } from "./useLibraryQuery";

const initialFilters = (selection: string): SearchFilters => selection === "general" || selection === "vehicle"
  ? { scope: selection } : selection ? { vehicle_model_id: selection } : {};

export function ResourceDirectory({ vehicles, vehicleReady, selection, onExpired }: {
  vehicles: Vehicle[]; vehicleReady: boolean; selection: string; onExpired: () => void;
}) {
  const navigate = useNavigate();
  const [editing, setEditing] = useState(false);
  const [approving, setApproving] = useState(false);
  const [approvedCount, setApprovedCount] = useState<number>();
  const [filters, setFilters] = useState(() => initialFilters(selection));
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const [offset, setOffset] = useState(0);
  const [view, setView] = useState("active");
  const load = useCallback((signal: AbortSignal) => loadResources({
    ...filters, archived: String(view === "archived"), favorites_only: view === "favorites" ? "true" : undefined,
  }, offset, signal), [filters, offset, view]);
  const result = useLibraryQuery(load, onExpired);
  const byCategory = new Map<string, { label: string; resources: Resource[] }>();
  for (const resource of (result.data ?? []).slice(0, pageSize)) {
    const key = resource.category.toLocaleLowerCase();
    const group = byCategory.get(key) ?? { label: resource.category, resources: [] };
    group.resources.push(resource);
    byCategory.set(key, group);
  }
  const vehicleById = new Map(vehicles.map((vehicle) => [vehicle.id, vehicle]));
  const selectedVehicle = filters.vehicle_model_id ? vehicleById.get(filters.vehicle_model_id) : undefined;
  const filtered = Object.values(filters).some(Boolean);

  function change(next: SearchFilters) {
    setFilters(next);
    setOffset(0);
  }

  function searchResources(event: FormEvent) {
    event.preventDefault();
    change({ ...filters, q: search.trim(), category: category.trim() });
  }

  return <section className="library-section" aria-labelledby="resource-directory-heading">
    <header className="library-section-head">
      <div><h2 id="resource-directory-heading">Library</h2><p>Find general resources or browse by vehicle model.</p></div>
      <div className="library-actions">
        <Button variant="secondary" onClick={() => setApproving(true)}>
          <CheckCircleIcon size={18} aria-hidden="true" /> Bulk approve
        </Button>
        <Button disabled={!vehicleReady} onClick={() => setEditing(true)}>
          <PlusIcon size={18} aria-hidden="true" /> New resource
        </Button>
      </div>
    </header>
    {approvedCount !== undefined && <p role="status">
      {approvedCount === 0 ? "No new items approved."
        : approvedCount === 1 ? "1 item approved for automatic replies."
          : `${approvedCount} items approved for automatic replies.`}
    </p>}
    <div className="library-directory">
      <form className="library-filter-panel" onSubmit={searchResources}>
        <label className="library-field">Search resources
          <input type="search" maxLength={200} value={search} dir="auto"
            placeholder="Title, category, or content" onChange={(event) => setSearch(event.target.value)} />
        </label>
        <label className="library-field">Vehicle model
          <select dir="auto" value={filters.vehicle_model_id ?? filters.scope ?? ""}
            onChange={(event) => change({ ...filters, scope: undefined, vehicle_model_id: undefined,
              ...initialFilters(event.target.value) })}>
            <option value="">All resources</option>
            <option value="general">General resources</option>
            <option value="vehicle">All vehicle resources</option>
            {vehicles.map((vehicle) => <option key={vehicle.id} value={vehicle.id}>
              {vehicle.make} {vehicle.model}{vehicle.archived ? " (archived)" : ""}
            </option>)}
          </select>
        </label>
        <label className="library-field">Show
          <select value={view} onChange={(event) => { setView(event.target.value); setOffset(0); }}>
            <option value="active">Active resources</option>
            <option value="favorites">Favorites</option>
            <option value="archived">Archived resources</option>
          </select>
        </label>
        <details className="library-filter-details">
          <summary><FunnelSimpleIcon size={18} aria-hidden="true" /> More filters</summary>
          <div className="library-filters">
            <label className="library-field">Category
              <input maxLength={100} value={category} dir="auto" placeholder="Exact category name"
                onChange={(event) => setCategory(event.target.value)} />
            </label>
            <ItemFilterFields filters={filters} change={change} />
          </div>
        </details>
        <div className="library-actions">
          <Button type="submit"><MagnifyingGlassIcon size={17} aria-hidden="true" /> Search</Button>
          {(filtered || search || category) && <Button variant="quiet" onClick={() => {
            setSearch(""); setCategory(""); change({});
          }}>Clear filters</Button>}
        </div>
      </form>
      <div className="library-results">
        <LibraryState {...result}>
          {byCategory.size === 0 && <EmptyLibrary title={filtered ? "No matching resources"
            : view === "favorites" ? "No favorites yet" : view === "archived" ? "No archived resources" : "No resources yet"}>
            {filtered ? "Try another search or clear the filters."
              : view === "favorites" ? "Open a resource and star it to find it here."
                : view === "archived" ? "Archived resources appear here and can be restored."
                  : "Create a resource to collect related text and media."}
          </EmptyLibrary>}
          {[...byCategory.entries()].map(([key, group]) => <div key={key} className="library-category">
            <h3 dir="auto">{group.label}</h3>
            <ul className="library-list">
              {group.resources.map((resource) => {
                const model = resource.vehicle_model_id ? vehicleById.get(resource.vehicle_model_id) : undefined;
                return <li key={resource.id}>
                  <Link className="library-resource-link" to={`/resources/${resource.id}`}>
                    <span className="library-tile-icon"><BooksIcon size={21} aria-hidden="true" /></span>
                    <span className="library-row-text"><strong dir="auto">{resource.title}</strong>
                      <small dir="auto">{model ? `${model.make} ${model.model}${model.archived ? " (archived)" : ""}`
                        : resource.vehicle_model_id ? "Vehicle resource" : "General resource"}</small>
                    </span>
                    <CaretRightIcon className="library-directional" size={17} aria-hidden="true" />
                  </Link>
                </li>;
              })}
            </ul>
          </div>)}
          <Pagination offset={offset} more={(result.data?.length ?? 0) > pageSize} change={setOffset} />
        </LibraryState>
      </div>
    </div>
    {editing && <ResourceEditor vehicles={vehicles} initialVehicle={selectedVehicle?.archived ? undefined : selectedVehicle?.id}
      close={() => setEditing(false)} saved={(resource) => {
        setEditing(false);
        void navigate(`/resources/${resource.id}`);
      }} />}
    {approving && <BulkApprovalDialog close={() => setApproving(false)} onExpired={onExpired}
      approved={setApprovedCount} />}
  </section>;
}
