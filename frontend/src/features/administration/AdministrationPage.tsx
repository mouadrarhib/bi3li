import { useEffect, useId, useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router";
import { Alert, Card } from "../../components/ui/Feedback";
import { Button } from "../../components/ui/Button";
import { Checkbox } from "../../components/ui/Checkbox";
import { Spinner } from "../../components/ui/Spinner";
import { WorkspaceSidebar } from "../../components/workspace/WorkspaceSidebar";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { getAdministration, publishPrice, saveAccount, saveGlobal } from "./api";
import type { Budget, Bucket, Limits, Snapshot } from "./api";
import "../dashboard/dashboard.css";
import "./administration.css";

const dollars = new Intl.NumberFormat(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 9 });
const usd = (amount: number) => dollars.format(amount / 1e9);
const label = (value: string) => value.replaceAll("_", " ");
const budgetInput = (amount: number | null) => amount === null
  ? "" : (amount / 1e9).toFixed(9).replace(/\.?0+$/, "");

function toUnits(value: FormDataEntryValue | null, decimals: number): number | null {
  const input = typeof value === "string" ? value.trim() : "";
  if (!input) return null;
  const [whole, fraction = ""] = input.split(".");
  if (!/^(?:\d+)(?:\.\d+)?$/.test(input) || fraction.length > decimals) {
    throw new RangeError(`Use a positive amount or zero, with up to ${decimals} decimal places.`);
  }
  const units = Number(whole) * 10 ** decimals + Number(fraction.padEnd(decimals, "0"));
  if (!Number.isSafeInteger(units)) throw new RangeError("The amount is too large.");
  return units;
}

function BudgetValue({ title, value }: { title: string; value: Budget }) {
  return <div>
    <dt>{title}</dt>
    <dd>{value.remaining === null ? "No separate limit" : `${usd(value.remaining)} remaining`}</dd>
    <dd className="admin-muted">{usd(value.booked)} booked{value.limit === null ? "" : ` of ${usd(value.limit)}`}</dd>
    {value.alert !== null && <dd className="admin-alert">{value.alert}% budget alert</dd>}
  </div>;
}

type Save = (action: () => Promise<unknown>) => Promise<void>;

function BudgetEditor({ daily, monthly, active, field, busy, save }: {
  daily: Budget; monthly: Budget; active: boolean; field: string; busy: boolean;
  save: (settings: Limits, checked: boolean) => Promise<void>;
}) {
  const [error, setError] = useState<string>();
  const id = useId();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const daily_limit = toUnits(form.get("daily"), 9);
      const monthly_limit = toUnits(form.get("monthly"), 9);
      setError(undefined);
      void save({ daily_limit, monthly_limit }, form.has("active"));
    } catch (err) {
      setError(err instanceof RangeError ? err.message : "Enter valid budgets.");
    }
  }
  return <form className="admin-form" onSubmit={submit}>
    <dl className="admin-grid"><BudgetValue title="Today · UTC" value={daily} />
      <BudgetValue title="This month · UTC" value={monthly} /></dl>
    <label htmlFor={`${id}-daily`}>Daily limit (USD)
      <input className="ui-input" id={`${id}-daily`} name="daily" inputMode="decimal"
        defaultValue={budgetInput(daily.limit)} /></label>
    <label htmlFor={`${id}-monthly`}>Monthly limit (USD)
      <input className="ui-input" id={`${id}-monthly`} name="monthly" inputMode="decimal"
        defaultValue={budgetInput(monthly.limit)} /></label>
    <Checkbox label={field} name="active" defaultChecked={active} />
    {error && <p role="alert">{error}</p>}
    <Button type="submit" loading={busy}>Save budget and availability</Button>
  </form>;
}

function PriceEditor({ data, busy, save }: { data: Snapshot; busy: boolean; save: Save }) {
  const [error, setError] = useState<string>();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const model = String(form.get("model") ?? "").trim();
      const cached_input = toUnits(form.get("cached"), 3);
      const uncached_input = toUnits(form.get("uncached"), 3);
      const output = toUnits(form.get("output"), 3);
      if (!model || cached_input === null || !uncached_input || !output || cached_input > uncached_input) {
        throw new RangeError("Enter a model and valid rates for all three token classes.");
      }
      setError(undefined);
      void save(() => publishPrice({ model, cached_input, uncached_input, output }));
    } catch (err) {
      setError(err instanceof RangeError ? err.message : "Enter valid prices.");
    }
  }
  return <form className="admin-form" onSubmit={submit}>
    <p>Prices are in USD per million tokens. A new version applies to future requests only.</p>
    <label>Model<input className="ui-input" name="model" defaultValue={data.model ?? ""} required maxLength={128} /></label>
    <label>Cached input<input className="ui-input" name="cached" inputMode="decimal"
      defaultValue={data.price ? data.price.cached / 1000 : ""} required /></label>
    <label>Uncached input<input className="ui-input" name="uncached" inputMode="decimal"
      defaultValue={data.price ? data.price.uncached / 1000 : ""} required /></label>
    <label>Output<input className="ui-input" name="output" inputMode="decimal"
      defaultValue={data.price ? data.price.output / 1000 : ""} required /></label>
    {error && <p role="alert">{error}</p>}
    <Button type="submit" loading={busy}>Publish price version</Button>
  </form>;
}

function UsageList({ items }: { items: Bucket[] }) {
  if (!items.length) return <p>No AI attempts recorded for this period.</p>;
  return <ul className="admin-list">
    {items.map((item) => <li key={item.label}>
      <strong>{label(item.label)}</strong>
      <span>{usd(item.estimated)} estimated · {usd(item.booked)} booked · {item.attempts} requests</span>
    </li>)}
  </ul>;
}

export function AdministrationPage() {
  const { state } = useAuth();
  const [data, setData] = useState<Snapshot>();
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const [account, setAccount] = useState("");
  const [history, setHistory] = useState<"daily" | "monthly">("daily");
  useEffect(() => {
    const controller = new AbortController();
    void getAdministration(controller.signal).then((snapshot) => {
      if (!controller.signal.aborted) setData(snapshot);
    }).catch(() => {
      if (!controller.signal.aborted) {
        setData(undefined);
        setError("Couldn’t load the private administration section.");
      }
    });
    return () => controller.abort();
  }, [revision]);

  async function save(action: () => Promise<unknown>) {
    setBusy(true);
    setError(undefined);
    setNotice(undefined);
    try {
      await action();
      setNotice("Saved.");
      setRevision((value) => value + 1);
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setError(err.detail ?? "Sign in again with your authenticator.");
      } else {
        setError(err instanceof ApiError && err.status === 409 && err.detail ? err.detail : "Couldn’t save the settings.");
      }
    } finally {
      setBusy(false);
    }
  }

  if (state.status !== "authenticated") return null;
  const selected = data?.accounts.find((user) => user.id === account);
  return <div className="dashboard workspace-shell">
    <WorkspaceSidebar name={state.user.full_name} active="administration" />
    <main className="dashboard-main">
      <div className="dashboard-content administration">
        <header className="dashboard-heading">
          <h1>Administration</h1>
          <p>Private platform settings and DeepSeek usage.</p>
          <Link to="/operations">Operations and recovery</Link>
        </header>
        {notice && <p role="status">{notice}</p>}
        {error && <Alert tone="error">{error}</Alert>}
        {!data && !error && <Spinner label="Loading administration" />}
        {!data && error && <Button onClick={() => { setError(undefined); setRevision((value) => value + 1); }}>Try again</Button>}
        {data && <>
          <section className="admin-pane" aria-labelledby="ai-overview">
            <h2 id="ai-overview">AI expenditure</h2>
            <Card className="admin-card">
              <dl className="admin-grid">
                <div><dt>Estimated total</dt><dd className="admin-figure">{usd(data.total.estimated)}</dd></div>
                <div><dt>Booked against budgets</dt><dd className="admin-figure">{usd(data.total.booked)}</dd></div>
                <div><dt>Requests</dt><dd>{data.total.attempts} · {data.total.unknown} with no usage reported</dd></div>
                <div><dt>Reported tokens</dt><dd>{data.total.input.toLocaleString()} input · {data.total.output.toLocaleString()} output</dd></div>
              </dl>
              <p>{data.total.incomplete} requests have no reliable cost estimate. Their reservations remain booked.</p>
            </Card>
          </section>

          <div className="admin-grid">
            <section className="admin-pane" aria-labelledby="ai-policy">
              <h2 id="ai-policy">Platform budget</h2>
              <Card className="admin-card">
                <p>{data.enabled ? "Platform processing allowed" : "Platform processing paused"}</p>
                <BudgetEditor key={JSON.stringify([data.dailyBudget.limit, data.monthlyBudget.limit, data.enabled])}
                  daily={data.dailyBudget} monthly={data.monthlyBudget} active={data.enabled} busy={busy}
                  field="Allow AI processing" save={(limits, enabled) => save(() => saveGlobal({ ...limits, enabled }))} />
              </Card>
            </section>
            <section className="admin-pane" aria-labelledby="ai-provider">
              <h2 id="ai-provider">Provider</h2>
              <Card className="admin-card">
                <p>DeepSeek · {data.model ?? "Not configured"} · {data.providerEnabled ? "Enabled on server" : "Disabled on server"}</p>
                <p>{data.latency === null ? "No measured provider latency" : `${data.latency.toLocaleString()} ms mean provider latency`}</p>
                {data.outcomes.length > 0 && <ul className="admin-list">
                  {data.outcomes.map(({ name, count }) => <li key={name}><span>{label(name)}</span><strong>{count}</strong></li>)}
                </ul>}
                <details>
                  <summary>Pricing {data.price ? `· version ${data.price.id}` : "· not configured"}</summary>
                  {data.price && <p>Published {new Date(data.price.createdAt).toLocaleDateString()}.</p>}
                  <PriceEditor key={data.price?.id ?? "new"} data={data} busy={busy} save={save} />
                </details>
              </Card>
            </section>
          </div>

          <section className="admin-pane" aria-labelledby="ai-extraction">
            <h2 id="ai-extraction">Extraction processing</h2>
            <Card className="admin-card">
              {data.extractionIncidents.length === 0 ? <p>No extraction issues recorded.</p> : <>
                <p>Review the source in Client Fiche. Rejected operations were not applied.</p>
                <ul className="admin-list">
                  {data.extractionIncidents.map((incident, index) => (
                    <li key={`${incident.messageId}-${index}`}>
                      <details>
                        <summary>{label(incident.outcome)} · {new Date(incident.occurredAt).toLocaleString()}</summary>
                        <p>Conversation: {incident.conversationId}</p>
                        <p>Message: {incident.messageId}</p>
                        <p>{incident.issueCodes.join(", ")}</p>
                      </details>
                    </li>
                  ))}
                </ul>
              </>}
            </Card>
          </section>

          <section className="admin-pane" aria-labelledby="ai-accounts">
            <h2 id="ai-accounts">Account consumption</h2>
            <Card className="admin-card">
              <ul className="admin-list">
                {data.accounts.map((user) => <li key={user.id}>
                  <div><strong dir="auto">{user.name}</strong> · <span dir="auto">{user.email}</span>
                    <p>{usd(user.estimated)} estimated · {user.paused ? "Paused" : "Allowed by account policy"}
                      {user.daily.alert !== null && ` · Daily alert ${user.daily.alert}%`}
                      {user.monthly.alert !== null && ` · Monthly alert ${user.monthly.alert}%`}</p>
                  </div>
                  <Button variant="quiet" onClick={() => setAccount(account === user.id ? "" : user.id)}
                    aria-expanded={account === user.id} aria-label={`Budget for ${user.email}`}>Budget</Button>
                  {selected?.id === user.id && <div className="admin-account-budget">
                    <p>Leave a limit blank to apply only the platform budget.</p>
                    <BudgetEditor key={JSON.stringify([user.id, user.daily.limit, user.monthly.limit, user.paused])}
                      daily={user.daily} monthly={user.monthly} active={user.paused} busy={busy} field="Pause AI for this account"
                      save={(limits, paused) => save(() => saveAccount(user.id, { ...limits, paused }))} />
                  </div>}
                </li>)}
              </ul>
            </Card>
          </section>
          <div className="admin-grid">
            <section className="admin-pane" aria-labelledby="ai-features">
              <h2 id="ai-features">Usage by feature</h2>
              <Card className="admin-card"><UsageList items={data.features} /></Card>
            </section>
            <section className="admin-pane" aria-labelledby="ai-history">
              <h2 id="ai-history">Usage history · UTC</h2>
              <Card className="admin-card">
                <label>Period <select className="ui-input" value={history}
                  onChange={(event) => setHistory(event.target.value === "monthly" ? "monthly" : "daily")}>
                  <option value="daily">Last 30 days</option>
                  <option value="monthly">Last 12 months</option>
                </select></label>
                <UsageList items={data[history]} />
              </Card>
            </section>
          </div>
        </>}
      </div>
    </main>
  </div>;
}
