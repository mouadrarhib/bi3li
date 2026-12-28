import {
  ArrowDownIcon, ArrowLeftIcon, CheckIcon, ChecksIcon, ClockIcon, PaperPlaneTiltIcon,
  WarningCircleIcon, WhatsappLogoIcon,
} from "@phosphor-icons/react";
import {
  memo, useCallback, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState,
  type FormEvent,
} from "react";
import { Link } from "react-router";
import { Button } from "../../components/ui/Button";
import { Spinner } from "../../components/ui/Spinner";
import { ApiError } from "../../lib/api";
import { getConversation, listMessages, markRead, type Conversation, type DeliveryUpdate, type Message } from "./api";
import {
  accountName, contactName, errorText, formatDay, formatTime, fullTime, mergedMessages, messageKey,
  sameMessage,
} from "./presentation";
import { useCursorPages } from "./useCursorPages";
import { useScrollSentinel } from "./useScrollSentinel";
import { ContactAvatar } from "./ContactAvatar";
import { AttachmentView } from "./media/AttachmentView";
import { MediaComposer } from "./media/MediaComposer";
import type { MediaDraft } from "./media/formats";
import type { MediaSendResult } from "./useOutbox";
import "./media/media.css";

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

function Delivery({ status }: { status: string }) {
  const statuses = {
    pending: { icon: ClockIcon, label: "Pending" }, sent: { icon: CheckIcon, label: "Sent" },
    delivered: { icon: ChecksIcon, label: "Delivered" }, read: { icon: ChecksIcon, label: "Read" },
    failed: { icon: WarningCircleIcon, label: "Failed" },
  };
  const state = Object.entries(statuses).find(([key]) => key === status)?.[1];
  if (!state) return <span>{status}</span>;
  return (
    <span className="inbox-delivery" data-status={status} title={state.label}>
      <state.icon size={16} aria-hidden="true" /> {state.label}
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

type Props = {
  id: string; revision: number; preview?: Conversation; confirmed?: Message[];
  deliveryUpdates: DeliveryUpdate[];
  reconcile: (id: string, messages: Message[]) => void;
  sending?: boolean; unconfirmed?: boolean; sendError?: string;
  uploadProgress?: number;
  onError: (error: unknown) => void; onRead: () => void;
  send: (id: string, text: string, rejected: (text: string) => void) => boolean;
  sendAttachment: (id: string, media: MediaDraft, caption: string) => Promise<MediaSendResult>;
  checkSend: (id: string, rejected: (text: string) => void) => void;
};

export function ChatPanel(props: Props) {
  const { id, preview, revision, confirmed = emptyMessages, deliveryUpdates, reconcile, sending, unconfirmed, sendError,
    onError, onRead, send, sendAttachment, checkSend, uploadProgress } = props;
  const load = useCallback(async (cursor: string | null, signal: AbortSignal) => {
    // The read version is captured before fetching the messages it describes.
    const context = cursor ? undefined : await getConversation(id, signal);
    return { ...await listMessages(id, cursor, signal), context };
  }, [id]);
  const reconcileHistory = useCallback((items: Message[]) => reconcile(id, items), [id, reconcile]);
  const history = useCursorPages<Message, Conversation>(id, load, onError, reconcileHistory);
  const { refresh } = history;
  const lastRevision = useRef(revision);
  useEffect(() => {
    if (lastRevision.current === revision) return;
    lastRevision.current = revision;
    refresh();
  }, [revision, refresh]);

  const details = history.snapshot?.context;
  const contact = details ?? preview;
  const messages = useMemo(
    () => mergedMessages(history.snapshot?.items ?? emptyMessages, confirmed, deliveryUpdates),
    [confirmed, history.snapshot?.items, deliveryUpdates],
  );
  const scroll = useRef<HTMLDivElement>(null);
  const [atBottom, setAtBottom] = useState(true);
  const stick = useRef(true);
  const anchor = useRef<{ id: string; top: number } | null>(null);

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

  useLayoutEffect(() => {
    const element = scroll.current;
    if (!element) return;
    if (stick.current) {
      element.scrollTop = element.scrollHeight;
    } else if (anchor.current) {
      const row = element.querySelector(`[data-message="${CSS.escape(anchor.current.id)}"]`);
      if (row) {
        element.scrollTop += row.getBoundingClientRect().top - element.getBoundingClientRect().top - anchor.current.top;
      }
    }
    remember();
  }, [messages, history.loadingMore, history.snapshot?.next, history.error, remember]);

  function updateScroll() {
    if (!scroll.current) return;
    stick.current = nearBottom(scroll.current);
    setAtBottom(stick.current);
    remember();
  }

  function jumpToLatest() {
    if (!scroll.current) return;
    scroll.current.scrollTop = scroll.current.scrollHeight;
    updateScroll();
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

  const [draft, setDraft] = useState("");
  const [recording, setRecording] = useState(false);
  const restore = (text: string) => setDraft((value) => value || text);
  const canSend = Boolean(details && details.account.active && draft.trim() && !sending && !unconfirmed && !recording
    && Array.from(draft).length <= 4096 && !draft.includes("\0"));
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!canSend || !send(id, draft, restore)) return;
    setDraft("");
    jumpToLatest();
  }

  function sendMedia(media: MediaDraft, caption: string) {
    jumpToLatest();
    return sendAttachment(id, media, caption);
  }

  return (
    <section className="inbox-chat" aria-label="Conversation">
      <header className="inbox-chat-head">
        <Link className="ui-icon-button inbox-back" to="/conversations" replace aria-label="Back to conversations">
          <ArrowLeftIcon size={23} />
        </Link>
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
      </header>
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
          <div className="inbox-timeline-items">
            {messages.map((message, index) => {
              const previous = messages[index - 1];
              const day = formatDay(message.timestamp);
              const sameDay = previous && formatDay(previous.timestamp) === day;
              const continued = Boolean(sameDay && previous.direction === message.direction
                && Date.parse(message.timestamp) - Date.parse(previous.timestamp) < 300_000);
              return (
                <div key={messageKey(message)}>
                  {!sameDay && <div className="inbox-date"><span>{day}</span></div>}
                  <Bubble message={message} continued={continued} />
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
        {readError && <p role="alert">{readError}</p>}
        {sendError && <p role="alert">{sendError}</p>}
        {sending && <p role="status">{uploadProgress !== undefined && uploadProgress < 1
          ? `Uploading attachment · ${Math.floor(uploadProgress * 100)}%` : "Sending message…"}</p>}
        {unconfirmed && <Button variant="secondary" onClick={() => checkSend(id, restore)}>Check send</Button>}
        <div className="inbox-compose-row" data-recording={recording}>
          <MediaComposer
            disabled={!details?.account.active || Boolean(sending || unconfirmed)}
            progress={uploadProgress} sending={sending} sendError={sendError}
            send={sendMedia} onRecording={setRecording}
          />
          {!recording && <div className="inbox-compose-box">
            <label className="ui-visually-hidden" htmlFor="inbox-draft">Message</label>
            <textarea id="inbox-draft" rows={1} maxLength={8192} value={draft} dir="auto"
              disabled={!details?.account.active} placeholder={details?.account.active ? "Write a message…" : "Messaging unavailable"}
              onChange={(event) => setDraft(event.target.value)}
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
        {Array.from(draft).length > 4096 && <p role="alert">Messages can contain up to 4,096 characters.</p>}
      </form>
    </section>
  );
}
