import { XIcon } from "@phosphor-icons/react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { libraryError } from "./useLibraryQuery";

export function LibraryDialog({ title, close, children, busy = false, className, closeLabel = "Close dialog", lang }: {
  title: string; close: () => void; children: ReactNode; busy?: boolean; className?: string;
  closeLabel?: string; lang?: string;
}) {
  const heading = useId();
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);
  return (
    <dialog ref={ref} className={className ? `library-dialog ${className}` : "library-dialog"} aria-labelledby={heading} lang={lang}
      onClose={(event) => {
        // React also delivers nested dialogs' native close events to this handler.
        if (event.target === event.currentTarget) close();
      }}
      onCancel={(event) => {
        if (event.target === event.currentTarget && busy) event.preventDefault();
      }}>
      <header className="library-dialog-head">
        <h2 id={heading} tabIndex={-1}>{title}</h2>
        <button type="button" className="ui-icon-button library-icon" disabled={busy}
          aria-label={closeLabel} onClick={() => ref.current?.close()}>
          <XIcon size={21} aria-hidden="true" />
        </button>
      </header>
      {children}
    </dialog>
  );
}

type Submit = (fields: FormData, signal: AbortSignal, progress: (value: number) => void) => Promise<void>;

export function LibraryForm({ title, action, close, submit, children, disabled = false, uploading = false }: {
  title: string; action: string; close: () => void; submit: Submit; children: ReactNode;
  disabled?: boolean; uploading?: boolean;
}) {
  const { expireSession } = useAuth();
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<number>();
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled || request.current) return;
    const fields = new FormData(event.currentTarget);
    const dialog = event.currentTarget.closest("dialog");
    const controller = new AbortController();
    request.current = controller;
    setError("");
    setProgress(undefined);
    setBusy(true);
    try {
      await submit(fields, controller.signal, (value) => {
        if (!controller.signal.aborted) setProgress(value);
      });
      if (!controller.signal.aborted) dialog?.close();
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (failure instanceof ApiError && failure.status === 401) expireSession();
      setError(libraryError(failure));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <LibraryDialog title={title} close={close} busy={busy}>
      <form onSubmit={(event) => void save(event)}>
        <div className="library-dialog-body">
          <fieldset disabled={busy} className="library-fields">{children}</fieldset>
          {error && <Alert tone="error">{error}</Alert>}
          {busy && uploading && (
            <div className="library-progress">
              <span role="status">{progress === 1 ? "Validating media…" : "Uploading file…"}</span>
              <progress value={progress} max={1} aria-label="Upload progress" />
            </div>
          )}
        </div>
        <footer className="library-dialog-actions">
          <Button variant="secondary" disabled={busy} onClick={(event) => {
            event.currentTarget.closest("dialog")?.close();
          }}>Cancel</Button>
          <Button type="submit" disabled={disabled} loading={busy} loadingLabel={uploading ? "Uploading" : "Saving"}>
            {action}
          </Button>
        </footer>
      </form>
    </LibraryDialog>
  );
}

export function field(fields: FormData, name: string) {
  const value = fields.get(name);
  return typeof value === "string" ? value : "";
}
