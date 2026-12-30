import { BooksIcon, CarProfileIcon } from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { Alert } from "../../components/ui/Feedback";
import { Button } from "../../components/ui/Button";
import { WorkspaceSidebar } from "../../components/workspace/WorkspaceSidebar";
import { useAuth } from "../auth/hooks/authContext";
import { isId, loadVehicles } from "./api";
import { LibraryState } from "./LibraryControls";
import { ResourceDetail } from "./ResourceDetail";
import { ResourceDirectory } from "./ResourceDirectory";
import { useLibraryQuery } from "./useLibraryQuery";
import { VehicleCatalog } from "./VehicleCatalog";
import "./resources.css";

export function ResourcesPage() {
  const { state, expireSession } = useAuth();
  return state.status === "authenticated"
    ? <ResourceWorkspace key={state.user.id} name={state.user.full_name} onExpired={expireSession} />
    : null;
}

function ResourceWorkspace({ name, onExpired }: { name: string; onExpired: () => void }) {
  const { resourceId } = useParams();
  const [view, setView] = useState<"library" | "vehicles">("library");
  const [selection, setSelection] = useState("");
  const vehicles = useLibraryQuery(loadVehicles, onExpired);
  const main = useRef<HTMLElement>(null);
  const workspace = useRef<HTMLDivElement>(null);
  const setViewport = useCallback(() => {
    const viewport = window.visualViewport;
    if (viewport?.scale === 1) workspace.current?.style.setProperty("--library-viewport", `${viewport.height}px`);
  }, []);

  useEffect(() => {
    setViewport();
    const viewport = window.visualViewport;
    viewport?.addEventListener("resize", setViewport);
    return () => viewport?.removeEventListener("resize", setViewport);
  }, [setViewport]);

  useEffect(() => {
    if (main.current) {
      main.current.scrollTop = 0;
      main.current.focus({ preventScroll: true });
    }
  }, [resourceId]);

  return <div ref={workspace} className="resource-workspace workspace-shell">
    <WorkspaceSidebar name={name} active="resources" />
    <main ref={main} className="library-main" tabIndex={-1}>
      <div className="library-content">
        {resourceId ? isId(resourceId) ? <>
          {vehicles.error && <Alert tone="error" title="Couldn’t load vehicle models">
            <Button variant="secondary" onClick={vehicles.reload}>Retry models</Button>
          </Alert>}
          <ResourceDetail key={resourceId} id={resourceId} vehicles={vehicles.data ?? []}
            vehicleReady={!!vehicles.data} onExpired={onExpired} />
        </> : <Alert tone="error" title="Resource not found"><Link to="/resources">Back to library</Link></Alert> : <>
          <header className="library-hero">
            <div><p className="library-kicker">Workspace</p><h1>Resources</h1>
              <p>Keep vehicle information and reusable content in one place.</p></div>
            <div className="library-switch" role="group" aria-label="Resources view">
              <button type="button" aria-pressed={view === "library"} onClick={() => setView("library")}>
                <BooksIcon size={18} aria-hidden="true" /> Library
              </button>
              <button type="button" aria-pressed={view === "vehicles"} onClick={() => setView("vehicles")}>
                <CarProfileIcon size={18} aria-hidden="true" /> Vehicles
              </button>
            </div>
          </header>
          {view === "vehicles" ? <LibraryState {...vehicles}>
            {vehicles.data && <VehicleCatalog vehicles={vehicles.data} changed={vehicles.reload}
              openResources={(model) => { setSelection(model.id); setView("library"); }} />}
          </LibraryState> : <>
            {vehicles.error && <Alert tone="error" title="Couldn’t load vehicle models">
              <Button variant="secondary" onClick={vehicles.reload}>Retry models</Button>
            </Alert>}
            <ResourceDirectory key={selection} selection={selection} vehicles={vehicles.data ?? []}
              vehicleReady={!!vehicles.data} onExpired={onExpired} />
          </>}
        </>}
      </div>
    </main>
  </div>;
}
