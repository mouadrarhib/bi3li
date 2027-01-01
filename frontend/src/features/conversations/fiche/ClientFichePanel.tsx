import {
  CalendarCheckIcon, CarProfileIcon, CaretDownIcon, ClipboardTextIcon, IdentificationCardIcon,
  SignpostIcon, WalletIcon, type Icon,
} from "@phosphor-icons/react";
import { useEffect, useState, type ReactNode } from "react";
import { Button } from "../../../components/ui/Button";
import { Alert } from "../../../components/ui/Feedback";
import { Spinner } from "../../../components/ui/Spinner";
import { ApiError } from "../../../lib/api";
import type { ActionTarget } from "../actionTarget";
import { getFiche, type Fiche, type FicheEvent, type FicheField, type Opportunity, type Vehicle } from "./api";
import { FicheFieldRow, Source, type EvidenceNavigation } from "./FicheFieldRow";
import { SalesWorkflow } from "./SalesWorkflow";
import { actions, displayDate, eventLabels, fieldLabels, fieldText, statusText } from "./presentation";
import "./fiche.css";

type Props = {
  conversationId: string; refreshKey: number; onError: (error: unknown) => void; onSource: EvidenceNavigation;
  actionTarget?: ActionTarget;
};
type ContentProps = Omit<Props, "refreshKey"> & { data: Fiche; reload: () => void };
const identity = ["first_name", "last_name", "city", "profession", "company_name", "neighborhood", "customer_type",
  "preferred_language", "preferred_contact_time", "current_vehicle", "notes"];
const bankingFields = ["bank_relationship", "bank_account_activity"];
const buyingFields = ["purchase_timeline", "purchase_motivation", "decision_maker", "has_trade_in", "eligibility_support", "financing_eligibility"];
const vehicleFields = ["model", "trim", "brand", "quantity", "intended_usage", "desired_options", "transmission",
  "fuel_type", "color", "interest_level", "is_competitor"];
const progressFields = ["sales_stage", "reported_sales_stage", "customer_reported_progress", "salesperson_reported_progress"];

function values(fields: FicheField[], names: string[]) {
  return names.flatMap((name) => fields.filter((field) => field.field === name));
}

function nameOf(vehicle: Vehicle, index: number) {
  const model = vehicle.fields.find((field) => field.field === "model")?.value;
  return typeof model === "string" && model.trim() ? model : `Véhicule ${index + 1}`;
}

function isHistorical(vehicle: Vehicle, data: Fiche) {
  const model = vehicle.fields.find((field) => field.field === "model");
  return model?.status === "historical" || (!model?.value && data.history.some(
    (change) => change.id === vehicle.id && change.status === "historical",
  ));
}

function Section({ icon: Icon, title, defaultOpen, children }: {
  icon: Icon; title: string; defaultOpen?: boolean; children: ReactNode;
}) {
  return <details className="fiche-section" open={defaultOpen}>
    <summary><Icon size={19} aria-hidden="true" /><h3>{title}</h3><CaretDownIcon size={16} aria-hidden="true" /></summary>
    <div className="fiche-section-body">{children}</div>
  </details>;
}

function Fields({ items, props }: { items: FicheField[]; props: ContentProps }) {
  return <div className="fiche-fields">{items.map((field) => <FicheFieldRow key={field.id}
    field={field} conversationId={props.conversationId} revision={props.data.revision}
    reload={props.reload} onError={props.onError} onSource={props.onSource} />)}</div>;
}

function Projects({ data, children, targetId }: {
  data: Fiche; children: (opportunity: Opportunity) => ReactNode; targetId?: string;
}) {
  if (!data.opportunities.length) return <p className="fiche-muted">Aucun projet d’achat renseigné.</p>;
  return data.opportunities.map((opportunity, index) => <section className="fiche-project" key={opportunity.id}
    data-action-target={opportunity.id === targetId ? "" : undefined}>
    <h4 tabIndex={opportunity.id === targetId ? -1 : undefined}>Projet d’achat {index + 1}</h4>
    {children(opportunity)}
  </section>);
}

function VehicleGroup({ project, data, children }: {
  project: Opportunity; data: Fiche; children: (vehicle: Vehicle) => ReactNode;
}) {
  return project.vehicles.map((vehicle, index) => <section key={vehicle.id} className="fiche-vehicle">
    <h5><bdi>{nameOf(vehicle, index)}</bdi>{isHistorical(vehicle, data) && <small>Historique</small>}</h5>
    {children(vehicle)}
  </section>);
}

function ownerName(data: Fiche, event: Pick<FicheEvent, "owner">) {
  const { owner } = event;
  const project = data.opportunities.findIndex((item) => item.id === (owner.opportunity_id ?? owner.id));
  if (project < 0) return undefined;
  const vehicle = data.opportunities[project].vehicles.findIndex((item) => item.id === owner.id);
  if (vehicle >= 0) return `Projet ${project + 1} · ${nameOf(data.opportunities[project].vehicles[vehicle], vehicle)}`;
  return `Projet ${project + 1}`;
}

function EventList({ items, props, empty }: { items: FicheEvent[]; props: ContentProps; empty?: string }) {
  if (!items.length) return empty ? <p className="fiche-muted">{empty}</p> : null;
  return <ul className="fiche-events">{items.map((item) => {
    const scope = ownerName(props.data, item);
    const scheduled = item.appointment_at ?? item.suggested_at;
    return <li key={item.id}>
      <details>
        <summary>{eventLabels[item.kind] ?? "Observation"}{item.action && actions[item.action] ? ` · ${actions[item.action]}` : ""}</summary>
        <Source value={item.evidence} onSource={props.onSource} />
      </details>
      {scope && <small dir="auto">{scope}</small>}
      {item.content && <p dir="auto">{item.content}</p>}
      {scheduled && <p><time dateTime={scheduled}>{displayDate(scheduled)}</time></p>}
      {item.allowed !== null && <p>{item.allowed ? "Contact autorisé" : "Contact refusé"}</p>}
    </li>;
  })}</ul>;
}

function Quotations({ props }: { props: ContentProps }) {
  const labels = { open: "En attente", withdrawn: "Retiré", fulfilled: "Envoyé" };
  return <>
    <h4>Devis</h4>
    {!props.data.quotations.length && <p className="fiche-muted">Aucun devis suivi.</p>}
    <ul className="fiche-events">{props.data.quotations.map((item) => (
      <li key={item.id} data-action-target={props.actionTarget?.control === "fiche_quotation" &&
        props.actionTarget.recordId === item.id ? "" : undefined}><details
        open={props.actionTarget?.control === "fiche_quotation" && props.actionTarget.recordId === item.id || undefined}>
        <summary>{labels[item.status]}{item.historical ? " · Historique" : ""}</summary>
        <Source value={item.request.evidence} onSource={props.onSource} />
        {item.outcome && <Source value={item.outcome.evidence} onSource={props.onSource} />}
      </details>
        <small>{ownerName(props.data, item)}</small>
      </li>
    ))}</ul>
  </>;
}

function SalesHighlights({ items }: { items: FicheField[] }) {
  if (!items.length) return null;
  return <ul className="fiche-highlights">{items.map((field) => <li key={field.id}>
    {fieldLabels[field.field]} : <bdi>{fieldText(field.field, field.value, field.currency)}</bdi>
    <small> · {statusText(field)}{field.conflicting_observation_ids.length > 0 && " · Information contestée"}</small>
  </li>)}</ul>;
}

const recommendationLabels = {
  callback: "Planifier le rappel demandé",
  quotation: "Préparer le devis demandé",
  review_questions: "Examiner les questions du client restées sans réponse",
  verify_document: "Contrôler les documents reçus",
  confirm_model: "Confirmer le modèle recherché",
  clarify_information: "Clarifier les informations du projet",
  review_progress: "Vérifier l’avancement du projet",
};

function SalesOverview({ props }: { props: ContentProps }) {
  const { data } = props;
  const sales = data.sales;
  if (!sales) return <LegacyOverview props={props} />;
  const byId = new Map([...data.contact.fields, ...data.profile, ...data.opportunities.flatMap((project) =>
    [project, ...project.vehicles].flatMap((group) => [...group.fields, ...group.financing, ...group.follow_up_fields])
  )].map((field) => [field.id, field]));
  const facts = (ids: string[]) => ids.flatMap((id) => byId.get(id) ?? []);
  const events = [...data.qualification, ...data.sales_progress];
  const projectLabel = (id: string | null) => {
    const position = data.opportunities.findIndex((project) => project.id === id);
    return position >= 0 ? `Projet ${position + 1}` : undefined;
  };
  const recommendation = sales.recommendation;
  const waiting = sales.records.filter(({ entry }) => (
    entry.kind === "document" && entry.status === "requested"
    || entry.kind === "task" && entry.action === "await_information" && ["pending", "scheduled"].includes(entry.status)
  ));
  return <>
    {recommendation && <div className="fiche-recommendation">
      <h4>Prochaine action conseillée</h4>
      <p>{recommendationLabels[recommendation.kind]}</p>
      <small>{[projectLabel(recommendation.opportunity_id), recommendation.field && fieldLabels[recommendation.field]]
        .filter(Boolean).join(" · ")}</small>
    </div>}
    <SalesHighlights items={facts(sales.summary.identity)} />
    {sales.summary.projects.map((project) => {
      const detail = data.opportunities.find((item) => item.id === project.id);
      return <div className="fiche-overview" key={project.id}>
        <h4>{projectLabel(project.id)}</h4>
        <SalesHighlights items={facts(project.fields)} />
        {project.vehicles.map((vehicle) => {
          const index = detail?.vehicles.findIndex((item) => item.id === vehicle.id) ?? -1;
          const model = facts(vehicle.fields).find((field) => field.field === "model")?.value;
          return <div className="fiche-vehicle" key={vehicle.id}>
            <h5 dir="auto">{typeof model === "string" ? model : `Véhicule ${index + 1}`}</h5>
            <SalesHighlights items={facts(vehicle.fields).filter((field) => field.field !== "model")} />
          </div>;
        })}
        <EventList items={events.filter((event) => project.signals.includes(event.id))} props={props} />
      </div>;
    })}
    {!sales.summary.identity.length && !sales.summary.projects.length && <p>Aucune synthèse disponible.</p>}
    {sales.summary.historical_vehicle_count > 0 && <small>Intérêts historiques : {sales.summary.historical_vehicle_count}</small>}
    {sales.summary.disputed_count > 0 && <small>Informations contestées à vérifier : {sales.summary.disputed_count}</small>}
    <h4>Informations à préciser</h4>
    {sales.missing.length ? <ul className="fiche-highlights">
      {sales.missing.map((gap) => {
        const project = data.opportunities.find((item) => item.id === gap.opportunity_id);
        const position = project?.vehicles.findIndex((vehicle) => vehicle.id === gap.vehicle_id) ?? -1;
        return <li key={`${gap.opportunity_id}:${gap.vehicle_id}:${gap.field}`}>
          {fieldLabels[gap.field] ?? "Information"} · {projectLabel(gap.opportunity_id)}
          {project && position >= 0 && <> · <bdi>{nameOf(project.vehicles[position], position)}</bdi></>}
          {gap.status === "disputed" && <small> · À vérifier</small>}
        </li>;
      })}
    </ul> : <p className="fiche-muted">Aucune information supplémentaire identifiée.</p>}
    <h4>Informations manquantes signalées</h4>
    <EventList items={data.follow_up.filter((item) => sales.reported_missing_event_ids.includes(item.id))}
      props={props} empty="Aucune information manquante signalée." />
    <h4>Questions du client sans réponse</h4>
    <EventList items={data.unanswered_questions.filter((item) => sales.unanswered_event_ids.includes(item.id))}
      props={props} empty="Aucune question en attente relevée." />
    {waiting.length > 0 && <>
      <h4>Demandé au client · En attente</h4>
      <ul className="fiche-highlights">{waiting.map(({ id, entry }) =>
        <li key={id} dir="auto">{entry.title}</li>)}</ul>
    </>}
  </>;
}

function LegacyOverview({ props }: { props: ContentProps }) {
  const { data } = props;
  const missing = data.follow_up.filter((item) => item.kind === "missing_information");
  function current(fields: FicheField[], names: string[]) {
    return values(fields, names).filter((field) =>
      field.value !== null && ["explicit", "inferred", "manual_override"].includes(field.status)
      && !field.budget_range_conflict);
  }
  const profile = current(data.profile, ["city", "profession", "customer_type"]);
  return <>
    <SalesHighlights items={profile} />
    {data.opportunities.map((project, index) => {
      const models = project.vehicles.flatMap((vehicle, position) =>
        isHistorical(vehicle, data) ? [] : [nameOf(vehicle, position)]
      );
      return <div className="fiche-overview" key={project.id}>
        <h4>Projet {index + 1}{models.length > 0 && <> · <bdi>{models.join(", ")}</bdi></>}</h4>
        <SalesHighlights items={[
          ...current(project.fields, ["intended_usage", "purchase_timeline", "sales_stage", "reported_sales_stage"]),
          ...current(project.financing, ["payment_method", "budget_min", "budget_max"]),
          ...current(project.follow_up_fields, ["next_action"]),
        ]} />
      </div>;
    })}
    {!profile.length && !data.opportunities.length && <p className="fiche-muted">Aucune synthèse disponible.</p>}
    <h4>Informations manquantes signalées</h4>
    <EventList items={missing} props={props} empty="Aucune information manquante signalée." />
  </>;
}

function FicheContent(props: ContentProps) {
  const { data } = props;
  const read = (name: string) => data.profile.find((item) => item.field === name)?.value;
  const name = [read("first_name"), read("last_name")].filter((value) => typeof value === "string").join(" ").trim()
    || data.contact.fields.find((item) => item.field === "profile_name")?.value || "Client";
  const retired = data.history.filter((change) => change.action === "create_vehicle" &&
    !data.opportunities.some((project) => project.vehicles.some((vehicle) => vehicle.id === change.id)) && change.evidence);
  return <>
    <div className="fiche-intro">
      <span>Profil de conversation</span>
      <h2 dir="auto">{name}</h2>
      <p>{data.opportunities.length ? `${data.opportunities.length} ${data.opportunities.length === 1 ? "projet d’achat" : "projets d’achat"}` : "Aucun projet d’achat renseigné"}</p>
    </div>
    {data.revision === 0 && <p className="fiche-empty">La fiche ne contient pas encore d’informations relevées dans les échanges.</p>}
    <Section icon={IdentificationCardIcon} title="Informations personnelles" defaultOpen>
      <Fields items={[...data.contact.fields, ...values(data.profile, identity)]} props={props} />
    </Section>
    <Section icon={CarProfileIcon} title="Véhicules et besoins" defaultOpen>
      <Projects data={data}>{(project) => <>
        <Fields items={values(project.fields, ["quantity", "intended_usage"])} props={props} />
        <VehicleGroup data={data} project={project}>{(vehicle) =>
          <Fields items={values(vehicle.fields, vehicleFields)} props={props} />}
        </VehicleGroup>
      </>}</Projects>
      {retired.length > 0 && <details className="fiche-original-summary">
        <summary>Intérêts archivés</summary>
        {retired.map(({ id, evidence }) => evidence && <Source key={id} value={evidence} onSource={props.onSource} />)}
      </details>}
    </Section>
    <Section icon={WalletIcon} title="Financement">
      <Projects data={data}>{(project) => <>
        <h5>Conditions du projet</h5>
        <Fields items={project.financing} props={props} />
        <VehicleGroup data={data} project={project}>{(vehicle) =>
          <Fields items={vehicle.financing} props={props} />}
        </VehicleGroup>
      </>}</Projects>
    </Section>
    <Section icon={ClipboardTextIcon} title="Qualification">
      <Fields items={values(data.profile, bankingFields)} props={props} />
      <EventList items={data.qualification} props={props} />
      <Projects data={data}>{(project) => <>
        <Fields items={values(project.fields, buyingFields)} props={props} />
        <VehicleGroup data={data} project={project}>{(vehicle) =>
          <Fields items={values(vehicle.fields, ["eligibility_support", "financing_eligibility"])} props={props} />}
        </VehicleGroup>
      </>}</Projects>
    </Section>
    <Section icon={CalendarCheckIcon} title="Suivi commercial"
      defaultOpen={props.actionTarget?.control === "fiche_quotation" || props.actionTarget?.control === "fiche_project" || undefined}>
      <Projects data={data} targetId={props.actionTarget?.control === "fiche_project" ? props.actionTarget.recordId : undefined}>{(project) => <>
        <Fields items={values(project.fields, progressFields)} props={props} />
        <VehicleGroup data={data} project={project}>{(vehicle) =>
          <Fields items={values(vehicle.fields, progressFields)} props={props} />}
        </VehicleGroup>
      </>}</Projects>
      <EventList items={[...data.sales_progress, ...data.other_events]} props={props} empty="Aucun événement commercial relevé." />
      <Quotations props={props} />
    </Section>
    <Section icon={SignpostIcon} title="Actions et relances" defaultOpen={props.actionTarget?.control === "fiche_sales_record" || undefined}>
      <SalesWorkflow data={data} reload={props.reload} onError={props.onError}
        targetId={props.actionTarget?.control === "fiche_sales_record" ? props.actionTarget.recordId : undefined} />
      <Fields items={data.follow_up_fields} props={props} />
      <EventList items={data.follow_up} props={props} empty="Aucun rappel ou engagement relevé." />
      <Projects data={data}>{(project) => <>
        <Fields items={project.follow_up_fields} props={props} />
        <VehicleGroup data={data} project={project}>{(vehicle) =>
          <Fields items={vehicle.follow_up_fields} props={props} />}
        </VehicleGroup>
      </>}</Projects>
      <h4>Questions sans réponse</h4>
      <EventList items={data.unanswered_questions} props={props} empty="Aucune question en attente relevée." />
    </Section>
    <Section icon={ClipboardTextIcon} title="Résumé client"><SalesOverview props={props} /></Section>
  </>;
}

export function ClientFichePanel({ conversationId, refreshKey, onError, onSource, actionTarget }: Props) {
  const [retry, setRetry] = useState(0);
  const [result, setResult] = useState<{ data?: Fiche; error?: boolean }>();
  const reload = () => {
    setResult((current) => current?.data ? { data: current.data } : undefined);
    setRetry((value) => value + 1);
  };
  useEffect(() => {
    const controller = new AbortController();
    void getFiche(conversationId, controller.signal).then((data) => {
      if (controller.signal.aborted) return;
      setResult((current) => current?.data && current.data.revision > data.revision ? current : { data });
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) onError(error);
      setResult((current) => ({ ...current, error: true }));
    });
    return () => controller.abort();
  }, [conversationId, refreshKey, retry, onError]);
  const data = result?.data;
  const targets = actionTarget?.control === "fiche_sales_record" ? data?.sales?.records
    : actionTarget?.control === "fiche_quotation" ? data?.quotations
    : actionTarget?.control === "fiche_project" ? data?.opportunities : undefined;
  const target = targets?.find(({ id }) => id === actionTarget?.recordId);
  const targetId = target?.id;
  return <div className="fiche" lang="fr">
    {!result && <p className="fiche-loading" role="status"><Spinner /> Chargement de la fiche client…</p>}
    {result?.error && <Alert tone="error">Impossible d’actualiser la fiche client.
      <Button variant="quiet" onClick={reload}>Réessayer</Button>
    </Alert>}
    {data && <>
      {data.extraction_outcome === "failed" &&
        <Alert>L’analyse IA n’a pas abouti. Vérifiez le message avant de répondre.</Alert>}
      {data.extraction_outcome === "partial_success" &&
        <Alert>L’analyse IA est partielle. Vérifiez les informations de la fiche avant de répondre.</Alert>}
      {actionTarget && !target && <Alert>Cet élément n’est plus disponible dans la fiche.</Alert>}
      <div key={targetId} ref={targetId ? scrollToAction : undefined}>
        <FicheContent data={data} conversationId={conversationId}
          reload={reload} onError={onError} onSource={onSource} actionTarget={actionTarget} />
      </div>
    </>}
  </div>;
}

function scrollToAction(container: HTMLDivElement | null) {
  if (!container) return;
  const frame = requestAnimationFrame(() => {
    const row = container.querySelector("[data-action-target]");
    row?.scrollIntoView({ block: "start" });
    row?.querySelector<HTMLElement>("[tabindex='-1'], button, summary")?.focus({ preventScroll: true });
  });
  return () => cancelAnimationFrame(frame);
}
