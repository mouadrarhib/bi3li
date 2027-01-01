import { ArrowClockwiseIcon, ClockCounterClockwiseIcon, StopCircleIcon } from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { Button } from "../../components/ui/Button";
import { Checkbox } from "../../components/ui/Checkbox";
import { Card } from "../../components/ui/Feedback";
import { ApiError } from "../../lib/api";
import { maskedAccountNumber } from "../../lib/whatsappAccount";
import { useAuth } from "../auth/hooks/authContext";
import {
  loadAutomaticSending, loadAutomaticSendingTargets, loadProductionSending,
  setAutomaticSending, setProductionSending, stopAutomaticSending,
} from "../conversations/automaticSending";
import { libraryError, useLibraryQuery } from "../resources/useLibraryQuery";

const outcomes: Record<string, string> = {
  enabled: "Automatic sending enabled",
  production_enabled: "Production automatic sending authorized",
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
  const production = useLibraryQuery(loadProductionSending, expireSession);
  const [productionAccountId, setProductionAccountId] = useState<string>();
  const [confirmedAccountId, setConfirmedAccountId] = useState<string>();
  const productionAccount = production.data?.accounts.find((account) => account.id === productionAccountId)
    ?? production.data?.accounts.find((account) => account.authorized) ?? production.data?.accounts[0];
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

  async function save(action: boolean | "stop", productionId?: string) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setSaving(true);
    setSaveError("");
    try {
      if (action === "stop") await stopAutomaticSending(controller.signal);
      else if (productionId) await setProductionSending(productionId, action, controller.signal);
      else await setAutomaticSending(action, controller.signal, accountId);
      setConfirmedAccountId(undefined);
    } catch (error: unknown) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) expireSession();
      setSaveError(productionId && error instanceof ApiError && error.status === 403
        ? "Sign in again with your authenticator to authorize production replies."
        : libraryError(error));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) {
        reload();
        targets.reload();
        production.reload();
        setSaving(false);
      }
    }
  }

  const enabled = preparationEnabled && data?.enabled === true;
  const unavailable = data && (!data.configured || !preparationEnabled);
  const status = unavailable ? "Unavailable" : enabled ? "On" : "Off";
  const productionReady = preparationEnabled && productionAccount?.configured
    && production.data?.aiBlocker === null && !production.data.recoveryHold;

  return <Card className="dashboard-card">
    <div className="dashboard-feedback-body">
      {targets.data && targets.data.gowa.length > 0 && <label className="dashboard-batch-field">
        WhatsApp account
        <select dir="ltr" title={target === "meta" ? "Meta" : "GoWA"} value={target}
          disabled={saving} onChange={(event) => setSelected(event.target.value)}>
          {targets.data.meta && <option value="meta" title="Meta">
            {maskedAccountNumber(targets.data.metaPhone) ?? "WhatsApp number unavailable"}
          </option>}
          {targets.data.gowa.map(({ id, phone }) => <option key={id} value={id} title="GoWA">
            {maskedAccountNumber(phone) ?? "WhatsApp number unavailable"}
          </option>)}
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
        {data.configured ? "Enable automatic reply preparation first." : "Test mode requires an authorized test number."}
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
    <section className="dashboard-feedback-body dashboard-auto-send-history" aria-labelledby="dashboard-production-sending">
      <h3 id="dashboard-production-sending">Production automatic replies</h3>
      {production.loading && <p role="status">Checking production sending settings…</p>}
      {production.error && <p role="alert">Couldn’t check production sending settings.{" "}
        <Button variant="quiet" onClick={production.reload}>Retry</Button></p>}
      {production.data && <>
        {productionAccount && <label className="dashboard-batch-field">
          GoWA sending account
          <select dir="ltr" value={productionAccount.id} disabled={saving} onChange={(event) => {
            setProductionAccountId(event.target.value);
            setConfirmedAccountId(undefined);
          }}>
            {production.data.accounts.map((account) => <option key={account.id} value={account.id}>
              {maskedAccountNumber(account.phone) ?? "WhatsApp number unavailable"}
            </option>)}
          </select>
        </label>}
        <ul className="dashboard-auto-send-activity">
          <li><span><strong>DeepSeek:</strong> {production.data.aiBlocker ?? "Configured with pricing and budgets."}</span></li>
          <li><span><strong>GoWA connection:</strong> {productionAccount?.bindingVerified
            ? "Verified binding. Live connection is checked on authorization and before each send."
            : "No verified active binding for the selected account."}</span></li>
          <li><span><strong>Outbound permission:</strong> {productionAccount?.outboundEnabled
            ? "Enabled in server settings. A scoped GoWA sending key is required."
            : "Inbound or outbound transport is disabled or the device is not configured."}</span></li>
          <li><span><strong>Recipient eligibility:</strong> New customer messages within 24 hours.
            Opt-outs, human takeover and unverified destinations are excluded.</span></li>
          <li><span><strong>Owner authorization:</strong> {productionAccount?.authorized
            ? "Authorized" : "Off. Explicit confirmation and recent authenticator sign-in required."}</span></li>
        </ul>
        {productionAccount && <>
          {!productionAccount.configured && <p>Configure HTTPS, the scoped sending key, and production sending for this device.</p>}
          {!preparationEnabled && <p>Enable automatic reply preparation first.</p>}
          {production.data.recoveryHold && <p>The recovery hold blocks sending.</p>}
          {productionAccount.authorized ? (
            <div><Button variant="secondary" disabled={saving}
              onClick={() => void save(false, productionAccount.id)}>Pause production replies</Button></div>
          ) : productionReady && <>
            <Checkbox checked={confirmedAccountId === productionAccount.id} disabled={saving}
              label="I authorize automatic WhatsApp replies to eligible customers on this account."
              onChange={(event) => setConfirmedAccountId(event.target.checked ? productionAccount.id : undefined)} />
            <div><Button disabled={saving || confirmedAccountId !== productionAccount.id}
              onClick={() => void save(true, productionAccount.id)}>Authorize production replies</Button></div>
          </>}
        </>}
      </>}
    </section>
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
