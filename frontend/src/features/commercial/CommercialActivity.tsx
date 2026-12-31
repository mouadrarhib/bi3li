import { ArrowRightIcon } from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Alert } from "../../components/ui/Feedback";
import { Button } from "../../components/ui/Button";
import { Spinner } from "../../components/ui/Spinner";
import { useCursorPages } from "../conversations/useCursorPages";
import { LibraryDialog } from "../resources/LibraryDialog";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import {
  activityMetrics, calendarDay, currentMetrics, dimensions, loadDrilldown,
  loadSummary, periods, type Metric,
} from "./reportingApi";

const number = new Intl.NumberFormat("fr-MA");
const localDate = new Intl.DateTimeFormat("fr-MA", { dateStyle: "medium", timeZone: "Africa/Casablanca" });
const calendarDate = new Intl.DateTimeFormat("fr-MA", { dateStyle: "medium", timeZone: "UTC" });

type Indicator = { metric: Metric; label: string; bucket?: string; count?: number };
type Selection = Pick<Indicator, "metric" | "bucket" | "label">;

function indicators<K extends Metric>(labels: Partial<Record<K, string>>, counts?: Partial<Record<K, number>>): Indicator[] {
  return (Object.keys(labels) as K[]).map((metric) => ({ metric, label: labels[metric]!, count: counts?.[metric] }));
}

function breakdown<K extends string>(metric: Metric, labels: Record<K, string>, counts?: Record<K, number>): Indicator[] {
  return (Object.keys(labels) as K[]).map((bucket) => ({ metric, bucket, label: labels[bucket], count: counts?.[bucket] }));
}

function IndicatorList({ entries, open, bars = false }: {
  entries: Indicator[]; open: (entry: Indicator) => void; bars?: boolean;
}) {
  const max = Math.max(1, ...entries.map(({ count }) => count ?? 0));
  return <ul className={bars ? "activity-indicators activity-indicators--bars" : "activity-indicators"}>
    {entries.map((entry) => <li key={`${entry.metric}:${entry.bucket ?? ""}`}>
      <button type="button" disabled={entry.count === undefined} onClick={() => open(entry)}>
        <span>
          <bdi>{entry.label}</bdi>
          {bars && entry.count !== undefined && <span className="activity-bar" aria-hidden="true">
            <span style={{ inlineSize: `${100 * entry.count / max}%` }} />
          </span>}
        </span>
        {entry.count === undefined ? <strong aria-label="Nombre indisponible">—</strong> :
          <strong>{number.format(entry.count)}</strong>}
        <ArrowRightIcon size={16} aria-hidden="true" />
      </button>
    </li>)}
  </ul>;
}

function Drilldown({ selection, scope, search, version, onError, close }: {
  selection: Selection; scope: string; search: string; version: number;
  onError: (error: unknown) => void; close: () => void;
}) {
  const { metric, bucket } = selection;
  const load = useCallback((cursor: string | null, signal: AbortSignal) => {
    const filters = new URLSearchParams(scope);
    if (bucket) filters.set("bucket", bucket);
    return loadDrilldown(metric, filters.toString(), cursor, signal);
  }, [bucket, metric, scope]);
  const { snapshot, refresh, error, more, loadingMore } = useCursorPages(scope, load, onError);
  const previous = useRef(version);
  useEffect(() => {
    if (previous.current === version) return;
    previous.current = version;
    refresh();
  }, [refresh, version]);
  return <LibraryDialog title={selection.label} close={close} closeLabel="Fermer le détail" lang="fr"
    className="activity-drilldown">
    <div className="library-dialog-body">
      {error ? <Alert tone="error">Impossible d’actualiser le détail.
        <Button variant="quiet" onClick={refresh}>Réessayer</Button>
      </Alert> : !snapshot && <p className="commercial-loading" role="status"><Spinner /> Chargement du détail…</p>}
      {snapshot && <>
        {snapshot.context && <p className="activity-total" aria-live="polite">
          {number.format(snapshot.context.total)} au total
        </p>}
        {!snapshot.items.length && <p>Aucun résultat dans ce périmètre.</p>}
        <ul className="activity-records">
          {snapshot.items.map((item) => {
            const details = <>
              <span><strong dir="auto">{item.customer}</strong>
                <small dir="auto">{[item.account, item.label, item.date && localDate.format(new Date(item.date))]
                  .filter(Boolean).join(" · ")}</small>
                {!item.path && <small>Conversation indisponible</small>}
              </span>
              {metric === "unread_messages" && <span>{number.format(item.count)} non lu{item.count !== 1 && "s"}</span>}
              {item.path && <ArrowRightIcon size={17} aria-hidden="true" />}
            </>;
            return <li key={item.id}>{item.path
              ? <Link to={item.path} state={{ pilotageSearch: search }}>{details}</Link>
              : <div>{details}</div>}
            </li>;
          })}
        </ul>
        {snapshot.next && <Button variant="secondary" onClick={more} loading={loadingMore}
          loadingLabel="Chargement…">Afficher plus de résultats</Button>}
      </>}
    </div>
  </LibraryDialog>;
}

export function CommercialActivity({ filters, period, start, end, selectedMetric, selectedBucket, search, version,
  onExpired, onError, changePeriod, select }: {
  filters: string; period: keyof typeof periods; start: string; end: string;
  selectedMetric?: string | null; selectedBucket?: string | null; search: string; version: number;
  onExpired: () => void; onError: (error: unknown) => void;
  changePeriod: (period: keyof typeof periods, dates?: { start: string; end: string }) => void;
  select: (entry?: Indicator) => void;
}) {
  const [dateError, setDateError] = useState(false);
  const params = new URLSearchParams(filters);
  const valid = period !== "custom" || (calendarDay(start) && calendarDay(end) && start <= end);
  // Keep current-state metrics available while the user is still entering dates.
  params.set("period", valid ? period : "last_7_days");
  if (period === "custom" && valid) {
    params.set("start_date", start);
    params.set("end_date", end);
  }
  const scope = params.toString();
  const load = useCallback((signal: AbortSignal) => loadSummary(scope, signal), [scope]);
  const report = useLibraryQuery(load, onExpired);
  const lastVersion = useRef(version);
  const { reload } = report;
  useEffect(() => {
    if (lastVersion.current === version) return;
    lastVersion.current = version;
    reload();
  }, [reload, version]);
  const data = report.data;
  const historical = [
    ...indicators(activityMetrics, valid ? data?.activity : undefined),
    ...breakdown("outcomes", dimensions.outcomes, valid ? data?.outcomes : undefined),
  ];
  const current = [...indicators(currentMetrics, data?.current), ...breakdown("documents", dimensions.documents, data?.documents)];
  const payments = breakdown("payment_methods", dimensions.payment_methods, data?.paymentMethods);
  const pipeline = breakdown("sales_stages", dimensions.sales_stages, data?.salesStages);
  const vehicles: Indicator[] = data?.vehicles.map(({ bucket, label, count }) => ({
    metric: "vehicle_interests", bucket, count,
    label: bucket === "unknown" ? "Modèle non renseigné" :
      bucket.startsWith("unresolved:") ? `${label ?? bucket.slice(11)} · Hors catalogue ou ambigu` : label ?? "Modèle indisponible",
  })) ?? [];
  const selected = [...historical, ...current, ...payments, ...pipeline, ...vehicles].find(
    ({ metric, bucket }) => metric === selectedMetric && (bucket ?? null) === selectedBucket,
  );

  function applyDates(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const start = String(fields.get("from") ?? ""), end = String(fields.get("to") ?? "");
    const invalid = !calendarDay(start) || !calendarDay(end) || start > end;
    setDateError(invalid);
    if (!invalid) changePeriod("custom", { start, end });
  }

  return <>
    <div className="activity-range">
      <label>Période d’activité
        <select value={period} onChange={(event) => {
          const value = event.target.value;
          if (Object.hasOwn(periods, value)) {
            setDateError(false);
            changePeriod(value as keyof typeof periods);
          }
        }}>
          {Object.entries(periods).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      {period === "custom" && <form onSubmit={applyDates} key={`${start}:${end}`}>
        <label>Du<input name="from" type="date" required defaultValue={start} /></label>
        <label>Au<input name="to" type="date" required defaultValue={end} /></label>
        <Button type="submit" variant="secondary">Appliquer</Button>
      </form>}
      {dateError && <Alert tone="error">Indiquez une date de début antérieure ou égale à la date de fin.</Alert>}
      <span>Calendrier de Casablanca</span>
    </div>
    {!valid && <p className="commercial-sync" role="status">Sélectionnez les deux dates pour afficher l’activité.</p>}
    {report.error && <Alert tone="error">Activité commerciale indisponible.
      <Button variant="quiet" onClick={report.reload}>Réessayer</Button>
    </Alert>}
    {valid && report.loading && <p className="commercial-loading" role="status"><Spinner /> Chargement des indicateurs…</p>}
    <div className="activity-sections">
      <section className="activity-panel">
        <h2>Activité sur la période</h2>
        {valid && data && <p>{calendarDate.format(new Date(data.start))} – {calendarDate.format(new Date(data.end))}</p>}
        <IndicatorList entries={historical} open={select} />
        <p>Les ventes correspondent aux étapes saisies manuellement dans la fiche client.</p>
      </section>
      <section className="activity-panel">
        <h2>Situation actuelle</h2>
        <p>Indépendante de la période sélectionnée.</p>
        <IndicatorList entries={current} open={select} />
      </section>
      <section className="activity-panel">
        <h2>Pipeline commercial</h2>
        <p>Projets actifs, hors ventes enregistrées et perdues.</p>
        <IndicatorList entries={pipeline} open={select} bars />
      </section>
      <section className="activity-panel">
        <h2>Modes de paiement</h2>
        <p>Un mode par projet actif ; « mixte » si plusieurs modes sont connus.</p>
        <IndicatorList entries={payments} open={select} bars />
      </section>
      <section className="activity-panel">
        <h2>Intérêts par véhicule</h2>
        <p>Un projet peut être compté pour plusieurs modèles.</p>
        {data ? vehicles.length ? <IndicatorList entries={vehicles} open={select} bars /> :
          <p>Aucun intérêt véhicule dans ce périmètre.</p> : <p>Répartition indisponible.</p>}
      </section>
    </div>
    {selected && valid && <Drilldown key={`${selected.metric}:${selected.bucket ?? ""}:${scope}`}
      selection={selected} scope={scope} search={search} close={() => select()} version={version} onError={onError} />}
  </>;
}
