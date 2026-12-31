import {
  ArrowSquareOutIcon, BooksIcon, PaperPlaneTiltIcon, SparkleIcon, UserCircleIcon, XIcon,
} from "@phosphor-icons/react";
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Button } from "../../components/ui/Button";
import { Spinner } from "../../components/ui/Spinner";
import { useAuth } from "../auth/hooks/authContext";
import { itemUrl, kinds, pageSize, thumbnailUrl, type Item, type PickerItem, type ResourceMedia } from "../resources/api";
import { itemIcons } from "../resources/LibraryControls";
import { LibraryDialog } from "../resources/LibraryDialog";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { AI_UNAVAILABLE } from "./aiAvailability";
import {
  loadRecommendationItems, loadRecommendedPhotos, loadRecommendations, NewCustomerMessage, requireCurrentSource,
  type RecommendationSource,
} from "./recommendations";
import "./recommendations.css";
import "../resources/resources.css";

const ItemPreview = lazy(() => import("../resources/ItemPreview").then((module) => ({ default: module.ItemPreview })));
type Result = Awaited<ReturnType<typeof loadRecommendations>>;
type State = { status: "idle" | "loading" | "error" | "stale" | "dismissed" } | { status: "ready"; result: Result };

function ItemThumbnail({ item }: { item: Item }) {
  const [failed, setFailed] = useState(false);
  const Icon = itemIcons[item.kind];
  return <span className="inbox-recommendation-icon" aria-hidden="true">
    {item.kind === "photo" && !failed
      ? <img src={thumbnailUrl(item)} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} />
      : <Icon size={19} />}
  </span>;
}

function DocumentPreview({ item, name, close }: { item: Item; name: string; close: () => void }) {
  const [url, setUrl] = useState<string>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const request = new AbortController();
    let objectUrl: string | undefined;
    void fetch(itemUrl(item), {
      signal: request.signal, credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store",
    }).then(async (response) => {
      if (!response.ok || response.headers.get("Content-Type")?.split(";")[0] !== "application/pdf") {
        throw new Error("PDF preview unavailable");
      }
      const file = await response.blob();
      if (request.signal.aborted) return;
      objectUrl = URL.createObjectURL(file);
      setUrl(objectUrl);
    }).catch(() => { if (!request.signal.aborted) setFailed(true); });
    return () => {
      request.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [item]);

  return <LibraryDialog title={name} close={close}>
    <div className="library-dialog-body">
      {failed ? <p role="status">Couldn’t open the PDF preview.</p>
        : !url ? <p role="status"><Spinner /> Preparing PDF preview…</p>
          : <a className="ui-button ui-button--secondary" href={url} target="_blank" rel="noopener noreferrer">
            <ArrowSquareOutIcon aria-hidden="true" /> Open PDF in new tab
          </a>}
    </div>
    <footer className="library-dialog-actions">
      <a className="ui-button ui-button--quiet" href={itemUrl(item, true)} download>Download PDF</a>
    </footer>
  </LibraryDialog>;
}

function Group({ initial, conversationId, sending, blocked, preview, send, sendPhotos }: {
  initial: PickerItem[]; conversationId: string; sending?: string; blocked: boolean;
  preview: (item: Item) => void; send: (item: Item) => void;
  sendPhotos: (resourceId: string) => void;
}) {
  const { resource } = initial[0];
  const { expireSession } = useAuth();
  const [offset, setOffset] = useState(0);
  const load = useCallback((signal: AbortSignal) =>
    loadRecommendationItems(conversationId, resource.id, offset, signal), [conversationId, offset, resource.id]);
  const next = useLibraryQuery(load, expireSession, offset > 0);
  const items = offset ? next.data ?? [] : initial;
  return <li className="inbox-recommendation-group">
    <div className="inbox-recommendation-group-head">
      <h4 dir="auto">{resource.title}</h4>
      {(initial.some(({ item }) => item.kind === "photo") || items.some(({ item }) => item.kind === "photo")) &&
        <Button variant="secondary" disabled={blocked} loading={sending === resource.id} loadingLabel="Finding photos…"
          aria-label={`Send all photos in ${resource.title}`} onClick={() => sendPhotos(resource.id)}>
          <PaperPlaneTiltIcon size={16} aria-hidden="true" /> Send all photos
        </Button>}
    </div>
    {offset > 0 && next.loading && <p role="status"><Spinner /> Loading items…</p>}
    {offset > 0 && next.error && <p role="status">Couldn’t load these items.{" "}
      <Button variant="quiet" onClick={next.reload}>Retry items</Button>
    </p>}
    {offset > 0 && !next.loading && !next.error && !items.length && <p>No more customer-facing items.</p>}
    <ul className="inbox-recommendation-items">
      {items.slice(0, pageSize).map(({ item }) => {
        const name = item.title || item.filename || resource.title;
        const unsendableText = item.kind === "text" && (!item.text?.trim()
          || Array.from(item.text).length > 4096 || item.text.includes("\0"));
        return <li key={item.id} className="inbox-recommendation-item">
          <button type="button" className="inbox-recommendation-preview" aria-label={`Preview ${name}`} aria-haspopup="dialog"
            onClick={() => preview(item)}>
            <ItemThumbnail item={item} />
            <span><strong dir="auto">{name}</strong><small>{kinds[item.kind]}</small></span>
          </button>
          <Button variant="secondary" disabled={blocked || unsendableText} loading={sending === item.id}
            loadingLabel="Checking…" aria-label={`Send ${name}`} onClick={() => send(item)}>
            <PaperPlaneTiltIcon size={16} aria-hidden="true" /> Send
          </Button>
          {unsendableText && <p className="inbox-recommendation-item-note">This text cannot be sent as one message.</p>}
        </li>;
      })}
    </ul>
    {(offset > 0 || items.length > pageSize) && <div className="inbox-recommendation-actions">
      {offset > 0 && <Button variant="quiet" onClick={() => setOffset(offset - pageSize)}>Previous items</Button>}
      {items.length > pageSize && <Button variant="quiet" onClick={() => setOffset(offset + pageSize)}>More items</Button>}
    </div>}
  </li>;
}

export function ResourceRecommendations({
  conversationId, source, blocked, hidden, browse, send, sendPhotos, onError, refresh, focusComposer, onReview, onDismiss,
}: {
  conversationId: string; source: RecommendationSource; blocked: boolean; hidden: boolean;
  browse: () => void; send: (item: Item) => boolean; onError: (error: unknown) => void;
  sendPhotos: (items: readonly ResourceMedia[]) => boolean;
  refresh: () => void; focusComposer: () => void;
  onReview: (reviewId: string | undefined) => void; onDismiss: (reviewId: string | undefined) => void;
}) {
  const [state, setState] = useState<State>({ status: "idle" });
  const [preview, setPreview] = useState<Item>();
  const [sending, setSending] = useState<string>();
  const [sendNotice, setSendNotice] = useState("");
  const request = useRef<AbortController | null>(null);
  const currentSend = useRef<{ send: typeof send; sendPhotos: typeof sendPhotos } | undefined>(undefined);
  useLayoutEffect(() => { currentSend.current = blocked ? undefined : { send, sendPhotos }; }, [blocked, send, sendPhotos]);
  useLayoutEffect(() => () => request.current?.abort(), []);

  function dismiss() {
    request.current?.abort();
    request.current = null;
    onDismiss(state.status === "ready" ? state.result.reviewId : undefined);
    setState({ status: "dismissed" });
    focusComposer();
  }

  function stale() {
    onReview(undefined);
    setPreview(undefined);
    setState({ status: "stale" });
    refresh();
  }

  async function suggest() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setState({ status: "loading" });
    try {
      const result = await loadRecommendations(conversationId, source, controller.signal);
      if (!controller.signal.aborted) {
        setState({ status: "ready", result });
        onReview(result.reviewId);
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof NewCustomerMessage) stale();
      else {
        onError(error);
        setState({ status: "error" });
      }
    } finally {
      if (request.current === controller) request.current = null;
    }
  }

  async function sendSelection(selection: Item | string) {
    if (blocked || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setSending(typeof selection === "string" ? selection : selection.id);
    setSendNotice("");
    try {
      const signal = controller.signal;
      let dispatch: () => boolean | undefined;
      if (typeof selection === "string") {
        const photos = await loadRecommendedPhotos(conversationId, selection, signal);
        if (signal.aborted) return;
        if (!photos.length) {
          setSendNotice("No customer-facing photos are available in this resource.");
          return;
        }
        dispatch = () => currentSend.current?.sendPhotos(photos);
      } else {
        dispatch = () => currentSend.current?.send(selection);
      }
      await requireCurrentSource(conversationId, source, signal);
      if (!signal.aborted && !dispatch()) {
        setSendNotice("Another send is in progress. Try again when it finishes.");
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof NewCustomerMessage) stale();
      else {
        onError(error);
        setSendNotice(typeof selection === "string"
          ? "Couldn’t prepare the photo batch. No photos were sent."
          : "Couldn’t check for new messages. The resource was not sent.");
      }
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setSending(undefined);
    }
  }

  if (state.status === "dismissed") return null;
  if (state.status === "idle") return <div className="inbox-recommendation-launch" hidden={hidden}>
    <Button variant="quiet" onClick={() => void suggest()}><SparkleIcon size={17} aria-hidden="true" /> Suggest resources</Button>
  </div>;

  return <section className="inbox-recommendation-panel" aria-label="Resource suggestions" hidden={hidden}>
    <header className="inbox-recommendation-heading">
      <h3><SparkleIcon size={17} aria-hidden="true" /> Suggested resources</h3>
      <button className="ui-icon-button" type="button" aria-label="Dismiss suggestions" onClick={dismiss}>
        <XIcon size={19} aria-hidden="true" />
      </button>
    </header>
    <div className="inbox-recommendation-body">
      {state.status === "loading" && <p role="status"><Spinner /> Finding resources…</p>}
      {state.status === "error" && <p role="status" lang="fr">{AI_UNAVAILABLE}</p>}
      {state.status === "stale" && <p role="status">A newer customer message arrived. Refreshing the conversation…</p>}
      {state.status === "ready" && <>
        {state.result.needsHelp && <p className="inbox-recommendation-assistance" role="status">
          <UserCircleIcon size={20} aria-hidden="true" /> Human assistance required
        </p>}
        {!state.result.groups.length ? <p role="status">No matching resources found.</p>
          : <ul className="inbox-recommendation-groups">
            {state.result.groups.map((initial) => <Group key={initial[0].resource.id} initial={initial}
              conversationId={conversationId} blocked={blocked || Boolean(sending)} sending={sending}
              preview={setPreview} send={(item) => void sendSelection(item)}
              sendPhotos={(resourceId) => void sendSelection(resourceId)} />)}
          </ul>}
      </>}
      {sendNotice && <p role="status">{sendNotice}</p>}
    </div>
    <footer className="inbox-recommendation-actions inbox-recommendation-footer">
      <Button variant="quiet" onClick={browse}><BooksIcon size={17} aria-hidden="true" /> Browse resources</Button>
      {state.status === "error" && <Button variant="secondary" onClick={() => void suggest()}>Try again</Button>}
      {state.status === "stale" && <Button variant="secondary" onClick={refresh}>Refresh messages</Button>}
    </footer>
    {preview && (preview.kind === "document"
      ? <DocumentPreview key={preview.id} item={preview} name={preview.title || preview.filename || "PDF document"}
        close={() => setPreview(undefined)} />
      : <Suspense fallback={<p role="status"><Spinner /> Loading preview…</p>}>
        <ItemPreview key={preview.id} item={preview} close={() => setPreview(undefined)} />
      </Suspense>)}
  </section>;
}
