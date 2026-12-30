import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "../../components/ui/Button";
import { Card } from "../../components/ui/Feedback";
import { ApiContractError, ApiError, isRecord, requestJson } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { AutomaticSendingSettings } from "./AutomaticSendingSettings";

const path = "/api/v1/account/reply-preparation";

function decode(value: unknown) {
  if (!isRecord(value) || typeof value.enabled !== "boolean") throw new ApiContractError();
  return { enabled: value.enabled };
}

export function ReplyPreparationSettings() {
  const { expireSession } = useAuth();
  const load = useCallback((signal: AbortSignal) => requestJson(path, decode, { signal }), []);
  const { data, error, reload } = useLibraryQuery(load, expireSession);
  const [saved, setSaved] = useState<boolean>();
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function save(enabled: boolean) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setSaved(enabled);
    setSaving(true);
    setSaveError(false);
    try {
      const settings = await requestJson(path, decode, {
        method: "PATCH", body: { enabled }, signal: controller.signal,
      });
      if (!controller.signal.aborted) setSaved(settings.enabled);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) expireSession();
      setSaved(undefined);
      setSaveError(true);
      reload();
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setSaving(false);
    }
  }

  return <section className="dashboard-section" aria-labelledby="dashboard-reply-preparation">
    <header className="dashboard-section-heading">
      <h2 id="dashboard-reply-preparation">Reply assistance</h2>
      <p>Manage reply drafts and sending for the authorized test number.</p>
    </header>
    <div className="dashboard-section-content">
      <Card className="dashboard-card">
        <div className="dashboard-feedback-body">
          {data ? <label className="dashboard-switch">
            <span>
              <strong id="dashboard-automatic-replies">Automatically prepare replies</strong>
              <span id="dashboard-automatic-replies-description" className="dashboard-switch-description">
                Prepare drafts and suggest resources for new messages.
              </span>
            </span>
            <span className="dashboard-switch-control">
              <input className="ui-visually-hidden" type="checkbox" role="switch"
                aria-labelledby="dashboard-automatic-replies" aria-describedby="dashboard-automatic-replies-description"
                checked={saved ?? data.enabled} disabled={saving}
                onChange={(event) => void save(event.target.checked)} />
              <span className="dashboard-switch-track" aria-hidden="true" />
            </span>
          </label>
            : error ? <div className="dashboard-feedback-error">
              <p role="alert">{error}</p>
              <Button variant="secondary" onClick={reload}>Retry</Button>
            </div> : <p role="status">Loading reply preferences…</p>}
          {saving && <p role="status">Saving preference…</p>}
          {saveError && <p role="alert">Couldn’t save your preference. Try again.</p>}
        </div>
      </Card>
      <AutomaticSendingSettings preparationEnabled={(saved ?? data?.enabled) === true} />
    </div>
  </section>;
}
