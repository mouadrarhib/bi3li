import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { ChatCircleDotsIcon } from "@phosphor-icons/react";
import { Link, useLocation, useParams, useSearchParams } from "react-router";
import { ApiError, isRecord } from "../../lib/api";
import { WorkspaceSidebar } from "../../components/workspace/WorkspaceSidebar";
import { useWorkspaceRealtime } from "../../components/workspace/realtimeContext";
import { useAuth } from "../auth/hooks/authContext";
import { useLibraryQuery } from "../resources/useLibraryQuery";
import { ChatPanel } from "./ChatPanel";
import { ConversationList } from "./ConversationList";
import {
  getConversation, isConversationId, isLabelId, listAccounts, listConversations, listLabels,
  type Account, type DeliveryUpdate, type Filters,
} from "./api";
import { LabelManager } from "./labels/LabelManager";
import { accountName, latestStatus } from "./presentation";
import { useCursorPages } from "./useCursorPages";
import { OutboxContext } from "./useOutbox";
import "./conversations.css";

export function ConversationsPage() {
  const { state, expireSession } = useAuth();
  return state.status === "authenticated"
    ? <Inbox key={state.user.id} name={state.user.full_name} onExpired={expireSession} />
    : null;
}

function Inbox({ name, onExpired }: { name: string; onExpired: () => void }) {
  const { conversationId } = useParams();
  const activeId = conversationId && isConversationId(conversationId) ? conversationId : undefined;
  const [searchParams, setSearchParams] = useSearchParams();
  const { state: navigationState, key: navigationKey } = useLocation();
  const fromNotification = isRecord(navigationState) && typeof navigationState.notification === "string";
  const action = searchParams.get("action");
  const record = searchParams.get("record");
  const labelParam = searchParams.get("label_id")?.toLowerCase();
  const label = labelParam && isLabelId(labelParam) ? labelParam : undefined;
  const [inboxFilters, setFilters] = useState<Filters>({ search: "", account: "", unread: "" });
  const filters = useMemo(() => ({ ...inboxFilters, label }), [inboxFilters, label]);
  const [search, setSearch] = useState("");
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [accountsError, setAccountsError] = useState(false);
  const [accountRevision, setAccountRevision] = useState(0);
  const [deliveryUpdates, setDeliveryUpdates] = useState<DeliveryUpdate[]>([]);
  const [revision, setRevision] = useState(0);
  const [inboundRevision, setInboundRevision] = useState(0);
  const [preparationRevision, setPreparationRevision] = useState(0);
  const [ficheRevision, setFicheRevision] = useState(0);
  const [summaryId, setSummaryId] = useState<string>();
  const [managingLabels, setManagingLabels] = useState(false);
  const workspace = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const value = search.trim();
      setFilters((current) => current.search === value ? current : { ...current, search: value });
    }, 240);
    return () => window.clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    const viewport = window.visualViewport;
    const element = workspace.current;
    if (!viewport || !element) return;
    const resize = () => {
      if (viewport.scale === 1) {
        element.style.setProperty("--inbox-viewport", `${viewport.height}px`);
      }
    };
    resize();
    viewport.addEventListener("resize", resize);
    return () => viewport.removeEventListener("resize", resize);
  }, []);

  const onError = useCallback((error: unknown) => {
    if (error instanceof ApiError && error.status === 401) onExpired();
  }, [onExpired]);
  const retryAccounts = () => setAccountRevision((current) => current + 1);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void listAccounts(signal).then((items) => {
      if (signal.aborted) return;
      setAccounts(items.sort((a, b) => accountName(a).localeCompare(accountName(b))));
      setAccountsError(false);
    }).catch((error: unknown) => {
      if (signal.aborted) return;
      onError(error);
      setAccountsError(true);
    });
    return () => controller.abort();
  }, [accountRevision, onError]);
  const load = useCallback(
    (cursor: string | null, signal: AbortSignal) => listConversations(filters, cursor, signal),
    [filters],
  );
  const list = useCursorPages(JSON.stringify(filters), load, onError);
  const loadLabels = useCallback((signal: AbortSignal) => listLabels(filters.account, signal), [filters.account]);
  const catalog = useLibraryQuery(loadLabels, onExpired);
  function selectLabel(id: string) {
    const next = new URLSearchParams(searchParams);
    if (id) next.set("label_id", id);
    else next.delete("label_id");
    setSearchParams(next, { replace: true, state: navigationState });
  }
  useEffect(() => {
    if (!label || !catalog.data || catalog.loading || catalog.data.some((entry) => entry.id === label)) return;
    const next = new URLSearchParams(searchParams);
    next.delete("label_id");
    setSearchParams(next, { replace: true, state: navigationState });
  }, [label, catalog.data, catalog.loading, navigationState, searchParams, setSearchParams]);

  const selected = list.snapshot?.items.find((item) => item.id === activeId);
  const loadSummary = useCallback((signal: AbortSignal) => getConversation(activeId ?? "", signal), [activeId]);
  // Label and assistance changes use a separate summary read, including when a filter removes this thread.
  const refreshOpenSummary = Boolean(activeId && summaryId === activeId);
  const openSummary = useLibraryQuery(loadSummary, onExpired, refreshOpenSummary);
  function refreshSummary() {
    if (!activeId) return;
    setSummaryId(activeId);
    openSummary.reload();
  }
  function labelsChanged() {
    catalog.reload();
    list.refresh();
    refreshSummary();
  }
  const outbox = useContext(OutboxContext);
  if (!outbox) throw new Error("SessionOutbox is required.");
  const { sendRevisions } = outbox;
  const previousSends = useRef(sendRevisions);
  const refreshList = list.refresh;
  useEffect(() => {
    if (previousSends.current !== sendRevisions) refreshList();
    previousSends.current = sendRevisions;
  }, [sendRevisions, refreshList]);
  const connected = useWorkspaceRealtime((changed) => {
    if (!changed) {
      retryAccounts();
      setInboundRevision((current) => current + 1);
      setSummaryId(undefined);
    }
    if (!changed || changed.labelCatalog) catalog.reload();
    if (!changed || changed.labelSummaries || changed.assistance.size > 0 || changed.conversations.size > 0) {
      list.refresh();
    }
    if (activeId && changed && (changed.labelSummaries || changed.assistance.has(activeId))) refreshSummary();
    if (activeId && (!changed || changed.conversations.has(activeId) || changed.transcriptions.has(activeId))) {
      setRevision((current) => current + 1);
    }
    if (activeId && (!changed || changed.preparations.has(activeId))) {
      setPreparationRevision((current) => current + 1);
    }
    if (activeId && (!changed || changed.fiches.has(activeId))) {
      setFicheRevision((current) => current + 1);
    }
  }, (update) => {
    setDeliveryUpdates((current) => {
      const previous = current.find((item) => item.messageId === update.messageId);
      if (previous && latestStatus(previous.status, update.status) === previous.status) return current;
      return [...current.filter((item) => item.messageId !== update.messageId).slice(-255), update];
    });
  }, (id) => {
    if (id === activeId) setInboundRevision((current) => current + 1);
  });
  const outgoing = activeId ? outbox.entries[activeId] : undefined;
  const activeDeliveryUpdates = useMemo(
    () => deliveryUpdates.filter((item) => item.conversationId === activeId),
    [activeId, deliveryUpdates],
  );

  return (
    <div className="inbox workspace-shell" ref={workspace} data-chat={Boolean(activeId || conversationId)}>
      <WorkspaceSidebar name={name} active="inbox" />
      <ConversationList
        activeId={activeId} accounts={accounts} filters={filters} search={search} connected={connected}
        accountsError={accountsError} retryAccounts={retryAccounts}
        conversations={list.snapshot?.items} error={list.error} hasMore={Boolean(list.snapshot?.next)}
        loadingMore={Boolean(list.loadingMore)} onSearch={setSearch}
        onFilters={(patch) => setFilters((current) => ({ ...current, ...patch }))}
        loadMore={list.more} retry={list.refresh}
        catalog={catalog} onLabelFilter={selectLabel} onManageLabels={() => setManagingLabels(true)}
      />
      {managingLabels && <LabelManager catalog={catalog} close={() => setManagingLabels(false)}
        changed={labelsChanged} onError={onError} />}
      <main className="inbox-main">
        {activeId ? (
          <ChatPanel
            key={action && record
              ? `${activeId}:${action}:${record}:${fromNotification ? navigationKey : ""}` : activeId}
            id={activeId} preview={selected} metadata={refreshOpenSummary ? openSummary.data : undefined}
            catalog={catalog} onLabelsChanged={labelsChanged}
            revision={revision + (sendRevisions[activeId] ?? 0)}
            inboundRevision={inboundRevision} preparationRevision={preparationRevision}
            ficheRevision={ficheRevision}
            confirmed={outgoing?.messages} sending={outgoing?.sending}
            uploadProgress={outgoing?.uploadProgress} sendAttachment={outbox.sendAttachment}
            sendResources={outbox.sendResources} sendReply={outbox.sendReply}
            batch={outgoing?.batch} resumeResources={outbox.resumeResources} discardResources={outbox.discardResources}
            deliveryUpdates={activeDeliveryUpdates}
            reconcile={outbox.reconcile}
            unconfirmed={Boolean(outgoing?.unconfirmed)} sendError={outgoing?.error}
            onError={onError} onRead={list.refresh} send={outbox.send} checkSend={outbox.checkSend}
          />
        ) : (
          <div className="inbox-empty inbox-empty--chat">
            <span className="inbox-empty-mark">
              <ChatCircleDotsIcon size={38} weight="duotone" aria-hidden="true" />
            </span>
            <h2>{conversationId ? "Conversation not found" : "Open a conversation"}</h2>
            {conversationId
              ? <Link to="/conversations">Back to conversations</Link>
              : <p>Choose a conversation to read messages and reply.</p>}
          </div>
        )}
      </main>
    </div>
  );
}
