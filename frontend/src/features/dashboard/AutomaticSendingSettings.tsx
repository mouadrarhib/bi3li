import { ArrowClockwiseIcon, ClockCounterClockwiseIcon, StopCircleIcon } from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { Button } from "../../components/ui/Button";
import { Card } from "../../components/ui/Feedback";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import {
  loadAutomaticSending, loadAutomaticSendingTargets, setAutomaticSending, stopAutomaticSending,
} from "../conversations/automaticSending";
import { libraryError, useLibraryQuery } from "../resources/useLibraryQuery";

const outcomes: Record<string, string> = {
  enabled: "Automatic sending enabled",
  disabled: "Automatic sending disabled",
  emergency_stop: "Emergency stop",
  submitted: "Submitted to WhatsApp",
  reserved: "Send reserved",
  failed: "Send failed; automatic sending stopped",
  delivery_failed: "WhatsApp reported a failure; automatic sending stopped",
  uncertain: "Delivery uncertain; automatic sending stopped",
  consent_required: "Contact consent required",
  consent_withdrawn: "Contact consent withdrawn",
  evidence_unresolved: "Held for unresolved customer evidence",
  human_review: "Held for human review",
  delivery_blocked: "Waiting for an earlier delivery or operator review",
  approval_changed: "Library approval changed",
  catalog_changed: "Vehicle catalog changed before sending",
  outdated: "Conversation changed",
  stopped: "Cancelled after automatic sending stopped",
  unauthorized: "Recipient not authorized",
};

const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function AutomaticSendingSettings({ preparationEnabled }: { preparationEnabled: boolean }) {
  const { expireSession } = useAuth();
  const targets = useLibraryQuery(loadAutomaticSendingTargets, expireSession);
  const [selected, setSelected] = useState<string>();
  const target = selected ?? targets.data?.active
    ?? (targets.data?.meta ? "meta" : targets.data?.gowa[0]?.id ?? "meta");
  const accountId = target === "meta" ? undefined : target;
  const load = useCallback((signal: AbortSignal) => loadAutomaticSending(signal, accountId), [accountId]);
  const { data, error, loading, reload } = useLibraryQuery(load, expireSession, !!targets.data);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function save(action: boolean | "stop") {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setSaving(true);
    setSaveError("");
    try {
      if (action === "stop") await stopAutomaticSending(controller.signal);
      else await setAutomaticSending(action, controller.signal, accountId);
    } catch (error: unknown) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) expireSession();
      setSaveError(libraryError(error));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) {
        reload();
        targets.reload();
        setSaving(false);
      }
    }
  }

  const enabled = preparationEnabled && data?.enabled === true;
  const unavailable = data && (!data.configured || !preparationEnabled);
  const status = unavailable ? "Unavailable" : enabled ? "On" : "Off";

  return <Card className="dashboard-card">
    <div className="dashboard-feedback-body">
      {targets.data && targets.data.gowa.length > 0 && <label className="dashboard-batch-field">
        WhatsApp account
        <select value={target} disabled={saving} onChange={(event) => setSelected(event.target.value)}>
          {targets.data.meta && <option value="meta">Meta</option>}
          {targets.data.gowa.map(({ id, label }) => <option key={id} value={id}>GoWA · {label}</option>)}
        </select>
      </label>}
      {targets.error && <p role="alert">Couldn’t load WhatsApp accounts.{" "}
        <Button variant="quiet" onClick={targets.reload}>Retry</Button></p>}
      <label className="dashboard-switch">
        <span>
          <span className="dashboard-auto-send-title">
            <strong id="dashboard-auto-send-label">Automatically send approved replies</strong>
            {data && <span className="dashboard-auto-send-status" data-enabled={enabled}>{status}</span>}
          </span>
          <span id="dashboard-auto-send-description" className="dashboard-switch-description">
            Replies with approved library items to the authorized test number within WhatsApp’s 24-hour window.
          </span>
        </span>
        <span className="dashboard-switch-control">
          <input className="ui-visually-hidden" type="checkbox" role="switch"
            aria-labelledby="dashboard-auto-send-label"
            aria-describedby={unavailable
              ? "dashboard-auto-send-description dashboard-auto-send-requirement"
              : "dashboard-auto-send-description"}
            checked={enabled}
            disabled={saving || !data?.configured || !preparationEnabled}
            onChange={(event) => void save(event.target.checked)} />
          <span className="dashboard-switch-track" aria-hidden="true" />
        </span>
      </label>
      {unavailable && <p id="dashboard-auto-send-requirement" className="dashboard-auto-send-requirement">
        {data.configured ? "Enable automatic reply preparation first." : "Configure an authorized test number first."}
      </p>}
      <div className="dashboard-auto-send-controls">
        <p>Pause future automatic sends at any time.</p>
        <Button variant="secondary" className="dashboard-emergency-stop" disabled={saving}
          onClick={() => void save("stop")}>
          <StopCircleIcon size={18} aria-hidden="true" />
          Emergency stop
        </Button>
      </div>
      {saving && <p role="status">Saving sending preference…</p>}
      {saveError && <p role="alert">{saveError}</p>}
    </div>
    <section className="dashboard-feedback-body dashboard-auto-send-history"
      aria-labelledby="dashboard-auto-send-history-title">
      <header className="dashboard-auto-send-controls">
        <h3 id="dashboard-auto-send-history-title">Automatic sending activity</h3>
        <Button variant="quiet" disabled={saving || loading} onClick={reload}>
          <ArrowClockwiseIcon size={16} aria-hidden="true" />
          Refresh activity
        </Button>
      </header>
      {error && <p role="alert">{error}</p>}
      {loading && <p role="status">Loading activity…</p>}
      {data && data.activity.length === 0 && <div className="dashboard-auto-send-empty">
        <ClockCounterClockwiseIcon size={20} aria-hidden="true" />
        <p>No automatic sending activity yet.</p>
      </div>}
      {data && data.activity.length > 0 && <ol className="dashboard-auto-send-activity">
        {data.activity.map((entry) => <li key={entry.id}>
          <div>
            <strong>{outcomes[entry.outcome] ?? "Automatic sending event"}</strong>
            <p>
              <time dateTime={entry.createdAt}>{date.format(new Date(entry.createdAt))}</time>
              {entry.deliveryStatus && <> · WhatsApp: {entry.deliveryStatus}</>}
            </p>
          </div>
          {entry.conversationId && <Link to={`/conversations/${entry.conversationId}`}>Open conversation</Link>}
        </li>)}
      </ol>}
    </section>
  </Card>;
}
