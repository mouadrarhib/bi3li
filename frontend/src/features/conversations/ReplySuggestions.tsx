import { ArrowClockwiseIcon, PaperPlaneTiltIcon, SparkleIcon, UserCircleIcon } from "@phosphor-icons/react";
import { useCallback, useId, useLayoutEffect, useRef, useState } from "react";
import { Button } from "../../components/ui/Button";
import { Spinner } from "../../components/ui/Spinner";
import { useAuth } from "../auth/hooks/authContext";
import { isResourceMedia, kinds, pageSize, type Item, type PickerItem, type ResourceMedia } from "../resources/api";
import { ItemPreview } from "../resources/ItemPreview";
import { LibraryDialog } from "../resources/LibraryDialog";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { loadRecommendationItems, NewCustomerMessage, type RecommendationSource } from "./recommendations";
import { attachmentLimit, canSendReplyText, loadReplySuggestion } from "./replySuggestions";
import type { TextDraft } from "./useOutbox";
import "../resources/resources.css";
import "./reply-suggestions.css";

type Result = Awaited<ReturnType<typeof loadReplySuggestion>>;
type State = { status: "loading" | "error" } | { status: "ready"; result: Result };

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

  return <li className="inbox-reply-group">
    <h4 dir="auto">{resource.title}</h4>
    {offset > 0 && next.loading && <p role="status"><Spinner /> Loading items…</p>}
    {offset > 0 && next.error && <p role="alert">Couldn’t load these items.{" "}
      <Button variant="quiet" onClick={next.reload}>Retry</Button>
    </p>}
    {offset > 0 && !next.loading && !next.error && !rows.length && <p>No more items.</p>}
    <ul>
      {rows.slice(0, pageSize).map(({ item }) => {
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
              disabled={!selected.has(item.id) && selected.size >= attachmentLimit}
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

export default function ReplySuggestions({ conversationId, source, blocked, onError, refresh, send }: {
  conversationId: string; source: RecommendationSource; blocked: boolean;
  onError: (error: unknown) => void; refresh: () => void;
  send: (draft: TextDraft, items: readonly ResourceMedia[]) => boolean;
}) {
  const [state, setState] = useState<State>();
  const [text, setText] = useState("");
  const [selected, setSelected] = useState(new Map<string, ResourceMedia>());
  const [textSources, setTextSources] = useState<Item[]>([]);
  const [reviewed, setReviewed] = useState(false);
  const [preview, setPreview] = useState<Item>();
  const [notice, setNotice] = useState("");
  const [generation, setGeneration] = useState(0);
  const request = useRef<AbortController | null>(null);
  const launch = useRef<HTMLButtonElement>(null);
  const input = useId();
  useLayoutEffect(() => () => request.current?.abort(), []);

  function dismiss() {
    request.current?.abort();
    request.current = null;
    setPreview(undefined);
    setState(undefined);
    setNotice("");
    requestAnimationFrame(() => launch.current?.focus());
  }

  async function generate() {
    if (request.current || blocked) return;
    const controller = new AbortController();
    request.current = controller;
    setState({ status: "loading" });
    setNotice("");
    try {
      const result = await loadReplySuggestion(conversationId, source, controller.signal);
      if (controller.signal.aborted) return;
      setText(result.text ?? "");
      setSelected(new Map());
      setTextSources(result.groups.flat().map(({ item }) => item)
        .filter((item) => item.kind === "text" && Boolean(item.text && result.text?.includes(item.text))));
      setReviewed(false);
      setGeneration((value) => value + 1);
      setState({ status: "ready", result });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof NewCustomerMessage) {
        dismiss();
        setNotice("New customer message. Refreshing the conversation…");
        refresh();
      } else {
        onError(error);
        setState({ status: "error" });
      }
    } finally {
      if (request.current === controller) request.current = null;
    }
  }

  function changeItem(item: Item) {
    setReviewed(false);
    if (isResourceMedia(item)) {
      setSelected((current) => {
        const next = new Map(current);
        if (!next.delete(item.id) && next.size < attachmentLimit) next.set(item.id, item);
        return next;
      });
    } else if (item.text && !text.includes(item.text) && canSendReplyText(`${text}\n\n${item.text}`)) {
      setText(`${text}\n\n${item.text}`);
      setTextSources((current) => current.some(({ id }) => id === item.id) ? current : [...current, item]);
    }
  }

  const result = state?.status === "ready" ? state.result : undefined;
  const editable = result && !result.needsHelp && result.text !== null;
  const canApprove = editable && reviewed && !blocked && canSendReplyText(text);

  function approve() {
    if (!canApprove) return;
    const sourceIds = textSources.filter((item) => item.text && text.includes(item.text))
      .map((item) => item.id).slice(0, 10);
    if (!send({ text, sourceIds }, [...selected.values()])) {
      setNotice("Another send is in progress. Try again when it finishes.");
      return;
    }
    dismiss();
  }

  return <div className="inbox-reply-launch">
    <Button ref={launch} variant="quiet" aria-haspopup="dialog" disabled={blocked}
      onClick={() => void generate()}>
      <SparkleIcon size={17} aria-hidden="true" /> Suggest reply
    </Button>
    {!state && notice && <span role="status">{notice}</span>}
    {state && <LibraryDialog title="Reply suggestion" close={dismiss} className="inbox-reply-dialog">
      <div className="library-dialog-body">
        {state.status === "loading" && <p role="status"><Spinner /> Generating a reply…</p>}
        {state.status === "error" && <p role="alert">Couldn’t generate a reply. Try again or write a message.</p>}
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
              onChange={(event) => { setText(event.target.value); setReviewed(false); }} />
            {!canSendReplyText(text) && <p role="status">Enter a message of up to 4,096 characters.</p>}
          </div>
          {Boolean(result.groups.length) && <section aria-label="Recommended resources">
            <h3>Recommended resources</h3>
            <ul className="inbox-reply-groups" key={generation}>
              {result.groups.map((group) => <ReplyResourceGroup key={group[0].resource.id} initial={group}
                conversationId={conversationId} selected={selected} text={text} changeItem={changeItem} preview={setPreview} />)}
            </ul>
          </section>}
          {result.unavailable && <p role="status">Some recommended resources are no longer available.</p>}
          {selected.size > 0 && <div className="inbox-reply-selected">
            <strong>Selected attachments ({selected.size})</strong>
            <ul>{[...selected.values()].map((item) => <li key={item.id} dir="auto">
              {item.title || item.filename}{" "}
              <Button variant="quiet" onClick={() => changeItem(item)}>Remove</Button>
            </li>)}</ul>
          </div>}
          <label className="inbox-reply-check inbox-reply-review">
            <input type="checkbox" checked={reviewed} onChange={(event) => setReviewed(event.target.checked)} />
            {selected.size
              ? "I checked that the reply matches the selected attachments."
              : "I checked that the reply can be sent without attachments."}
          </label>
          {selected.size > 0 && <p>Attachments are sent first. If one can’t be confirmed, the reply stops.</p>}
        </>}
        {notice && <p role="status">{notice}</p>}
      </div>
      <footer className="library-dialog-actions">
        <Button variant="quiet" onClick={dismiss}>Dismiss</Button>
        {state.status !== "loading" && <Button variant="secondary" disabled={blocked} onClick={() => void generate()}>
          <ArrowClockwiseIcon size={17} aria-hidden="true" /> {state.status === "error" ? "Try again" : "Regenerate"}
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
