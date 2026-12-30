import { saveResource, type Resource, type Vehicle } from "./api";
import { field, LibraryForm } from "./LibraryDialog";

export function ResourceEditor({ resource, vehicles, initialVehicle, close, saved }: {
  resource?: Resource; vehicles: Vehicle[]; initialVehicle?: string;
  close: () => void; saved: (resource: Resource) => void;
}) {
  const selectable = vehicles.filter((vehicle) => !vehicle.archived || resource?.vehicle_model_id === vehicle.id);
  return <LibraryForm title={resource ? "Edit resource" : "New resource"} action="Save resource" close={close}
    submit={async (fields, signal) => {
      const result = await saveResource(resource?.id, {
        title: field(fields, "title").trim(), category: field(fields, "category").trim(),
        vehicle_model_id: field(fields, "vehicle") || null,
      }, signal);
      if (!signal.aborted) saved(result);
    }}>
    <label className="library-field">Title
      <input name="title" required pattern=".*\S.*" maxLength={200} dir="auto" defaultValue={resource?.title} />
    </label>
    <label className="library-field">Category
      <input name="category" required pattern=".*\S.*" maxLength={100} dir="auto"
        defaultValue={resource?.category} placeholder="e.g. Pricing or Specifications" />
    </label>
    <label className="library-field">Vehicle model
      <select name="vehicle" dir="auto" defaultValue={resource?.vehicle_model_id ?? initialVehicle ?? ""}>
        <option value="">General resource</option>
        {selectable.map((vehicle) => (
          <option key={vehicle.id} value={vehicle.id}>
            {vehicle.make} {vehicle.model}{vehicle.archived ? " (archived)" : ""}
          </option>
        ))}
      </select>
    </label>
  </LibraryForm>;
}
