import {
  ArrowDownIcon, ArrowLeftIcon, CheckIcon, ChecksIcon, ClockIcon, IdentificationCardIcon, ImageSquareIcon, PaperPlaneTiltIcon,
  WarningCircleIcon, WhatsappLogoIcon,
} from "@phosphor-icons/react";
import {
  lazy, memo, Suspense, useCallback, useContext, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState,
  type FormEvent,
} from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { Button } from "../../components/ui/Button";
import { Spinner } from "../../components/ui/Spinner";
import { ApiError, isRecord } from "../../lib/api";
import { readActionTarget } from "./actionTarget";
import { AI_UNAVAILABLE, getAIAvailability } from "./aiAvailability";
import { NotificationButton } from "../notifications/NotificationButton";
import { NotificationContext } from "../notifications/notificationContext";
import { DraftContext } from "./draftContext";
import { isResourceMedia, type Item, type ResourceMedia } from "../resources/api";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { attachmentUrl, getConversation, listMessages, markRead, type Conversation, type DeliveryUpdate, type Message } from "./api";
import {
  accountName, contactName, continuesMessage, errorText, formatDay, formatTime, fullTime, groupTimelinePhotos,
  mergedMessages, messageKey, sameMessage, type PhotoMessage,
} from "./presentation";
import { useCursorPages } from "./useCursorPages";
import { useScrollSentinel } from "./useScrollSentinel";
import { ContactAvatar } from "./ContactAvatar";
import { ConversationLabels } from "./labels/ConversationLabels";
import type { CatalogView } from "./labels/LabelUI";
import { StopAutomaticSending } from "./StopAutomaticSending";
import { latestRecommendationMessage, recordRecommendationFeedback, type RecommendationSource } from "./recommendations";
import { getPreparedReply } from "./replySuggestions";
import type { SidebarTab } from "./ResourcePicker";
import { AttachmentView } from "./media/AttachmentView";
import { ImageViewer } from "./media/ImageViewer";
import { MediaComposer } from "./media/MediaComposer";
import type { MediaDraft } from "./media/formats";
import type { MediaSendResult, ResourceBatch, TextDraft } from "./useOutbox";
import "./media/media.css";

const ResourcePicker = lazy(() => import("./ResourcePicker"));
const ResourceRecommendations = lazy(() => import("./ResourceRecommendations")
  .then((module) => ({ default: module.ResourceRecommendations })));
const ReplySuggestions = lazy(() => import("./ReplySuggestions"));
const emptyMessages: Message[] = [];
const nearBottom = (element: HTMLElement) => element.scrollHeight - element.clientHeight - element.scrollTop < 80;

function foreground() {
  return document.visibilityState === "visible" && document.hasFocus();
}

function useForeground() {
  const [active, setActive] = useState(foreground);
  useEffect(() => {
    const update = () => setActive(foreground());
    document.addEventListener("visibilitychange", update);
    window.addEventListener("focus", update);
    window.addEventListener("blur", update);
    return () => {
      document.removeEventListener("visibilitychange", update);
      window.removeEventListener("focus", update);
      window.removeEventListener("blur", update);
    };
  }, []);
  return active;
}

function Delivery({ status, compact }: { status: string; compact?: boolean }) {
  const statuses = {
    pending: { icon: ClockIcon, label: "Pending" }, sent: { icon: CheckIcon, label: "Sent" },
    delivered: { icon: ChecksIcon, label: "Delivered" }, read: { icon: ChecksIcon, label: "Read" },
    failed: { icon: WarningCircleIcon, label: "Failed" },
  };
  const state = Object.entries(statuses).find(([key]) => key === status)?.[1];
  if (!state) return <span>{status}</span>;
  return (
    <span className="inbox-delivery" data-status={status} title={state.label}>
      <state.icon size={16} aria-hidden="true" />
      <span className={compact ? "ui-visually-hidden" : undefined}>{state.label}</span>
    </span>
  );
}

const Bubble = memo(function Bubble({ message, continued }: { message: Message; continued: boolean }) {
  return (
    <div className={`inbox-message inbox-message--${message.direction}`}
      data-message={messageKey(message)} data-continued={continued}>
      <div className="inbox-bubble">
        {message.replyId && (
          <blockquote dir="auto">
            {message.reply?.text || (message.reply ? `${message.reply.type} message` : "Original message unavailable")}
          </blockquote>
        )}
        {message.attachments.map((attachment) => (
          <AttachmentView attachment={attachment} key={attachment.id} />
        ))}
        {message.text && <p dir="auto">{message.text}</p>}
        {!message.text && !message.attachments.length && <p>{message.type} message</p>}
        <footer>
          <time dateTime={message.timestamp} title={fullTime(message.timestamp)}>{formatTime(message.timestamp)}</time>
          {message.direction === "outbound" && <Delivery status={message.status} />}
        </footer>
      </div>
    </div>
  );
}, (previous, next) => previous.continued === next.continued && sameMessage(previous.message, next.message));

function PhotoTile({ message, index, hiddenCount, open }: {
  message: PhotoMessage; index: number; hiddenCount: number; open: () => void;
}) {
  const [failed, setFailed] = useState(false);
  const [photo] = message.attachments;
  const unavailable = failed || photo.availability !== "available";
  const placeholder = photo.availability === "pending" ? "Preparing…" : "Image unavailable";
  const time = formatTime(message.timestamp);
  return <button type="button" className="inbox-album-tile" onClick={open}
    aria-label={hiddenCount ? `View ${hiddenCount} more photos`
      : `View photo ${index + 1}, ${time}${unavailable ? `, ${placeholder}` : ""}${message.direction === "outbound" ? `, ${message.status}` : ""}`}>
    {unavailable ? <span className="inbox-album-placeholder" aria-hidden="true">
      <ImageSquareIcon size={24} /> {placeholder}
    </span> : <img src={attachmentUrl(photo.id)} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} />}
    {hiddenCount ? <span className="inbox-album-more" aria-hidden="true">+{hiddenCount}</span>
      : <span className="inbox-album-stamp" aria-hidden="true">
        <time dateTime={message.timestamp} title={fullTime(message.timestamp)}>{time}</time>
        {message.direction === "outbound" && <Delivery status={message.status} compact />}
      </span>}
  </button>;
}

function PhotoAlbum({ photos, continued }: { photos: PhotoMessage[]; continued: boolean }) {
  const [opened, setOpened] = useState<string>();
  const index = photos.findIndex((photo) => messageKey(photo) === opened);
  const current = photos[index];
  const first = photos[0];
  const failedCount = photos.filter((photo) => photo.status === "failed").length;
  return <div className={`inbox-message inbox-message--${first.direction}`}
    data-message={messageKey(first)} data-continued={continued}>
    <div className="inbox-album" role="group" aria-label={`Photo album, ${photos.length} photos`}>
      <div className="inbox-album-grid">
        {photos.slice(0, 4).map((message, tile) => (
          <PhotoTile key={message.attachments[0].id} message={message} index={tile}
            hiddenCount={tile === 3 && photos.length > 4 ? photos.length - 3 : 0}
            open={() => setOpened(messageKey(message))} />
        ))}
      </div>
      {failedCount > 0 && <p className="inbox-album-error">{failedCount} {failedCount === 1 ? "photo" : "photos"} failed to send</p>}
      {current && <ImageViewer attachment={current.attachments[0]} close={() => setOpened(undefined)}
        navigation={{ index, total: photos.length, move: (offset) => {
          const next = photos[index + offset];
          if (next) setOpened(messageKey(next));
        } }}
        details={<>
          <time dateTime={current.timestamp} title={fullTime(current.timestamp)}>{formatTime(current.timestamp)}</time>
          {current.direction === "outbound" && <Delivery status={current.status} />}
        </>}
      />}
    </div>
  </div>;
}

type Props = {
  id: string; revision: number; inboundRevision: number; preparationRevision: number; ficheRevision: number;
  preview?: Conversation; metadata?: Conversation; confirmed?: Message[];
  catalog: CatalogView; onLabelsChanged: () => void;
  deliveryUpdates: DeliveryUpdate[];
  reconcile: (id: string, messages: Message[]) => void;
  sending?: boolean; unconfirmed?: boolean; sendError?: string;
  uploadProgress?: number;
  onError: (error: unknown) => void; onRead: () => void;
  send: (id: string, draft: TextDraft, rejected: (draft: TextDraft) => void) => boolean;
  sendAttachment: (id: string, media: MediaDraft, caption: string) => Promise<MediaSendResult>;
  sendResources: (id: string, items: readonly ResourceMedia[]) => boolean;
  sendReply: (id: string, source: RecommendationSource, draft: TextDraft, items: readonly ResourceMedia[]) => boolean;
  batch?: ResourceBatch;
  resumeResources: (id: string) => void;
  discardResources: (id: string) => void;
  checkSend: (id: string, rejected: (draft: TextDraft) => void) => void;
};

export function ChatPanel(props: Props) {
  const location = useLocation();
  const navigate = useNavigate();
  const [actionTarget] = useState(() => readActionTarget(location.search));
  const notifications = useContext(NotificationContext);
  const drafts = useContext(DraftContext);
  const fromNotification = isRecord(location.state) && typeof location.state.notification === "string";
  const pilotageSearch = isRecord(location.state) && typeof location.state.pilotageSearch === "string"
    ? location.state.pilotageSearch : undefined;
  const { id, preview, revision, inboundRevision, preparationRevision, ficheRevision, confirmed = emptyMessages, deliveryUpdates, reconcile, sending, unconfirmed, sendError,
    onError, onRead, send, sendAttachment, sendResources, sendReply, batch, resumeResources, discardResources,
    checkSend, uploadProgress } = props;
  const loadPrepared = useCallback((signal: AbortSignal) => getPreparedReply(id, signal), [id]);
  const preparedExpired = useCallback(() => onError(new ApiError(401)), [onError]);
  const prepared = useLibraryQuery(loadPrepared, preparedExpired, true,
    `${revision}:${inboundRevision}:${preparationRevision}`);
  const availability = useLibraryQuery(getAIAvailability, preparedExpired, true, `${inboundRevision}:${preparationRevision}`);
  const aiUnavailable = availability.data === false;
  const refreshAvailability = useEffectEvent(availability.reload);
  useEffect(() => {
    const onFocus = () => refreshAvailability();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, []);
  const latestInboundRevision = useRef(inboundRevision);
  useLayoutEffect(() => { latestInboundRevision.current = inboundRevision; }, [inboundRevision]);
  const load = useCallback(async (cursor: string | null, signal: AbortSignal) => {
    // The read version is captured before fetching the messages it describes.
    const inbound = latestInboundRevision.current;
    const context = cursor ? undefined : { details: await getConversation(id, signal), inbound };
    return { ...await listMessages(id, cursor, signal), context };
  }, [id]);
  const reconcileHistory = useCallback((items: Message[]) => reconcile(id, items), [id, reconcile]);
  const history = useCursorPages<Message, { details: Conversation; inbound: number }>(id, load, onError, reconcileHistory);
  const { refresh } = history;
  const lastRevision = useRef(revision);
  useEffect(() => {
    if (lastRevision.current === revision) return;
    lastRevision.current = revision;
    refresh();
  }, [revision, refresh]);

  const details = history.snapshot?.context?.details;
  const contact = preview ?? details;
  const labelSummary = props.metadata ?? contact;
  const assistance = [details?.assistance, preview?.assistance, props.metadata?.assistance]
    .reduce<Conversation["assistance"]>((latest, value) =>
      value && value.revision >= (latest?.revision ?? 0) ? value : latest, null);
  const messages = useMemo(
    () => mergedMessages(history.snapshot?.items ?? emptyMessages, confirmed, deliveryUpdates),
    [confirmed, history.snapshot?.items, deliveryUpdates],
  );
  const { rows, albumStarts } = useMemo(() => groupTimelinePhotos(messages), [messages]);
  const scroll = useRef<HTMLDivElement>(null);
  const timelineItems = useRef<HTMLDivElement>(null);
  const openedAtLatest = useRef(false);
  const [atBottom, setAtBottom] = useState(true);
  const stick = useRef(true);
  const anchor = useRef<{ id: string; top: number } | null>(null);
  const historyReady = Boolean(history.snapshot);

  const remember = useCallback(() => {
    const element = scroll.current;
    if (!element) return;
    const top = element.getBoundingClientRect().top;
    const first = Array.from(element.querySelectorAll<HTMLElement>("[data-message]"))
      .find((row) => row.getBoundingClientRect().bottom > top);
    anchor.current = first?.dataset.message ? {
      id: first.dataset.message, top: first.getBoundingClientRect().top - top,
    } : null;
  }, []);

  const positionTimeline = useCallback(() => {
    const element = scroll.current;
    if (!element) return;
    if (stick.current) {
      element.scrollTop = element.scrollHeight;
    } else if (anchor.current) {
      const rowKey = albumStarts.get(anchor.current.id) ?? anchor.current.id;
      const row = element.querySelector(`[data-message="${CSS.escape(rowKey)}"]`);
      if (row) {
        element.scrollTop += row.getBoundingClientRect().top - element.getBoundingClientRect().top - anchor.current.top;
      }
    }
    remember();
  }, [albumStarts, remember]);

  useLayoutEffect(() => {
    if (historyReady && !openedAtLatest.current) {
      openedAtLatest.current = true;
      stick.current = true;
    }
    positionTimeline();
  }, [historyReady, messages, history.loadingMore, history.snapshot?.next, history.error, positionTimeline]);

  const repositionOnResize = useEffectEvent(positionTimeline);
  useEffect(() => {
    const viewport = scroll.current;
    const items = timelineItems.current;
    if (!viewport || !items || typeof ResizeObserver !== "function") return;
    // Media, fonts, and the mobile keyboard can change the timeline after React renders it.
    const observer = new ResizeObserver(() => repositionOnResize());
    observer.observe(viewport);
    observer.observe(items);
    return () => observer.disconnect();
  }, []);

  function updateScroll() {
    if (!scroll.current || !openedAtLatest.current) return;
    stick.current = nearBottom(scroll.current);
    setAtBottom(stick.current);
    remember();
  }

  function jumpToLatest() {
    stick.current = true;
    setAtBottom(true);
    positionTimeline();
  }

  const hasOlder = Boolean(history.snapshot?.next);
  const older = useScrollSentinel(scroll, hasOlder && !history.loadingMore && !history.error, history.more);
  const active = useForeground();
  const attempted = useRef<number | null>(null);
  const pendingReads = useRef(new Map<number, AbortController>());
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const requests = pendingReads.current;
    if (window.matchMedia("(max-width: 767px)").matches) heading.current?.focus({ preventScroll: true });
    return () => {
      requests.forEach((request) => request.abort());
      requests.clear();
    };
  }, [id]);
  const [readError, setReadError] = useState<string>();
  const mark = async (version: number) => {
    if (pendingReads.current.has(version)) return;
    const controller = new AbortController();
    pendingReads.current.set(version, controller);
    attempted.current = version;
    try {
      await markRead(id, version, controller.signal);
      if (controller.signal.aborted) return;
      setReadError(undefined);
      onRead();
      refresh();
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 409) {
        refresh();
        onRead();
        return;
      }
      onError(error);
      setReadError("Couldn’t clear unread messages. Try marking this conversation as read again.");
    } finally {
      if (pendingReads.current.get(version) === controller) pendingReads.current.delete(version);
    }
  };
  const markVisible = useEffectEvent(mark);
  useEffect(() => {
    if (active && atBottom && details?.unread && attempted.current !== details.readVersion) {
      void markVisible(details.readVersion);
    }
  }, [active, atBottom, details]);

  const [draft, setDraft] = useState<TextDraft>(() => drafts?.get(id)?.draft ?? { text: "", sourceIds: [] });
  const [draftResources] = useState(() =>
    drafts?.get(id)?.resources ?? new Map<string, { reviewId: string; resourceId: string }>(),
  );
  useLayoutEffect(() => {
    if (!drafts) return;
    if (draft.text || draft.sourceIds.length) drafts.set(id, { draft, resources: draftResources });
    else drafts.delete(id);
  }, [draft, draftResources, drafts, id]);
  const draftInput = useRef<HTMLTextAreaElement>(null);
  const [pickerTab, setPickerTab] = useState<SidebarTab | undefined>(
    actionTarget && actionTarget.control !== "assistance" ? "fiche" : undefined,
  );
  const [sourceId, setSourceId] = useState<string>();
  const [sourceNotice, setSourceNotice] = useState("");
  const { loadingMore, error: historyError, more: loadOlder } = history;
  useEffect(() => {
    if (!sourceId || pickerTab || loadingMore || (!historyReady && !historyError)) return;
    const frame = requestAnimationFrame(() => {
      const message = messages.find((item) => item.id === sourceId);
      const viewport = scroll.current;
      if (message && viewport) {
        const key = messageKey(message);
        const row = viewport.querySelector<HTMLElement>(`[data-message="${CSS.escape(albumStarts.get(key) ?? key)}"]`);
        if (row) {
          stick.current = false;
          viewport.scrollTop += row.getBoundingClientRect().top - viewport.getBoundingClientRect().top - 24;
          row.tabIndex = -1;
          row.focus({ preventScroll: true });
          setAtBottom(nearBottom(viewport));
          remember();
          setSourceId(undefined);
          return;
        }
      }
      if (hasOlder && !historyError) loadOlder();
      else {
        setSourceNotice("Le message source n’est pas disponible dans cette conversation.");
        setSourceId(undefined);
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [sourceId, pickerTab, loadingMore, historyError, historyReady, loadOlder, hasOlder, messages, albumStarts, remember]);
  const [recording, setRecording] = useState(false);
  const restore = (failed: TextDraft) => setDraft((value) => value.text ? value : failed);
  const messagingAvailable = Boolean(details?.account.active);
  const sendBlocked = Boolean(sending || unconfirmed || batch?.running);
  const recommendationMessage = details && history.snapshot?.context?.inbound === inboundRevision
    && details.readVersion >= (preview?.readVersion ?? 0) && !history.error
    ? latestRecommendationMessage(messages) : undefined;
  const recommendationKey = recommendationMessage && details
    ? JSON.stringify([inboundRevision, details.readVersion, recommendationMessage]) : undefined;
  const [review, setReview] = useState<{ key: string; id: string }>();
  const activeReview = review && review.key === recommendationKey ? review.id : undefined;
  const canSend = messagingAvailable && Boolean(draft.text.trim()) && !sendBlocked && !recording
    && Array.from(draft.text).length <= 4096 && !draft.text.includes("\0");
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!canSend || !send(id, draft, restore)) return;
    const selected = draft.sourceIds.flatMap((itemId) => {
      const item = draftResources.get(itemId);
      return item && item.reviewId === activeReview ? [item.resourceId] : [];
    });
    if (selected.length) reportFeedback(activeReview, selected);
    draftResources.clear();
    setDraft({ text: "", sourceIds: [] });
    jumpToLatest();
  }

  function sendMedia(media: MediaDraft, caption: string) {
    jumpToLatest();
    return sendAttachment(id, media, caption);
  }

  function sendSelectedResources(items: readonly ResourceMedia[]) {
    if (!sendResources(id, items)) return false;
    jumpToLatest();
    return true;
  }

  function reportFeedback(reviewId: string | undefined, resourceIds: readonly string[]) {
    if (reviewId) void recordRecommendationFeedback(reviewId, resourceIds).catch(onError);
  }

  function sendRecommendation(item: Item) {
    if (isResourceMedia(item)) {
      if (!sendSelectedResources([item])) return false;
    } else {
      if (!item.text?.trim() || Array.from(item.text).length > 4096 || item.text.includes("\0")) return false;
      if (!send(id, { text: item.text, sourceIds: [item.id] }, restore)) return false;
      jumpToLatest();
    }
    reportFeedback(activeReview, [item.resource_id]);
    return true;
  }

  function insertResourceText(item: Item) {
    if (!item.text || (!draft.sourceIds.includes(item.id) && draft.sourceIds.length >= 10)) return false;
    const text = item.text;
    if (activeReview) draftResources.set(item.id, { reviewId: activeReview, resourceId: item.resource_id });
    else draftResources.delete(item.id);
    setDraft((current) => ({
      text: current.text ? `${current.text}\n\n${text}` : text,
      sourceIds: [...new Set([...current.sourceIds, item.id])],
    }));
    requestAnimationFrame(() => draftInput.current?.focus());
    return true;
  }

  return (
    <section className="inbox-chat" aria-label="Conversation">
      <header className="inbox-chat-head">
        {fromNotification ? <button className="ui-icon-button" type="button" aria-label="Retour aux notifications"
          onClick={() => { void navigate(-1); notifications?.open(); }}><ArrowLeftIcon size={23} /></button> :
        actionTarget || pilotageSearch !== undefined ? <Link className="ui-icon-button" to={{ pathname: "/pilotage", search: pilotageSearch }}
          onClick={(event) => {
            if (pilotageSearch !== undefined && event.button === 0 && !event.metaKey && !event.ctrlKey &&
                !event.shiftKey && !event.altKey) {
              event.preventDefault();
              void navigate(-1);
            }
          }} aria-label="Retour au pilotage" title="Retour au pilotage"><ArrowLeftIcon size={23} /></Link> :
        <Link className="ui-icon-button inbox-back" to={{ pathname: "/conversations", search: location.search }}
          replace aria-label="Back to conversations">
          <ArrowLeftIcon size={23} />
        </Link>}
        {contact && <ContactAvatar name={contact.contact.name} />}
        <div className="inbox-chat-title">
          <h2 dir="auto" tabIndex={-1} ref={heading}>{contact ? contactName(contact) : "Conversation"}</h2>
          {contact && <p dir="auto">
            {contact.contact.name?.trim() ? contact.contact.phone : accountName(contact.account)}
          </p>}
        </div>
        {contact && (
          <span className="inbox-channel" title={`WhatsApp · ${accountName(contact.account)}`}>
            <WhatsappLogoIcon size={17} aria-hidden="true" /> WhatsApp
          </span>
        )}
        {details && details.unread > 0 && (
          <button className="ui-icon-button" type="button" title="Mark as read" aria-label="Mark as read"
            onClick={() => void mark(details.readVersion)}>
            <ChecksIcon size={22} aria-hidden="true" />
          </button>
        )}
        <button className="ui-icon-button" type="button" title="Fiche client" aria-label="Ouvrir la fiche client" aria-haspopup="dialog"
          onClick={() => setPickerTab("fiche")}><IdentificationCardIcon size={22} aria-hidden="true" /></button>
        <StopAutomaticSending onError={onError} />
        <NotificationButton compact />
      </header>
      {labelSummary && <ConversationLabels conversation={labelSummary} assistance={assistance}
        assistanceTarget={actionTarget?.control === "assistance" ? actionTarget.recordId : undefined}
        catalog={props.catalog} changed={props.onLabelsChanged} onError={onError} messages={messages}
        onSource={(messageId) => { setSourceNotice(""); setSourceId(messageId); }} />}
      <div className="inbox-timeline-frame">
        <div className="inbox-timeline" ref={scroll} onScroll={updateScroll} tabIndex={0} aria-label="Message history">
          {hasOlder && !history.error && (
            <div className="inbox-page-more" ref={older}>
              <Button variant="quiet" loading={history.loadingMore} loadingLabel="Loading older messages"
                onClick={history.more}>Load older messages</Button>
            </div>
          )}
          {!history.snapshot && !history.error && <div className="inbox-feedback"><Spinner label="Loading messages" /> Loading messages…</div>}
          {history.error ? (
            <div className="inbox-feedback">
              <p role="alert">{errorText(history.error, "Couldn’t load messages.")}</p>
              <Button variant="secondary" onClick={refresh}>Retry</Button>
            </div>
          ) : null}
          {history.snapshot && !messages.length && <div className="inbox-feedback"><p>No messages yet.</p></div>}
          <div className="inbox-timeline-items" ref={timelineItems}>
            {rows.map(({ message, photos }, index) => {
              const previousRow = rows[index - 1];
              const previous = previousRow?.photos?.at(-1) ?? previousRow?.message;
              const day = formatDay(message.timestamp);
              const sameDay = previous && formatDay(previous.timestamp) === day;
              const continued = Boolean(previous && continuesMessage(previous, message));
              return (
                <div key={messageKey(message)}>
                  {!sameDay && <div className="inbox-date"><span>{day}</span></div>}
                  {photos ? <PhotoAlbum photos={photos} continued={continued} />
                    : <Bubble message={message} continued={continued} />}
                </div>
              );
            })}
          </div>
        </div>
        {!atBottom && <Button className="inbox-jump" variant="secondary" onClick={jumpToLatest}>
          <ArrowDownIcon aria-hidden="true" /> Latest
        </Button>}
      </div>
      <form className="inbox-composer" onSubmit={submit}>
        <div className="inbox-assistance-tools">
          {!recording && aiUnavailable && <p role="status" lang="fr">{AI_UNAVAILABLE}</p>}
          {!recording && !aiUnavailable && <Suspense fallback={null}>
            <ReplySuggestions key={recommendationKey ?? inboundRevision} conversationId={id}
              source={recommendationMessage && details
                ? { messageId: recommendationMessage.id, readVersion: details.readVersion } : undefined}
              prepared={prepared.data}
              blocked={!messagingAvailable || sendBlocked || Boolean(batch)} onError={onError}
              refresh={() => { refresh(); prepared.reload(); }}
              send={(source, reply, items) => {
                if (!sendReply(id, source, reply, items)) return false;
                jumpToLatest();
                return true;
              }} />
          </Suspense>}
          {!aiUnavailable && recommendationMessage && details && recommendationKey && <Suspense fallback={null}>
          <ResourceRecommendations
            key={recommendationKey}
            conversationId={id} source={{ messageId: recommendationMessage.id, readVersion: details.readVersion }}
            blocked={!messagingAvailable || recording || sendBlocked || Boolean(batch)}
            hidden={recording} browse={() => setPickerTab("resources")} send={sendRecommendation}
            sendPhotos={(items) => {
              if (!sendSelectedResources(items)) return false;
              reportFeedback(activeReview, items.map((item) => item.resource_id));
              return true;
            }}
            focusComposer={() => draftInput.current?.focus()} onError={onError} refresh={refresh}
            onReview={(reviewId) => setReview(reviewId ? { key: recommendationKey, id: reviewId } : undefined)}
            onDismiss={(reviewId) => {
              reportFeedback(reviewId, []);
              setReview(undefined);
            }}
          />
          </Suspense>}
        </div>
        {readError && <p role="alert">{readError}</p>}
        {sourceNotice && <p role="status">{sourceNotice}</p>}
        {sendError && <p role="alert">{sendError}</p>}
        {batch?.running ? <p role="status">{batch.reply && batch.next === batch.items.length
          ? "Preparing to send the approved reply…" : `Sending attachment ${batch.next + 1} of ${batch.items.length}…`}</p>
          : sending && <p role="status">{uploadProgress !== undefined && uploadProgress < 1
          ? `Uploading attachment · ${Math.floor(uploadProgress * 100)}%` : "Sending message…"}</p>}
        {unconfirmed && <Button variant="secondary" disabled={sending}
          onClick={() => checkSend(id, restore)}>Check send</Button>}
        {batch && !batch.running && <div className="inbox-batch-controls">
          <p role="status">Batch paused · {batch.items.length - batch.next} remaining</p>
          <Button variant="secondary" disabled={!messagingAvailable || sendBlocked}
            onClick={() => resumeResources(id)}>Resume batch</Button>
          <Button variant="quiet" onClick={() => discardResources(id)}>Discard remaining</Button>
        </div>}
        <div className="inbox-compose-row" data-recording={recording}>
          <MediaComposer
            disabled={!messagingAvailable || Boolean(!batch?.running && (sending || unconfirmed))}
            resourcesDisabled={!messagingAvailable}
            batchSending={Boolean(batch?.running)}
            progress={uploadProgress} sending={sending && !batch?.running} sendError={sendError}
            send={sendMedia} onRecording={setRecording} openResources={() => setPickerTab("resources")}
          />
          {!recording && <div className="inbox-compose-box">
            <label className="ui-visually-hidden" htmlFor="inbox-draft">Message</label>
            <textarea ref={draftInput} id="inbox-draft" rows={1} maxLength={8192} value={draft.text} dir="auto"
              disabled={!details?.account.active} placeholder={details?.account.active ? "Write a message…" : "Messaging unavailable"}
              onChange={(event) => {
                const text = event.target.value;
                if (!text.trim()) draftResources.clear();
                setDraft((current) => ({ text, sourceIds: text.trim() ? current.sourceIds : [] }));
              }}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing
                  && window.matchMedia("(pointer: fine)").matches) {
                  event.preventDefault();
                  event.currentTarget.form?.requestSubmit();
                }
              }}
            />
            <Button type="submit" disabled={!canSend} className="inbox-send" aria-label="Send message">
              <span>Send</span><PaperPlaneTiltIcon size={19} weight="fill" aria-hidden="true" />
            </Button>
          </div>}
        </div>
        {Array.from(draft.text).length > 4096 && <p role="alert">Messages can contain up to 4,096 characters.</p>}
      </form>
      {pickerTab && <Suspense fallback={<span className="ui-visually-hidden" role="status">Chargement du dossier…</span>}>
        <ResourcePicker
          conversationId={id}
          recipient={contact ? contactName(contact) : "this conversation"}
          initialTab={pickerTab} ficheRevision={ficheRevision} onError={onError} actionTarget={actionTarget}
          onSource={(messageId) => { setSourceNotice(""); setSourceId(messageId); }}
          close={() => setPickerTab(undefined)} insertText={insertResourceText}
          send={(items) => {
            if (!sendSelectedResources(items)) return false;
            reportFeedback(activeReview, items.map((item) => item.resource_id));
            return true;
          }}
          sendBlocked={!messagingAvailable || sendBlocked || Boolean(batch)}
          sendNotice={batch?.running ? "An attachment batch is sending in this conversation."
            : batch ? "Resume or discard the paused batch in the conversation before starting another."
              : unconfirmed ? "Check the unconfirmed send in the conversation before starting another." : undefined}
        />
      </Suspense>}
    </section>
  );
}
