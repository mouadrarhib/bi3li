import { BooksIcon, CaretDownIcon, CaretRightIcon, CheckIcon, FunnelSimpleIcon, IdentificationCardIcon, MagnifyingGlassIcon, StarIcon, XIcon } from "@phosphor-icons/react";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type FormEvent, type MouseEvent } from "react";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Spinner } from "../../components/ui/Spinner";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import {
  isResourceMedia, itemUrl, kinds, languages, loadItems, loadPickerGroups, loadPickerItems, loadPickerVehicle, loadVehicles, pageSize,
  savePickerVehicle, thumbnailUrl,
  type Item, type PickerFilters, type PickerItem, type ResourceMedia, type SearchFilters,
} from "../resources/api";
import { contentLanguage, itemIcons, Options } from "../resources/LibraryControls";
import { libraryError, useLibraryQuery } from "../resources/useLibraryQuery";
import { AudioPlayer } from "./media/AudioPlayer";
import "./resource-picker.css";
import { ClientFichePanel } from "./fiche/ClientFichePanel";
import type { ActionTarget } from "./actionTarget";
import type { EvidenceNavigation } from "./fiche/FicheFieldRow";

export type SidebarTab = "resources" | "fiche";

const sentDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

function isBackdrop(event: MouseEvent<HTMLDialogElement>) {
  if (event.target !== event.currentTarget) return false;
  const { left, right, top, bottom } = event.currentTarget.getBoundingClientRect();
  return event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom;
}

function PickerThumbnail({ item }: { item: Item }) {
  const [failed, setFailed] = useState(false);
  const Icon = itemIcons[item.kind];
  return <span className="inbox-picker-thumbnail" aria-hidden="true">
    {item.kind === "photo" && !failed
      ? <img src={thumbnailUrl(item)} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} />
      : <Icon size={23} weight="duotone" />}
  </span>;
}

function PickerRow({ entry, selected, blocked, toggle, insert }: {
  entry: PickerItem; selected: boolean; blocked: boolean;
  toggle: (item: ResourceMedia) => void; insert: (item: Item) => void;
}) {
  const { item, resource } = entry;
  const [expanded, setExpanded] = useState(false);
  const [failed, setFailed] = useState(false);
  const name = item.title || item.filename || resource.title;
  const hasLongText = (item.text?.length ?? 0) > 100 || item.text?.includes("\n");
  return <li className="inbox-picker-item" data-selected={selected}>
    <div className="inbox-picker-item-head">
      <PickerThumbnail item={item} />
      <div className="inbox-picker-item-copy">
        <strong dir="auto">{name}</strong>
        <small>{kinds[item.kind]}{item.language && ` · ${languages[item.language]}`}</small>
        {entry.last_sent_at && <small className="inbox-picker-history">
          Sent to this customer <time dateTime={entry.last_sent_at}>{sentDate.format(new Date(entry.last_sent_at))}</time>
        </small>}
      </div>
    </div>
    {item.kind === "text" ? <>
      <p className="inbox-picker-text" data-expanded={expanded || !hasLongText} lang={contentLanguage(item.language)}
        dir={item.language === "darija" ? "rtl" : "auto"}>{item.text}</p>
      <div className="inbox-picker-actions">
        {hasLongText && <Button variant="quiet" aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}>{expanded ? "Show less" : "Show full text"}</Button>}
        <Button variant="secondary" onClick={() => insert(item)}>
          Insert text
        </Button>
      </div>
    </> : <>
      {item.kind === "audio" && (failed
        ? <p role="status">Couldn’t play this audio. <Button variant="quiet" onClick={() => setFailed(false)}>Retry</Button></p>
        : <AudioPlayer url={itemUrl(item)} name={name} showWaveform={false} onError={() => setFailed(true)} />)}
      {expanded && (failed ? <p role="status">Couldn’t load the preview.</p>
        : item.kind === "photo" ? <img className="inbox-picker-preview" src={itemUrl(item)} alt={name}
          onError={() => setFailed(true)} />
          : item.kind === "video" && <video className="inbox-picker-preview" src={itemUrl(item)} aria-label={name}
            controls playsInline preload="metadata" onError={() => setFailed(true)} />)}
      <div className="inbox-picker-actions">
        {(item.kind === "video" || item.kind === "photo") && (
          <Button variant="quiet" aria-expanded={expanded} onClick={() => {
            setFailed(false); setExpanded((value) => !value);
          }}>{expanded ? "Hide preview" : `Preview ${item.kind}`}</Button>
        )}
        {item.kind === "document" && <a className="ui-button ui-button--quiet" href={itemUrl(item, true)} download>Open PDF</a>}
        {isResourceMedia(item) && (
            <Button variant="secondary" aria-pressed={selected} aria-label={`Select ${name}`}
              disabled={blocked} onClick={() => toggle(item)}>
              {selected && <CheckIcon size={17} aria-hidden="true" />}
              {selected ? "Selected" : "Select"}
            </Button>
          )}
      </div>
    </>}
  </li>;
}

function PickerGroupItems({ resourceId, filters, selected, blocked, toggle, insert }: {
  resourceId: string; filters: PickerFilters; selected: ReadonlyMap<string, ResourceMedia>;
  blocked: boolean;
  toggle: (item: ResourceMedia) => void; insert: (item: Item) => void;
}) {
  const { expireSession } = useAuth();
  const [offset, setOffset] = useState(0);
  const load = useCallback((signal: AbortSignal) => loadPickerItems(
    { ...filters, resource_id: resourceId }, offset, signal,
  ), [filters, offset, resourceId]);
  const items = useLibraryQuery(load, expireSession);
  if (items.loading) return <p className="inbox-picker-status" role="status"><Spinner /> Loading items…</p>;
  if (items.error) return <Alert tone="error">{items.error}
    <Button variant="quiet" onClick={items.reload}>Retry</Button>
  </Alert>;
  const rows = items.data ?? [];
  return <>
    {rows.length === 0 && <p className="inbox-picker-status">No matching customer-facing items.</p>}
    <ul className="inbox-picker-list">
      {rows.slice(0, pageSize).map((entry) => <PickerRow key={entry.item.id} entry={entry}
        selected={selected.has(entry.item.id)}
        blocked={blocked} toggle={toggle} insert={insert} />)}
    </ul>
    {(offset > 0 || rows.length > pageSize) && <div className="inbox-picker-pages">
      <Button variant="secondary" disabled={!offset} onClick={() => setOffset(offset - pageSize)}>Previous items</Button>
      <Button variant="secondary" disabled={rows.length <= pageSize} onClick={() => setOffset(offset + pageSize)}>Next items</Button>
    </div>}
  </>;
}

export default function ResourcePicker({
  conversationId, recipient, initialTab, ficheRevision, onSource, onError, close, insertText,
  send, sendBlocked, sendNotice, actionTarget,
}: {
  conversationId: string; recipient: string; close: () => void; insertText: (item: Item) => boolean;
  initialTab: SidebarTab; ficheRevision: number; onSource: EvidenceNavigation; onError: (error: unknown) => void;
  send: (items: readonly ResourceMedia[]) => boolean;
  sendBlocked: boolean; sendNotice?: string;
  actionTarget?: ActionTarget;
}) {
  const { expireSession } = useAuth();
  const dialog = useRef<HTMLDialogElement>(null);
  const pressedBackdrop = useRef(false);
  const listScroll = useRef<HTMLDivElement>(null);
  const title = useId();
  const [tab, setTab] = useState<SidebarTab>(initialTab);
  const [ficheOpened, setFicheOpened] = useState(initialTab === "fiche");
  const [resourcesOpened, setResourcesOpened] = useState(initialTab === "resources");
  const [filters, setFilters] = useState<SearchFilters>({});
  const [search, setSearch] = useState("");
  const [view, setView] = useState<"all" | "favorites" | "recent">("all");
  const [chosenModel, setChosenModel] = useState<string>();
  const [vehicleError, setVehicleError] = useState("");
  const [savingVehicle, setSavingVehicle] = useState(false);
  const [offset, setOffset] = useState(0);
  const [expandedResource, setExpandedResource] = useState<string>();
  const [selected, setSelected] = useState<Map<string, ResourceMedia>>(new Map());
  const [selectingPhotos, setSelectingPhotos] = useState<string>();
  const [notice, setNotice] = useState("");
  const vehicleRequest = useRef<AbortController | null>(null);
  const photoRequest = useRef<AbortController | null>(null);
  const loadPreference = useCallback((signal: AbortSignal) => loadPickerVehicle(conversationId, signal), [conversationId]);
  const preference = useLibraryQuery(loadPreference, expireSession, resourcesOpened);
  const currentModel = chosenModel ?? preference.data ?? "";
  const pickerFilters = useMemo(() => ({
    ...filters, conversation_id: conversationId,
    vehicle_model_id: currentModel === "general" ? undefined : currentModel,
    scope: currentModel === "general" ? "general" : undefined,
    favorites_only: view === "favorites" ? "true" : undefined,
    recent_only: view === "recent" ? "true" : undefined,
  }), [conversationId, currentModel, filters, view]);
  const load = useCallback((signal: AbortSignal) => loadPickerGroups(pickerFilters, offset, signal),
    [pickerFilters, offset]);
  const results = useLibraryQuery(load, expireSession, resourcesOpened && !preference.loading);
  const vehicles = useLibraryQuery(loadVehicles, expireSession, resourcesOpened);
  const models = new Map(vehicles.data?.map((vehicle) => [vehicle.id, vehicle]));
  const selecting = Boolean(selectingPhotos);

  useEffect(() => {
    const element = dialog.current;
    if (element && !element.open) element.showModal();
    return () => {
      vehicleRequest.current?.abort();
      photoRequest.current?.abort();
    };
  }, []);

  useEffect(() => {
    const query = search.trim();
    const timer = window.setTimeout(() => {
      setFilters((current) => current.q === query || (!current.q && !query) ? current : { ...current, q: query });
    }, 230);
    return () => window.clearTimeout(timer);
  }, [search]);

  async function chooseVehicle(next: string) {
    if (vehicleRequest.current) return;
    setChosenModel(next);
    setVehicleError("");
    changePage(0);
    const controller = new AbortController();
    vehicleRequest.current = controller;
    setSavingVehicle(true);
    try {
      await savePickerVehicle(conversationId, next === "general" || !next ? null : next, controller.signal);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) expireSession();
      setVehicleError(libraryError(error));
    } finally {
      vehicleRequest.current = null;
      if (!controller.signal.aborted) setSavingVehicle(false);
    }
  }

  function applyFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const value = (name: string) => String(fields.get(name) ?? "").trim();
    setFilters({
      q: value("q"), category: value("category"), kind: value("kind"), language: value("language"),
    });
    changePage(0);
  }

  function changePage(page: number) {
    setOffset(page);
    setExpandedResource(undefined);
    if (listScroll.current) listScroll.current.scrollTop = 0;
  }

  function toggle(item: ResourceMedia) {
    if (photoRequest.current) return;
    setNotice("");
    setSelected((current) => {
      const next = new Map(current);
      if (next.has(item.id)) next.delete(item.id);
      else next.set(item.id, item);
      return next;
    });
  }

  async function selectAllPhotos(resourceId: string) {
    if (photoRequest.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    photoRequest.current = controller;
    setSelectingPhotos(resourceId);
    setNotice("");
    try {
      const photos = new Map<string, ResourceMedia>();
      for (let pageOffset = 0; ; pageOffset += pageSize) {
        const page = await loadItems(resourceId, { kind: "photo", visibility: "customer_facing" }, pageOffset, signal);
        for (const item of page.slice(0, pageSize)) {
          if (isResourceMedia(item) && item.kind === "photo" && item.resource_id === resourceId
            && item.visibility === "customer_facing") photos.set(item.id, item);
        }
        if (page.length <= pageSize) break;
      }
      if (signal.aborted) return;
      setSelected((current) => {
        const next = new Map(current);
        for (const item of next.values()) {
          if (item.kind === "photo" && item.resource_id === resourceId) next.delete(item.id);
        }
        for (const [id, item] of photos) next.set(id, item);
        return next;
      });
      setNotice(photos.size ? `${photos.size} ${photos.size === 1 ? "photo" : "photos"} selected from this resource.`
        : "No more customer-facing photos to select in this resource.");
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) expireSession();
      setNotice(libraryError(error));
    } finally {
      photoRequest.current = null;
      if (!signal.aborted) setSelectingPhotos(undefined);
    }
  }

  function sendSelection() {
    if (photoRequest.current || sendBlocked || !selected.size) return;
    if (send([...selected.values()])) dialog.current?.close();
  }

  function selectTab(next: SidebarTab) {
    setTab(next);
    if (next === "fiche") setFicheOpened(true);
    else setResourcesOpened(true);
  }

  return <dialog className="inbox-picker" ref={dialog} aria-labelledby={title} onClose={close}
    onPointerDown={(event) => { pressedBackdrop.current = event.button === 0 && isBackdrop(event); }}
    onPointerCancel={() => { pressedBackdrop.current = false; }}
    onClick={(event) => {
      const dismiss = pressedBackdrop.current && isBackdrop(event);
      pressedBackdrop.current = false;
      if (dismiss && !vehicleRequest.current) event.currentTarget.close();
    }}
    onCancel={(event) => { if (vehicleRequest.current) event.preventDefault(); }}>
    <div className="inbox-picker-layout">
      <header className="inbox-picker-heading">
        <span className="inbox-picker-mark"><IdentificationCardIcon size={23} weight="duotone" aria-hidden="true" /></span>
        <div lang="fr"><h2 id={title}>Dossier de conversation</h2><p dir="auto">{recipient}</p></div>
        <button className="ui-icon-button" type="button" aria-label="Fermer le dossier" disabled={savingVehicle}
          onClick={() => dialog.current?.close()}><XIcon size={21} /></button>
      </header>
      <div className="inbox-picker-tabs" role="tablist" aria-label="Dossier de conversation" lang="fr">
        {(["resources", "fiche"] as const).map((option) => {
          const Icon = option === "resources" ? BooksIcon : IdentificationCardIcon;
          return <button type="button" key={option} id={`${title}-${option}-tab`} role="tab"
            aria-controls={`${title}-${option}`} aria-selected={tab === option} tabIndex={tab === option ? 0 : -1}
            onClick={() => selectTab(option)}
            onKeyDown={(event) => {
              const next = event.key === "Home" ? "resources" : event.key === "End" ? "fiche"
                : event.key === "ArrowLeft" || event.key === "ArrowRight"
                  ? option === "resources" ? "fiche" : "resources" : undefined;
              if (!next) return;
              event.preventDefault();
              selectTab(next);
              document.getElementById(`${title}-${next}-tab`)?.focus();
            }}><Icon size={18} aria-hidden="true" />{option === "resources" ? "Ressources" : "Fiche client"}</button>;
        })}
      </div>
      <div className="inbox-picker-pane" role="tabpanel" id={`${title}-resources`}
        aria-labelledby={`${title}-resources-tab`} hidden={tab !== "resources"}>
      <div className="inbox-picker-scroll" ref={listScroll}>
        <div className="inbox-picker-views" role="group" aria-label="Resource views">
          {(["all", "favorites", "recent"] as const).map((option) => (
            <Button key={option} variant="quiet" aria-pressed={view === option}
              onClick={() => { setView(option); changePage(0); }}>
              {option === "all" ? "All" : option === "favorites" ? "Favorites" : "Recently used"}
            </Button>
          ))}
        </div>
        <form className="inbox-picker-filters" onSubmit={applyFilters}
          onReset={() => { setSearch(""); setFilters({}); changePage(0); if (currentModel) void chooseVehicle(""); }}>
          <label className="inbox-picker-full">Search resources
            <input name="q" type="search" maxLength={200} dir="auto" placeholder="Title, model, or text"
              value={search} onChange={(event) => {
                setSearch(event.target.value); setOffset(0); setExpandedResource(undefined);
              }} />
          </label>
          <label className="inbox-picker-full">Vehicle model
            <select name="vehicle_model_id" dir="auto" aria-busy={vehicles.loading || savingVehicle}
              disabled={vehicles.loading || preference.loading || savingVehicle} value={currentModel}
              onChange={(event) => void chooseVehicle(event.target.value)}>
              <option value="">All models</option><option value="general">General resources</option>
              {vehicles.data?.filter((vehicle) => !vehicle.archived).map((vehicle) => <option value={vehicle.id} key={vehicle.id}>
                {vehicle.make} {vehicle.model}
              </option>)}
            </select>
          </label>
          <details className="inbox-picker-full">
            <summary><FunnelSimpleIcon size={18} aria-hidden="true" /> More filters</summary>
            <div className="inbox-picker-filters">
              <label className="inbox-picker-full">Category <input name="category" placeholder="Exact category" maxLength={100} dir="auto" /></label>
              <label>Content type <select name="kind"><option value="">All types</option><Options values={kinds} /></select></label>
              <label>Language <select name="language"><option value="">All languages</option><Options values={languages} /></select></label>
            </div>
          </details>
          <div className="inbox-picker-actions inbox-picker-full">
            <Button type="submit"><MagnifyingGlassIcon size={17} aria-hidden="true" /> Search</Button>
            <Button type="reset" variant="quiet">Reset filters</Button>
          </div>
        </form>
        {preference.error && <Alert tone="error">Couldn’t load the remembered vehicle.
          <Button variant="quiet" onClick={preference.reload}>Retry</Button>
        </Alert>}
        {vehicleError && <Alert tone="error">{vehicleError}
          <Button variant="quiet" disabled={savingVehicle} onClick={() => void chooseVehicle(currentModel)}>Retry saving vehicle</Button>
        </Alert>}
        {vehicles.error && <Alert tone="error">
          Couldn’t load vehicle models. <Button variant="quiet" onClick={vehicles.reload}>Retry</Button>
        </Alert>}
        {results.loading ? <p className="inbox-picker-status" role="status"><Spinner /> Loading resources…</p>
          : results.error ? <Alert tone="error">
            {results.error} <Button variant="quiet" onClick={results.reload}>Retry</Button>
          </Alert>
          : <>
            {!results.data?.length && <p className="inbox-picker-status">No matching customer-facing resources.</p>}
            <ul className="inbox-picker-list">
              {results.data?.slice(0, pageSize).map(({ resource, item_count, photo_count }) => {
                const expanded = expandedResource === resource.id;
                const vehicle = resource.vehicle_model_id ? models.get(resource.vehicle_model_id) : undefined;
                const marker = `inbox-resource-items-${resource.id}`;
                return <li className="inbox-picker-resource" key={resource.id}>
                  <div className="inbox-picker-resource-bar">
                    <button type="button" className="inbox-picker-resource-open" aria-expanded={expanded}
                      aria-controls={marker}
                      onClick={() => setExpandedResource(expanded ? undefined : resource.id)}>
                      <span className="inbox-picker-resource-title">
                        <strong dir="auto">{resource.favorite && <StarIcon weight="fill" aria-label="Favorite" />} {resource.title}</strong>
                        <small><bdi>{resource.category}</bdi>{vehicle && <> · <bdi>{vehicle.make} {vehicle.model}</bdi></>}</small>
                        <small>{item_count} {item_count === 1 ? "item" : "items"}</small>
                      </span>
                      {expanded ? <CaretDownIcon size={16} aria-hidden="true" />
                        : <CaretRightIcon className="inbox-picker-caret" size={16} aria-hidden="true" />}
                    </button>
                    {photo_count > 0 && <Button variant="secondary" disabled={selecting}
                      aria-label={`Select all photos in ${resource.title}`}
                      loading={selectingPhotos === resource.id} loadingLabel="Finding photos…"
                      onClick={() => void selectAllPhotos(resource.id)}>Select all photos</Button>}
                  </div>
                  <div id={marker} hidden={!expanded}>
                    {expanded && <PickerGroupItems resourceId={resource.id} filters={pickerFilters}
                      selected={selected} blocked={selecting} toggle={toggle}
                      insert={(item) => {
                        if (insertText(item)) dialog.current?.close();
                        else setNotice("Use up to ten saved text items in one draft.");
                      }} />}
                  </div>
                </li>;
              })}
            </ul>
            {(offset > 0 || (results.data?.length ?? 0) > pageSize) && <div className="inbox-picker-pages">
              <Button variant="secondary" disabled={!offset} onClick={() => changePage(offset - pageSize)}>Previous</Button>
              <span>Page {offset / pageSize + 1}</span>
              <Button variant="secondary" disabled={(results.data?.length ?? 0) <= pageSize}
                onClick={() => changePage(offset + pageSize)}>Next</Button>
            </div>}
          </>}
      </div>
      <footer className="inbox-picker-footer">
        {notice && <p role="status">{notice}</p>}
        {sendNotice && <p role="status">{sendNotice}</p>}
        <div className="inbox-picker-actions">
          <span role="status">{selected.size} selected</span>
          {selected.size > 0 && <Button variant="quiet" disabled={selecting} onClick={() => {
            setSelected(new Map()); setNotice("");
          }}>Clear</Button>}
          <Button disabled={!selected.size || selecting || sendBlocked} onClick={sendSelection}>
            {selected.size > 1 ? `Send ${selected.size} attachments` : "Send attachment"}
          </Button>
        </div>
      </footer>
      </div>
      <div className="inbox-picker-fiche" role="tabpanel" id={`${title}-fiche`}
        aria-labelledby={`${title}-fiche-tab`} hidden={tab !== "fiche"}>
        {ficheOpened && <ClientFichePanel key={conversationId} conversationId={conversationId}
          refreshKey={ficheRevision} onError={onError} actionTarget={actionTarget} onSource={(messageId) => {
            if (vehicleRequest.current) return;
            dialog.current?.close();
            onSource(messageId);
          }} />}
      </div>
    </div>
  </dialog>;
}
