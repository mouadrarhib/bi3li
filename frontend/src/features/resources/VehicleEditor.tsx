import { useRef, useState } from "react";
import { prepareFile } from "../conversations/media/formats";
import { removeCover, saveVehicle, uploadCover, type Vehicle } from "./api";
import { field, LibraryForm } from "./LibraryDialog";

export function VehicleEditor({ vehicle, changed, close }: {
  vehicle?: Vehicle; changed: () => void; close: () => void;
}) {
  const saved = useRef(vehicle);
  const dirty = useRef(false);
  const [cover, setCover] = useState<File>();
  const [remove, setRemove] = useState(false);
  const [coverError, setCoverError] = useState("");
  const [partiallySaved, setPartiallySaved] = useState(false);

  return <LibraryForm title={vehicle ? "Edit vehicle model" : "New vehicle model"} action="Save model"
    close={() => { if (dirty.current) changed(); close(); }} uploading={!!cover} disabled={!!coverError}
    submit={async (fields, signal, progress) => {
      const make = field(fields, "make").trim();
      const model = field(fields, "model").trim();
      if (!saved.current || saved.current.make !== make || saved.current.model !== model) {
        saved.current = await saveVehicle(saved.current?.id, { make, model }, signal);
        dirty.current = true;
        if (cover) setPartiallySaved(true);
      }
      if (cover) {
        saved.current = await uploadCover(saved.current.id, cover, signal, progress);
        dirty.current = true;
      } else if (remove && saved.current.cover_id) {
        saved.current = await removeCover(saved.current.id, signal);
        dirty.current = true;
      }
    }}>
    <label className="library-field">Make
      <input name="make" required pattern=".*\S.*" maxLength={100} dir="auto" defaultValue={vehicle?.make} />
    </label>
    <label className="library-field">Model
      <input name="model" required pattern=".*\S.*" maxLength={100} dir="auto" defaultValue={vehicle?.model} />
    </label>
    <label className="library-field">{vehicle?.cover_id ? "Replace cover image" : "Cover image (optional)"}
      <input type="file" accept="image/jpeg,image/png,.jpg,.jpeg,.png" aria-invalid={!!coverError}
        onChange={(event) => {
          setCover(undefined);
          setCoverError("");
          const file = event.currentTarget.files?.[0];
          if (!file) return;
          try {
            const checked = prepareFile(file);
            if (checked.kind !== "image") throw new Error("Choose a JPEG or PNG image.");
            setCover(checked.file);
            setRemove(false);
          } catch (error) {
            setCoverError(error instanceof Error ? error.message : "Couldn’t open this image.");
          }
        }} />
    </label>
    {coverError ? <p className="library-error" role="alert">{coverError}</p> : <small>JPEG or PNG, up to 5 MB.</small>}
    {vehicle?.cover_id && !cover && (
      <label className="library-checkbox"><input type="checkbox" checked={remove}
        onChange={(event) => setRemove(event.target.checked)} /> Remove current cover</label>
    )}
    {partiallySaved && <p role="status">Model details saved. The cover is saved separately.</p>}
  </LibraryForm>;
}
