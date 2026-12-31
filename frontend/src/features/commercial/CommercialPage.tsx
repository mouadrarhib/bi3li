import {
  ArrowRightIcon, CalendarBlankIcon, CaretDownIcon, CheckCircleIcon, ClockIcon, FunnelSimpleIcon,
  ListChecksIcon, WarningCircleIcon, WhatsappLogoIcon,
} from "@phosphor-icons/react";
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import { Alert } from "../../components/ui/Feedback";
import { Button } from "../../components/ui/Button";
import { Spinner } from "../../components/ui/Spinner";
import { WorkspaceSidebar } from "../../components/workspace/WorkspaceSidebar";
import { useWorkspaceRealtime } from "../../components/workspace/realtimeContext";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { reasonLabels } from "../conversations/actionTarget";
import { isConversationId, listAccounts, listLabels } from "../conversations/api";
import { accountName } from "../conversations/presentation";
import { useCursorPages } from "../conversations/useCursorPages";
import { loadVehicles } from "../resources/api";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { actionTypes, loadActions, priorities, priorityKeys, stages, type CommercialAction } from "./api";
import { CommercialActivity } from "./CommercialActivity";
import { periods } from "./reportingApi";
import "./commercial.css";

const dateFormat = new Intl.DateTimeFormat("fr-MA", {
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Africa/Casablanca",
});
const priorityIcons = { overdue: WarningCircleIcon, today: ClockIcon, undated: ListChecksIcon, upcoming: CalendarBlankIcon };
const scrollKey = "bi3li.pilotage.scroll";

function readScope(params: URLSearchParams) {
  const scope = new URLSearchParams();
  for (const name of ["account_id", "label_id", "model_id", "sales_stage", "action_type"]) {
    const value = params.get(name);
    if (value && (name === "sales_stage" ? Object.hasOwn(stages, value)
      : name === "action_type" ? Object.hasOwn(actionTypes, value) : isConversationId(value))) {
      scope.set(name, value);
    }
  }
  return scope;
}

function readPosition(key: string, user: string) {
  try {
    const value = JSON.parse(sessionStorage.getItem(scrollKey) ?? "null");
    if (value?.key === key && value.user === user && Number.isFinite(value.top) &&
      Number.isSafeInteger(value.depth) && value.depth > 0) {
      return { top: Number(value.top), depth: Number(value.depth), filtersOpen: value.filtersOpen === true };
    }
  } catch { /* Storage can be disabled. */ }
}

type Option = readonly [string, string];
function Filter({ label, value, options, placeholder, changed, loading, error, reload }: {
  label: string; value: string; options: readonly Option[]; placeholder: string;
  changed: (value: string) => void; loading?: boolean; error?: string; reload?: () => void;
}) {
  const id = useId();
  return <div className="commercial-filter">
    <label htmlFor={id}>{label}</label>
    <select id={id} value={value} onChange={(event) => changed(event.target.value)}>
      <option value="">{loading ? "Chargement…" : placeholder}</option>
      {value && !options.some(([id]) => id === value) && <option value={value}>Sélection actuelle</option>}
      {options.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
    </select>
    {error && <button className="commercial-retry-filter" type="button" onClick={reload}
      aria-label={`Recharger le filtre ${label}`}>Options indisponibles · Réessayer</button>}
  </div>;
}

function ActionRow({ action, search, remember }: {
  action: CommercialAction; search: string; remember: () => void;
}) {
  const type = actionTypes[action.type];
  const reason = action.title || action.reasons.map((item) =>
    Object.hasOwn(reasonLabels, item) ? reasonLabels[item] : "Intervention du conseiller").join(" · ");
  const projectVehicles = action.project?.vehicles ?? [];
  const vehicles = (action.vehicleId ? projectVehicles.filter(({ id }) => id === action.vehicleId) : projectVehicles)
    .map(({ model }) => model).filter(Boolean);
  const query = new URLSearchParams({ action: action.control, record: action.recordId });
  return <li>
    <Link className="commercial-row" to={`/conversations/${action.conversationId}?${query}`}
      state={{ pilotageSearch: search }} onClick={remember}>
      <div className="commercial-row-main">
        <span className="commercial-type">{type}</span>
        <strong dir="auto">{reason || type}</strong>
        {action.blocked && <span className="commercial-blocked">
          <WarningCircleIcon size={16} aria-hidden="true" /> Rappel bloqué · {
            action.blocked === "permission_refused" ? "Autorisation refusée" : "Autorisation non renseignée"
          }
        </span>}
      </div>
      <div className="commercial-row-person">
        <strong dir="auto">{action.customer}</strong>
        <span><WhatsappLogoIcon size={16} aria-hidden="true" /><bdi>{action.account}</bdi></span>
      </div>
      <div className="commercial-row-project">
        {action.project && <>
          <span>Projet · {stages[action.project.stage ?? "unassigned"]}</span>
          {vehicles.length > 0 && <strong dir="auto">{[...new Set(vehicles)].join(", ")}</strong>}
        </>}
      </div>
      <div className="commercial-row-date">
        {action.due ? <time dateTime={action.due}>{dateFormat.format(new Date(action.due))}</time> : <span>Sans échéance</span>}
        <ArrowRightIcon size={18} aria-hidden="true" />
      </div>
    </Link>
  </li>;
}

export function CommercialPage() {
  const { state, expireSession } = useAuth();
  return state.status === "authenticated"
    ? <CommercialQueue key={state.user.id} user={state.user.id} name={state.user.full_name} onExpired={expireSession} />
    : null;
}

function CommercialQueue({ user, name, onExpired }: { user: string; name: string; onExpired: () => void }) {
  const location = useLocation();
  const [params, setParams] = useSearchParams();
  const scope = readScope(params);
  const scopeKey = scope.toString();
  const activity = params.get("view") === "activity";
  const period = (Object.keys(periods) as (keyof typeof periods)[]).find((period) => period === params.get("period"))
    ?? "last_7_days";
  const reportingScope = new URLSearchParams(scope);
  reportingScope.delete("action_type");
  const account = scope.get("account_id") ?? "";
  const scroll = useRef<HTMLElement>(null);
  const [restore] = useState(() => ({ key: location.key, position: readPosition(location.key, user) }));
  const restored = useRef(false);
  const position = restore.key === location.key ? restore.position : undefined;
  const [filtersOpen, setFiltersOpen] = useState(restore.position?.filtersOpen ?? false);
  const filtersId = useId();
  const [catalogVersion, setCatalogVersion] = useState(0);
  const [labelVersion, setLabelVersion] = useState(0);
  const [reportVersion, setReportVersion] = useState(0);
  const load = useCallback((cursor: string | null, signal: AbortSignal) => loadActions(scopeKey, cursor, signal), [scopeKey]);
  const onError = useCallback((error: unknown) => {
    if (error instanceof ApiError && error.status === 401) onExpired();
  }, [onExpired]);
  const queue = useCursorPages(scopeKey, load, onError, undefined, position?.depth, !activity);
  const { refresh, snapshot } = queue;
  const refreshView = useCallback(() => {
    if (activity) setReportVersion((version) => version + 1);
    else refresh();
  }, [activity, refresh]);
  const connected = useWorkspaceRealtime((changes) => {
    if (!changes) setCatalogVersion((version) => version + 1);
    if (!changes || changes.labelCatalog || changes.conversations.size > 0 ||
        changes.fiches.size > 0 || changes.assistance.size > 0) refreshView();
    if (changes?.labelCatalog) setLabelVersion((version) => version + 1);
  });

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === "visible") refreshView();
    };
    const interval = window.setInterval(onVisible, 60_000);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refreshView]);

  useLayoutEffect(() => {
    if (!scroll.current || !snapshot || restored.current) return;
    if (position) scroll.current.scrollTop = position.top;
    restored.current = true;
  }, [position, snapshot]);

  const accounts = useLibraryQuery(listAccounts, onExpired, true, String(catalogVersion));
  const vehicles = useLibraryQuery(loadVehicles, onExpired, true, String(catalogVersion));
  const loadLabels = useCallback((signal: AbortSignal) => listLabels(account, signal), [account]);
  const labels = useLibraryQuery(loadLabels, onExpired, true, `${catalogVersion}:${labelVersion}`);

  function change(key: string, value: string) {
    const next = reportingParams();
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next);
    scroll.current?.scrollTo({ top: 0 });
  }

  function reportingParams() {
    const next = new URLSearchParams(params);
    next.delete("metric");
    next.delete("bucket");
    return next;
  }

  function viewLink(showActivity: boolean) {
    const next = reportingParams();
    if (showActivity) next.set("view", "activity");
    else next.delete("view");
    return { pathname: "/pilotage", search: next.toString() };
  }

  function remember() {
    try {
      sessionStorage.setItem(scrollKey, JSON.stringify({ key: location.key, user,
        top: scroll.current?.scrollTop ?? 0, depth: snapshot?.depth ?? 1, filtersOpen }));
    } catch { /* Navigation remains available without storage. */ }
  }

  const counts = snapshot?.context;
  const items = snapshot?.items ?? [];
  const filterCount = activity ? reportingScope.size : scope.size;
  return <div className="workspace-shell commercial-shell" lang="fr">
    <WorkspaceSidebar name={name} active="commercial" />
    <main className="commercial-main" ref={scroll}>
      <div className="commercial-content">
        <header className="commercial-header">
          <div className="commercial-kicker"><ListChecksIcon size={18} aria-hidden="true" /> Pilotage commercial</div>
          <h1>{activity ? "Activité commerciale" : "À traiter"}</h1>
          <p>{activity ? "Suivez les échanges, les projets et les ventes enregistrées."
            : "Retrouvez les actions à suivre dans vos conversations WhatsApp."}</p>
        </header>
        <nav className="commercial-views" aria-label="Vues du pilotage">
          <Link to={viewLink(false)} aria-current={!activity ? "page" : undefined}>À traiter</Link>
          <Link to={viewLink(true)} aria-current={activity ? "page" : undefined}>Activité commerciale</Link>
        </nav>

        <section className="commercial-filters" aria-label="Filtres du pilotage" data-open={filtersOpen}>
          <div className="commercial-filter-heading">
            <h2><FunnelSimpleIcon size={19} aria-hidden="true" /> Filtres
              {filterCount > 0 && <span className="commercial-filter-count">{filterCount}</span>}</h2>
            <button className="commercial-filter-toggle" type="button" aria-expanded={filtersOpen}
              aria-controls={filtersId} onClick={() => setFiltersOpen(!filtersOpen)}>
              <FunnelSimpleIcon size={19} aria-hidden="true" /> Filtres
              {filterCount > 0 && <span className="commercial-filter-count">{filterCount}</span>}
              <CaretDownIcon className="commercial-filter-caret" size={16} aria-hidden="true" />
            </button>
            {filterCount > 0 && <Button variant="quiet" onClick={() => {
              const next = reportingParams();
              for (const key of (activity ? reportingScope : scope).keys()) next.delete(key);
              setParams(next);
              scroll.current?.scrollTo({ top: 0 });
            }}>Réinitialiser</Button>}
          </div>
          <div className="commercial-filter-grid" id={filtersId}>
            <Filter label="Compte WhatsApp" value={account} {...accounts} placeholder="Tous les comptes"
              options={accounts.data?.map((item) => [item.id, accountName(item)]) ?? []}
              changed={(value) => change("account_id", value)} />
            <Filter label="Étiquette" value={scope.get("label_id") ?? ""} {...labels} placeholder="Toutes les étiquettes"
              options={labels.data?.filter(({ kind }) => kind === "custom").map(({ id, name }) => [id, name]) ?? []}
              changed={(value) => change("label_id", value)} />
            <Filter label="Modèle" value={scope.get("model_id") ?? ""} {...vehicles} placeholder="Tous les modèles"
              options={vehicles.data?.map(({ id, make, model }) => [id, `${make} ${model}`.trim()]) ?? []}
              changed={(value) => change("model_id", value)} />
            <Filter label="Étape de vente" value={scope.get("sales_stage") ?? ""} placeholder="Toutes les étapes"
              options={Object.entries(stages)} changed={(value) => change("sales_stage", value)} />
            {!activity && <Filter label="Type d’action" value={scope.get("action_type") ?? ""} placeholder="Tous les types"
              options={Object.entries(actionTypes)} changed={(value) => change("action_type", value)} />}
          </div>
        </section>

        {activity ? <CommercialActivity filters={reportingScope.toString()} period={period}
          start={params.get("start_date") ?? ""} end={params.get("end_date") ?? ""}
          selectedMetric={params.get("metric")} selectedBucket={params.get("bucket")} search={location.search}
          version={reportVersion} onExpired={onExpired} onError={onError}
          changePeriod={(period, dates) => {
            const next = reportingParams();
            next.set("period", period);
            if (dates) {
              next.set("start_date", dates.start);
              next.set("end_date", dates.end);
            } else if (period !== "custom") {
              next.delete("start_date");
              next.delete("end_date");
            }
            setParams(next);
          }}
          select={(entry) => {
            const next = reportingParams();
            if (entry) {
              next.set("metric", entry.metric);
              if (entry.bucket) next.set("bucket", entry.bucket);
            }
            setParams(next, { replace: true });
          }} /> : <>
        <div className="commercial-overview" aria-label="Échéances">
          {priorityKeys.map((priority) => {
            const Icon = priorityIcons[priority];
            return <a key={priority} href={`#queue-${priority}`} className="commercial-summary" data-priority={priority}
              onClick={(event) => {
                event.preventDefault();
                const heading = document.getElementById(`queue-${priority}`);
                heading?.focus({ preventScroll: true });
                heading?.scrollIntoView({ block: "start" });
              }}>
              <span><Icon size={18} aria-hidden="true" /> {priorities[priority]}</span>
              {counts ? <strong aria-live="polite">{counts.byPriority[priority]}</strong> :
                <strong aria-label="Nombre indisponible">—</strong>}
            </a>;
          })}
        </div>

        <div className="commercial-list-header">
          <h2>File d’actions {counts && <small aria-live="polite">{counts.total} {counts.total === 1 ? "action" : "actions"}</small>}</h2>
          <span>Heure de Casablanca</span>
        </div>
        {!connected && <p className="commercial-sync" role="status">Synchronisation en cours de connexion…</p>}
        {queue.error ? <Alert tone="error">
          {snapshot ? "Actualisation impossible. Les derniers résultats peuvent être périmés." : "Impossible de charger les actions."}
          <Button variant="quiet" onClick={refresh}>Réessayer</Button>
        </Alert> : !snapshot && <p className="commercial-loading" role="status"><Spinner /> Chargement des actions…</p>}
        {counts?.total === 0 && !queue.error && <div className="commercial-empty">
          <CheckCircleIcon size={28} aria-hidden="true" />
          <strong>Aucune action à traiter</strong>
          <p>{scopeKey ? "Aucun résultat pour les filtres sélectionnés." : "Les actions de vos conversations apparaîtront ici."}</p>
        </div>}
        {(snapshot ? priorityKeys : []).map((priority) => {
          const rows = items.filter((item) => item.priority === priority);
          const total = counts?.byPriority[priority];
          return <section className="commercial-group" key={priority} data-priority={priority}
            aria-labelledby={`queue-${priority}`}>
            <h3 id={`queue-${priority}`} tabIndex={-1}>{priorities[priority]} {total !== undefined && <span>{total}</span>}</h3>
            {rows.length > 0 ? <ul>{rows.map((action) => <ActionRow key={action.id}
              action={action} search={location.search} remember={remember} />)}</ul>
              : <p>{total !== undefined && total > 0
                ? "Ces actions se trouvent dans les résultats suivants." : "Aucune action."}</p>}
          </section>;
        })}
        {snapshot?.next && <div className="commercial-more">
          <Button variant="secondary" onClick={queue.more} loading={queue.loadingMore} loadingLabel="Chargement…">
            Afficher plus d’actions
          </Button>
        </div>}
        </>}
      </div>
    </main>
  </div>;
}
