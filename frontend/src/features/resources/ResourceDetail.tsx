import { ArchiveBoxIcon, ArrowLeftIcon, CaretRightIcon, CheckCircleIcon, MicrophoneIcon, PaperclipIcon,
  PencilSimpleIcon, PlusIcon, StarIcon, TrashIcon } from "@phosphor-icons/react";
import { useCallback, useState } from "react";
import { Link, useNavigate } from "react-router";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { ApiError } from "../../lib/api";
import {
  approveVehiclePhotos,
  deleteItem, deleteResource, loadItems, loadResource, pageSize, thumbnailUrl, updateItem, updateResourceFlags,
  type Item, type ItemFilters, type Vehicle,
} from "./api";
import { ItemEditor, type ContentMode } from "./ItemEditor";
import { ItemPreview } from "./ItemPreview";
import {
  contentLanguage, EmptyLibrary, ItemBadges, ItemFilterFields, itemIcons, LibraryState, Pagination,
} from "./LibraryControls";
import { LibraryForm } from "./LibraryDialog";
import { ResourceEditor } from "./ResourceEditor";
import { libraryError, useLibraryQuery } from "./useLibraryQuery";

type ExistingItemAction = { type: "edit" | "preview" | "delete"; item: Item };
type ItemAction = { type: "add"; mode: ContentMode } | ExistingItemAction;

function PhotoThumbnail({ item }: { item: Item }) {
  const [unavailable, setUnavailable] = useState(false);
  const Camera = itemIcons.photo;
  return <span className="library-photo-thumb" aria-hidden="true">
    {unavailable
      ? <Camera size={28} weight="duotone" />
      : <img src={thumbnailUrl(item)} alt="" loading="lazy" decoding="async" onError={() => setUnavailable(true)} />}
  </span>;
}

function ResourceItemCard({ item, act }: { item: Item; act: (action: ExistingItemAction) => void }) {
  const photo = item.kind === "photo";
  const Icon = itemIcons[item.kind];
  const label = item.title || item.filename || (photo ? "Photo" : "Text item");
  return <li className={photo ? "library-photo-card" : "library-item-row"}>
    <button type="button" className={photo ? "library-photo-open" : "library-resource-link library-item-open"}
      aria-label={`Preview ${label}`} onClick={() => act({ type: "preview", item })}>
      {photo ? <PhotoThumbnail item={item} /> : <span className="library-tile-icon"><Icon size={21} aria-hidden="true" /></span>}
      <span className="library-row-text">
        <strong dir="auto" title={photo ? label : undefined}>{label}</strong>
        {item.text && <small className="library-text-snippet" lang={contentLanguage(item.language)}
          dir={item.language === "darija" ? "rtl" : "auto"}>{item.text}</small>}
        <ItemBadges kind={item.kind} language={item.language} visibility={item.visibility}
          automatic={item.automatic_use != null} />
      </span>
      {!photo && <CaretRightIcon className="library-directional" size={16} aria-hidden="true" />}
    </button>
    <div className="library-actions library-item-actions">
      <small>Position {item.position}</small>
      <button type="button" className="ui-icon-button library-icon" title="Edit item"
        aria-label={`Edit ${label}`} onClick={() => act({ type: "edit", item })}>
        <PencilSimpleIcon size={19} />
      </button>
      <button type="button" className="ui-icon-button library-icon library-danger" title="Delete item"
        aria-label={`Delete ${label}`} onClick={() => act({ type: "delete", item })}>
        <TrashIcon size={19} />
      </button>
    </div>
  </li>;
}

export function ResourceDetail({ id, vehicles, vehicleReady, onExpired }: {
  id: string; vehicles: Vehicle[]; vehicleReady: boolean; onExpired: () => void;
}) {
  const navigate = useNavigate();
  const [filters, setFilters] = useState<ItemFilters>({});
  const [offset, setOffset] = useState(0);
  const [resourceAction, setResourceAction] = useState<"edit" | "delete" | "archive">();
  const [favoriteOverride, setFavoriteOverride] = useState<boolean>();
  const [favoriteSaving, setFavoriteSaving] = useState(false);
  const [favoriteError, setFavoriteError] = useState("");
  const [itemAction, setItemAction] = useState<ItemAction>();
  const [photosToShare, setPhotosToShare] = useState<string[]>();
  const [confirmPhotoApproval, setConfirmPhotoApproval] = useState(false);
  const [approvedCount, setApprovedCount] = useState<number>();
  const loadHeader = useCallback((signal: AbortSignal) => loadResource(id, signal), [id]);
  const loadContent = useCallback((signal: AbortSignal) => loadItems(id, filters, offset, signal), [id, filters, offset]);
  const header = useLibraryQuery(loadHeader, onExpired);
  const items = useLibraryQuery(loadContent, onExpired);
  const resource = header.data;
  const model = vehicles.find((vehicle) => vehicle.id === resource?.vehicle_model_id);
  const shownItems = (items.data ?? []).slice(0, pageSize);
  const internalPhotos = shownItems.filter((item) => item.kind === "photo" && item.visibility === "internal");
  const last = shownItems.at(-1)?.position;
  const nextPosition = last === undefined ? 0 : Math.min(last + 1, 2147483647);
  const closeItem = () => setItemAction(undefined);
  const closeResource = () => setResourceAction(undefined);
  const favorite = favoriteOverride ?? resource?.favorite ?? false;

  async function toggleFavorite() {
    if (favoriteSaving) return;
    setFavoriteError("");
    setFavoriteSaving(true);
    try {
      const updated = await updateResourceFlags(id, { favorite: !favorite }, new AbortController().signal);
      setFavoriteOverride(updated.favorite);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) onExpired();
      setFavoriteError(libraryError(error));
    } finally {
      setFavoriteSaving(false);
    }
  }

  return <div className="library-detail">
    <Link to="/resources" className="ui-button ui-button--quiet library-back">
      <ArrowLeftIcon className="library-directional" size={19} aria-hidden="true" /> Back to library
    </Link>
    <LibraryState {...header}>
      {resource && <>
        <header className="library-hero library-detail-hero">
          <div>
            <p className="library-kicker" dir="auto">{resource.category}</p>
            <h1 dir="auto">{resource.title}</h1>
            <p dir="auto">{model ? `${model.make} ${model.model}${model.archived ? " (archived)" : ""}`
              : resource.vehicle_model_id ? "Vehicle resource" : "General resource"}</p>
            {resource.archived && <p>Archived · unavailable for sending</p>}
          </div>
          <div className="library-actions">
            <button type="button" className="ui-icon-button library-icon" aria-label="Favorite resource"
              aria-pressed={favorite} title={favorite ? "Remove favorite" : "Add to favorites"}
              disabled={favoriteSaving} onClick={() => void toggleFavorite()}>
              <StarIcon size={20} weight={favorite ? "fill" : "regular"} />
            </button>
            <Button variant="secondary" disabled={!vehicleReady} onClick={() => setResourceAction("edit")}>
              <PencilSimpleIcon size={17} aria-hidden="true" /> Edit resource
            </Button>
            <button type="button" className="ui-icon-button library-icon"
              aria-label={resource.archived ? "Restore resource" : "Archive resource"}
              title={resource.archived ? "Restore resource" : "Archive resource"} onClick={() => setResourceAction("archive")}>
              <ArchiveBoxIcon size={20} />
            </button>
            <button type="button" className="ui-icon-button library-icon library-danger"
              aria-label="Delete resource" title="Delete resource" onClick={() => setResourceAction("delete")}>
              <TrashIcon size={20} />
            </button>
          </div>
        </header>
        {favoriteError && <Alert tone="error">{favoriteError}</Alert>}
        <section className="library-section" aria-labelledby="resource-content-heading">
          <header className="library-section-head">
            <div><h2 id="resource-content-heading">Content items</h2>
              <p>Manage item order and what’s suitable for customers.</p></div>
            <div className="library-actions">
              <Button onClick={() => setItemAction({ type: "add", mode: "text" })}>
                <PlusIcon size={18} aria-hidden="true" /> Add text
              </Button>
              <Button variant="secondary" onClick={() => setItemAction({ type: "add", mode: "upload" })}>
                <PaperclipIcon size={18} aria-hidden="true" /> Upload
              </Button>
              <Button variant="secondary" onClick={() => setItemAction({ type: "add", mode: "record" })}>
                <MicrophoneIcon size={18} aria-hidden="true" /> Record
              </Button>
            </div>
          </header>
          {resource.vehicle_model_id && !resource.archived && !model?.archived && <div className="library-toolbar">
            <div className="library-grow">
              <p>Approve customer-facing photos for automatic replies.</p>
              {approvedCount !== undefined && <p role="status">
                {approvedCount === 0 ? "No new photos to approve."
                  : approvedCount === 1 ? "1 photo approved." : `${approvedCount} photos approved.`}
              </p>}
            </div>
            <Button variant="secondary" onClick={() => setConfirmPhotoApproval(true)}>
              <CheckCircleIcon size={18} aria-hidden="true" /> Approve all photos
            </Button>
          </div>}
          <div className="library-item-filters">
            <ItemFilterFields filters={filters} change={(next) => { setFilters(next); setOffset(0); }} />
          </div>
          <LibraryState {...items}>
            {!resource.archived && !model?.archived && internalPhotos.length > 0 && (
              <div className="library-toolbar">
                <p>Internal photos are hidden from the conversation picker.</p>
                <Button variant="secondary" onClick={() => setPhotosToShare(internalPhotos.map((photo) => photo.id))}>
                  Make {internalPhotos.length} {internalPhotos.length === 1 ? "photo" : "photos"} customer-facing
                </Button>
              </div>
            )}
            {shownItems.length === 0 && <EmptyLibrary title={Object.values(filters).some(Boolean) ? "No matching items" : "No content yet"}>
              {Object.values(filters).some(Boolean) ? "Change the filters to see more items."
                : "Add text, record audio, or upload a file to start this resource."}
            </EmptyLibrary>}
            {shownItems.length > 0 && <ul className={shownItems.some((item) => item.kind === "photo")
              ? "library-item-gallery" : "library-list"}>
              {shownItems.map((item) => <ResourceItemCard key={item.id} item={item} act={setItemAction} />)}
            </ul>}
            <Pagination offset={offset} more={(items.data?.length ?? 0) > pageSize} change={setOffset} />
          </LibraryState>
        </section>
        {confirmPhotoApproval && <LibraryForm title="Approve all customer-facing photos?"
          action="Approve photos" close={() => setConfirmPhotoApproval(false)}
          submit={async (_fields, signal) => {
            const count = await approveVehiclePhotos(resource.id, signal);
            if (!signal.aborted) {
              setApprovedCount(count);
              items.reload();
            }
          }}>
          <p>All customer-facing photos in <bdi>{resource.title}</bdi> will be approved for automatic replies,
            including photos on other pages or hidden by filters. Internal photos stay private.</p>
          <p>Approval does not send photos now. Automatic replies can select one approved photo at a time.</p>
        </LibraryForm>}
        {photosToShare && <LibraryForm title="Make photos customer-facing?" action="Confirm visibility"
          close={() => setPhotosToShare(undefined)}
          submit={async (_fields, signal) => {
            let changed = false;
            try {
              for (const photoId of photosToShare) {
                signal.throwIfAborted();
                await updateItem(id, photoId, { visibility: "customer_facing" }, signal);
                changed = true;
              }
            } finally {
              if (changed && !signal.aborted) items.reload();
            }
          }}>
          <p>{photosToShare.length === 1 ? "The internal photo" : `These ${photosToShare.length} internal photos`} on this
            page will become available to select in conversations. Nothing will be sent.</p>
        </LibraryForm>}
        {resourceAction === "edit" && <ResourceEditor resource={resource} vehicles={vehicles} close={closeResource}
          saved={() => { header.reload(); closeResource(); }} />}
        {resourceAction === "archive" && <LibraryForm title={resource.archived ? "Restore resource?" : "Archive resource?"}
          action={resource.archived ? "Restore resource" : "Archive resource"} close={closeResource}
          submit={async (_fields, signal) => {
            await updateResourceFlags(id, { archived: !resource.archived }, signal);
            if (!signal.aborted) header.reload();
          }}>
          <p><bdi>{resource.title}</bdi>{resource.archived
            ? " will return to the active library."
            : " will be hidden from the conversation picker. Previous messages and attachments will stay in the conversation."}</p>
        </LibraryForm>}
        {resourceAction === "delete" && <LibraryForm title="Delete resource?" action="Delete resource" close={closeResource}
          submit={async (_fields, signal) => {
            await deleteResource(id, signal);
            if (!signal.aborted) void navigate("/resources", { replace: true });
          }}>
          <p><bdi>{resource.title}</bdi> and all its content items will be permanently deleted.</p>
        </LibraryForm>}
        {itemAction?.type === "add" && <ItemEditor resourceId={id} mode={itemAction.mode} position={nextPosition}
          changed={() => { setFilters({}); setOffset(0); items.reload(); }} close={closeItem} />}
        {itemAction?.type === "edit" && <ItemEditor resourceId={id} item={itemAction.item}
          mode="text" position={nextPosition} changed={items.reload} close={closeItem} />}
        {itemAction?.type === "preview" && <ItemPreview item={itemAction.item} close={closeItem} />}
        {itemAction?.type === "delete" && <LibraryForm title="Delete item?" action="Delete item" close={closeItem}
          submit={async (_fields, signal) => {
            await deleteItem(id, itemAction.item.id, signal);
            if (!signal.aborted) {
              if (shownItems.length === 1 && offset) setOffset(Math.max(0, offset - pageSize));
              items.reload();
            }
          }}>
          <p>This content will be permanently removed from this resource.</p>
        </LibraryForm>}
      </>}
    </LibraryState>
  </div>;
}
