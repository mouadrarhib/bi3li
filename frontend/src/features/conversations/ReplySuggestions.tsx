import { ArrowClockwiseIcon, ImageSquareIcon, PaperPlaneTiltIcon, SparkleIcon, UserCircleIcon } from "@phosphor-icons/react";
import { useCallback, useId, useLayoutEffect, useRef, useState } from "react";
import { Button } from "../../components/ui/Button";
import { Spinner } from "../../components/ui/Spinner";
import { useAuth } from "../auth/hooks/authContext";
import { isResourceMedia, kinds, pageSize, thumbnailUrl, type Item, type PickerItem, type ResourceMedia } from "../resources/api";
import { ItemPreview } from "../resources/ItemPreview";
import { LibraryDialog } from "../resources/LibraryDialog";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { loadRecommendationItems, loadRecommendedPhotos, NewCustomerMessage, type RecommendationSource } from "./recommendations";
import {
  canSendReplyText, loadReplyResources, loadReplySuggestion, requirePreparedSource,
  type PreparedReply,
} from "./replySuggestions";
import type { TextDraft } from "./useOutbox";
import "../resources/resources.css";
import "./reply-suggestions.css";

type Result = Awaited<ReturnType<typeof loadReplySuggestion>>;
type State = { status: "loading" | "error"; prepared: boolean } | {
  status: "ready"; result: Result; source: RecommendationSource;
};

const preparationLabels = {
  queued: "Reply preparation queued.",
  waiting_transcription: "Waiting for the voice transcript.",
  processing: "Preparing a reply…",
  failed: "Automatic preparation couldn’t finish.",
};

function ReplyPhoto({ item, name, selected, changeItem, preview }: {
  item: Item; name: string; selected: boolean;
  changeItem: (item: Item) => void; preview: (item: Item) => void;
}) {
  const [failed, setFailed] = useState(false);
  return <li className="inbox-reply-photo" data-selected={selected}>
    <button type="button" className="inbox-reply-photo-preview" aria-label={`Preview ${name}`}
      aria-haspopup="dialog" onClick={() => preview(item)}>
      {failed ? <ImageSquareIcon size={28} aria-hidden="true" />
        : <img src={thumbnailUrl(item)} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} />}
    </button>
    <label className="inbox-reply-check">
      <input type="checkbox" checked={selected} aria-label={`Include ${name}`} onChange={() => changeItem(item)} />
      Include
    </label>
  </li>;
}

function ReplyResourceGroup({ initial, conversationId, selected, text, changeItem, preview }: {
  initial: PickerItem[]; conversationId: string; selected: ReadonlyMap<string, ResourceMedia>;
  text: string; changeItem: (item: Item) => void; preview: (item: Item) => void;
}) {
  const { resource } = initial[0];
  const { expireSession } = useAuth();
  const [offset, setOffset] = useState(0);
  const load = useCallback((signal: AbortSignal) => loadRecommendationItems(
    conversationId, resource.id, offset, signal,
  ), [conversationId, resource.id, offset]);
  const next = useLibraryQuery(load, expireSession, offset > 0);
  const rows = offset ? next.data ?? [] : initial;
  const page = rows.slice(0, pageSize);
  const photos = page.filter(({ item }) => item.kind === "photo");

  return <li className="inbox-reply-group">
    <h4 dir="auto">{resource.title}</h4>
    {offset > 0 && next.loading && <p role="status"><Spinner /> Loading items…</p>}
    {offset > 0 && next.error && <p role="alert">Couldn’t load these items.{" "}
      <Button variant="quiet" onClick={next.reload}>Retry</Button>
    </p>}
    {offset > 0 && !next.loading && !next.error && !rows.length && <p>No more items.</p>}
    {photos.length > 0 && <ul className="inbox-reply-photo-grid" aria-label="Photos">
      {photos.map(({ item }) => <ReplyPhoto key={item.id} item={item}
        name={item.title || item.filename || resource.title} selected={selected.has(item.id)}
        changeItem={changeItem} preview={preview} />)}
    </ul>}
    <ul>
      {page.filter(({ item }) => item.kind !== "photo").map(({ item }) => {
        const name = item.title || item.filename || resource.title;
        const media = isResourceMedia(item);
        const included = Boolean(item.text && text.includes(item.text));
        return <li className="inbox-reply-item" key={item.id}>
          <Button variant="quiet" className="inbox-reply-preview" aria-label={`Preview ${name}`}
            aria-haspopup="dialog" onClick={() => preview(item)}>
            <span><strong dir="auto">{name}</strong><small>{kinds[item.kind]}</small></span>
          </Button>
          {media ? <label className="inbox-reply-check">
            <input type="checkbox" checked={selected.has(item.id)} aria-label={`Include ${name}`}
              onChange={() => changeItem(item)} />
            Include
          </label> : <Button variant="secondary" aria-label={`Insert ${name}`} onClick={() => changeItem(item)}
            disabled={included || !item.text || !canSendReplyText(`${text}\n\n${item.text}`)}>
            {included ? "In reply" : "Insert text"}
          </Button>}
        </li>;
      })}
    </ul>
    {(offset > 0 || rows.length > pageSize) && <div className="inbox-reply-pages">
      <Button variant="quiet" disabled={!offset} onClick={() => setOffset(offset - pageSize)}>Previous items</Button>
      <Button variant="quiet" disabled={rows.length <= pageSize} onClick={() => setOffset(offset + pageSize)}>More items</Button>
    </div>}
  </li>;
}

export default function ReplySuggestions({ conversationId, source, prepared, blocked, onError, refresh, send }: {
  conversationId: string; source?: RecommendationSource; prepared?: PreparedReply; blocked: boolean;
  onError: (error: unknown) => void; refresh: () => void;
  send: (source: RecommendationSource, draft: TextDraft, items: readonly ResourceMedia[]) => boolean;
}) {
  const [state, setState] = useState<State>();
  const [text, setText] = useState("");
  const [selected, setSelected] = useState(new Map<string, ResourceMedia>());
  const [textSources, setTextSources] = useState<Item[]>([]);
  const [preview, setPreview] = useState<Item>();
  const [notice, setNotice] = useState("");
  const [generation, setGeneration] = useState(0);
  const [loadingPhotos, setLoadingPhotos] = useState(false);
  const request = useRef<AbortController | null>(null);
  const launch = useRef<HTMLButtonElement>(null);
  const preparedLaunch = useRef<HTMLButtonElement>(null);
  const input = useId();
  useLayoutEffect(() => () => request.current?.abort(), []);

  function dismiss() {
    const fromPrepared = state?.status === "ready" ? Boolean(state.source.generation) : state?.prepared;
    request.current?.abort();
    request.current = null;
    setPreview(undefined);
    setState(undefined);
    setNotice("");
    setLoadingPhotos(false);
    requestAnimationFrame(() => (fromPrepared ? preparedLaunch.current ?? launch.current : launch.current)?.focus());
  }

  const preparedSource = prepared?.source;
  const suggestion = prepared?.suggestion;
  const manualSource = source ?? (suggestion?.text ? preparedSource : undefined);

  async function generate(usePrepared = false) {
    const target = usePrepared ? preparedSource : manualSource;
    if (!target || request.current || blocked) return;
    const currentSource = usePrepared ? target : { messageId: target.messageId, readVersion: target.readVersion };
    const controller = new AbortController();
    request.current = controller;
    setState({ status: "loading", prepared: usePrepared });
    setNotice("");
    try {
      const result = usePrepared && suggestion
        ? await loadReplyResources(conversationId, suggestion, controller.signal)
        : await loadReplySuggestion(conversationId, currentSource, controller.signal);
      if (usePrepared) await requirePreparedSource(conversationId, currentSource, controller.signal);
      if (controller.signal.aborted) return;
      setText(result.text ?? "");
      setSelected(new Map());
      setTextSources(result.groups.flat().map(({ item }) => item)
        .filter((item) => item.kind === "text" && Boolean(item.text && result.text?.includes(item.text))));
      setGeneration((value) => value + 1);
      setState({ status: "ready", result, source: currentSource });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof NewCustomerMessage) {
        dismiss();
        setNotice("The conversation changed. Refreshing…");
        refresh();
      } else {
        onError(error);
        setState({ status: "error", prepared: usePrepared });
      }
    } finally {
      if (request.current === controller) request.current = null;
    }
  }

  function changeItem(item: Item) {
    if (isResourceMedia(item)) {
      setSelected((current) => {
        const next = new Map(current);
        if (!next.delete(item.id)) next.set(item.id, item);
        return next;
      });
    } else if (item.text && !text.includes(item.text) && canSendReplyText(`${text}\n\n${item.text}`)) {
      setText(`${text}\n\n${item.text}`);
      setTextSources((current) => current.some(({ id }) => id === item.id) ? current : [...current, item]);
    }
  }

  const result = state?.status === "ready" ? state.result : undefined;
  const editable = result && !result.needsHelp && result.text !== null;
  const stale = state?.status === "ready" && state.source.generation !== undefined
    && (state.source.generation !== preparedSource?.generation || prepared?.status !== "ready");
  const canApprove = editable && !blocked && !stale && !loadingPhotos && canSendReplyText(text);
  const hasPhotoPages = result?.groups.some((group) =>
    group.length > pageSize || group.some(({ item }) => item.kind === "photo"));

  async function includeAllPhotos() {
    if (!result || blocked || stale || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLoadingPhotos(true);
    setNotice("");
    try {
      const galleries = await Promise.all(result.groups.map(([{ resource }]) =>
        loadRecommendedPhotos(conversationId, resource.id, controller.signal)));
      if (controller.signal.aborted) return;
      const photos = galleries.flat();
      if (!photos.length) {
        setNotice("No recommended photos are available.");
        return;
      }
      setSelected((current) => new Map([...current, ...photos.map((photo) => [photo.id, photo] as const)]));
    } catch (error) {
      if (controller.signal.aborted) return;
      onError(error);
      setNotice("Couldn’t load all photos. Your selection is unchanged.");
      controller.abort();
    } finally {
      if (request.current === controller) {
        request.current = null;
        setLoadingPhotos(false);
      }
    }
  }

  function approve() {
    if (!canApprove || state?.status !== "ready") return;
    const sourceIds = textSources.filter((item) => item.text && text.includes(item.text))
      .map((item) => item.id).slice(0, 10);
    if (!send(state.source, { text, sourceIds }, [...selected.values()])) {
      setNotice("Another send is in progress. Try again when it finishes.");
      return;
    }
    dismiss();
  }

  const label = prepared && prepared.status in preparationLabels
    ? preparationLabels[prepared.status as keyof typeof preparationLabels] : undefined;
  if (!manualSource && !suggestion && !label && !state) return null;
  return <div className="inbox-reply-launch">
    {label && <span role="status">{label}</span>}
    {suggestion && <div className="inbox-prepared-reply" role="status">
      {suggestion.needsHelp ? "Human assistance required."
        : suggestion.text ? <>
          <strong>Prepared reply</strong>
          <p dir="auto">{suggestion.text}</p>
          {suggestion.ids.length > 0 && <small>
            {suggestion.ids.length} recommended {suggestion.ids.length === 1 ? "resource" : "resources"}
          </small>}
        </>
          : "No reply suggested for this message."}
    </div>}
    {suggestion?.text && preparedSource && <Button ref={preparedLaunch} variant="secondary" aria-haspopup="dialog"
      disabled={blocked} onClick={() => void generate(true)}>Review prepared reply</Button>}
    {manualSource &&
    <Button ref={launch} variant="quiet" aria-haspopup="dialog" disabled={blocked}
      onClick={() => void generate()}>
      <SparkleIcon size={17} aria-hidden="true" /> Suggest reply
    </Button>}
    {!state && notice && <span role="status">{notice}</span>}
    {state && <LibraryDialog title="Reply suggestion" close={dismiss} className="inbox-reply-dialog">
      <div className="library-dialog-body">
        {state.status === "loading" && <p role="status"><Spinner /> Loading reply…</p>}
        {state.status === "error" && <p role="alert">Couldn’t load the reply. Try again or write a message.</p>}
        {result?.needsHelp && <div className="inbox-reply-handoff" role="status">
          <UserCircleIcon size={22} aria-hidden="true" />
          <div><strong>Human assistance required</strong><p>Review the request and respond manually.</p></div>
        </div>}
        {result && !result.needsHelp && result.text === null &&
          <p role="status">No reply suggested for this message.</p>}
        {editable && <>
          <div className="inbox-reply-field">
            <label htmlFor={input}>Reply draft</label>
            <textarea id={input} rows={4} dir="auto" value={text} maxLength={8192}
              onChange={(event) => setText(event.target.value)} />
            {!canSendReplyText(text) && <p role="status">Enter a message of up to 4,096 characters.</p>}
          </div>
          {Boolean(result.groups.length) && <section aria-label="Recommended resources">
            <div className="inbox-reply-resources-head">
              <h3>Recommended resources</h3>
              {hasPhotoPages && <Button variant="secondary" disabled={blocked || stale}
                loading={loadingPhotos} loadingLabel="Loading photos…" onClick={() => void includeAllPhotos()}>
                Include all photos
              </Button>}
            </div>
            <ul className="inbox-reply-groups" key={generation}>
              {result.groups.map((group) => <ReplyResourceGroup key={group[0].resource.id} initial={group}
                conversationId={conversationId} selected={selected} text={text} changeItem={changeItem} preview={setPreview} />)}
            </ul>
          </section>}
          {result.unavailable && <p role="status">Some recommended resources are no longer available.</p>}
          {selected.size > 0 && <details className="inbox-reply-selected">
            <summary>Selected attachments ({selected.size})</summary>
            <ul>{[...selected.values()].map((item) => <li key={item.id} dir="auto">
              {item.title || item.filename}{" "}
              <Button variant="quiet" onClick={() => changeItem(item)}>Remove</Button>
            </li>)}</ul>
          </details>}
          {selected.size > 0 && <p>Attachments are sent first. If one can’t be confirmed, the reply stops.</p>}
        </>}
        {notice && <p role="status">{notice}</p>}
        {stale && <p role="status">This prepared reply has changed. Review the latest suggestion before sending.</p>}
      </div>
      <footer className="library-dialog-actions">
        <Button variant="quiet" onClick={dismiss}>Dismiss</Button>
        {state.status === "error" && (state.prepared ? preparedSource : manualSource)
          && <Button variant="secondary" disabled={blocked} onClick={() => void generate(state.prepared)}>
            Try again
          </Button>}
        {state.status === "ready" && manualSource && <Button variant="secondary" disabled={blocked || loadingPhotos}
          onClick={() => void generate()}>
          <ArrowClockwiseIcon size={17} aria-hidden="true" /> Regenerate
        </Button>}
        {editable && <Button disabled={!canApprove} onClick={approve}>
          <PaperPlaneTiltIcon size={17} aria-hidden="true" />
          {selected.size ? `Send reply + ${selected.size}` : "Send reply only"}
        </Button>}
      </footer>
      {preview && <ItemPreview item={preview} close={() => setPreview(undefined)} />}
    </LibraryDialog>}
  </div>;
}
