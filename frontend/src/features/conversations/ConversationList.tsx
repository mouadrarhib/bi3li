import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { CaretDownIcon, ChatsCircleIcon, CheckIcon, MagnifyingGlassIcon, TagIcon } from "@phosphor-icons/react";
import { Link } from "react-router";
import { Button } from "../../components/ui/Button";
import { Input } from "../../components/ui/Input";
import { Spinner } from "../../components/ui/Spinner";
import { whatsappProviderName } from "../../lib/whatsappAccount";
import { assistanceLabelId, type Account, type Conversation, type Filters } from "./api";
import { accountName, activityLabel, contactName, errorText } from "./presentation";
import { ContactAvatar } from "./ContactAvatar";
import { CustomChips, LabelChip, type CatalogView } from "./labels/LabelUI";
import { useScrollSentinel } from "./useScrollSentinel";

type ListProps = {
  filters: Filters; accounts: Account[]; conversations: Conversation[] | undefined;
  connected: boolean;
  accountsError: boolean; retryAccounts: () => void;
  search: string; activeId?: string; error: unknown; hasMore: boolean; loadingMore: boolean;
  onSearch: (search: string) => void; onFilters: (patch: Partial<Filters>) => void;
  loadMore: () => void; retry: () => void;
  catalog: CatalogView; onLabelFilter: (id: string) => void; onManageLabels: () => void;
};

const unreadOptions: { label: string; value: Filters["unread"] }[] = [
  { label: "All", value: "" }, { label: "Unread", value: "true" }, { label: "Read", value: "false" },
];

function AccountFilter({ accounts, value, onChange }: {
  accounts: Account[]; value: string; onChange: (value: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const picker = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const optionsId = useId();
  const options = [{ id: "", label: "All accounts", provider: undefined },
    ...accounts.map((account) => ({
      id: account.id, label: accountName(account), provider: whatsappProviderName(account.provider),
    }))];
  const selected = options.find((option) => option.id === value);
  const current = selected?.label ?? "WhatsApp account";

  useEffect(() => {
    if (!open) return;
    function dismissOutside(event: PointerEvent) {
      if (event.target instanceof Node && !picker.current?.contains(event.target)) setOpen(false);
    }
    document.addEventListener("pointerdown", dismissOutside);
    return () => document.removeEventListener("pointerdown", dismissOutside);
  }, [open]);

  function close() {
    trigger.current?.focus();
    setOpen(false);
  }

  return <div className="inbox-account" ref={picker}
    onBlur={(event) => {
      if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
    }}
    onKeyDown={(event) => {
      if (open && event.key === "Escape") {
        event.preventDefault();
        close();
      }
    }}>
    <button type="button" ref={trigger} className="inbox-account-trigger"
      aria-label={`WhatsApp account: ${current}`} aria-expanded={open} aria-controls={optionsId}
      title={selected?.provider}
      onClick={() => setOpen((value) => !value)}>
      <span dir="auto">{current}</span>
      <CaretDownIcon size={14} aria-hidden="true" />
    </button>
    <div className="inbox-account-options" id={optionsId} hidden={!open} role="group" aria-label="Filter by WhatsApp account">
      {options.map(({ id, label, provider }) => <button type="button" key={id} aria-pressed={value === id}
        title={provider} aria-description={provider}
        onClick={() => { onChange(id); close(); }}>
        <span><bdi dir="auto">{label}</bdi>{provider && <small aria-hidden="true">{provider}</small>}</span>
        {value === id && <CheckIcon size={16} aria-hidden="true" />}
      </button>)}
    </div>
  </div>;
}

export function ConversationList(props: ListProps) {
  const {
    conversations, search, filters, accounts, connected, activeId, error, hasMore, loadingMore,
    onSearch, onFilters, loadMore, retry, accountsError, retryAccounts,
    catalog, onLabelFilter, onManageLabels,
  } = props;
  const scroll = useRef<HTMLDivElement>(null);
  const position = useRef(0);
  const filterKey = JSON.stringify(filters);
  const previousFilter = useRef(filterKey);
  useLayoutEffect(() => {
    if (previousFilter.current !== filterKey) {
      previousFilter.current = filterKey;
      position.current = 0;
    }
    if (scroll.current?.clientHeight) scroll.current.scrollTop = position.current;
  }, [activeId, filterKey]);
  const sentinel = useScrollSentinel(scroll, hasMore && !loadingMore && !error, loadMore);
  const filtered = Boolean(filters.search || filters.unread || filters.account || filters.label);
  const system = catalog.data?.find(({ id }) => id === assistanceLabelId);

  return (
    <section className="inbox-list" aria-labelledby="inbox-heading">
      <header className="inbox-list-head">
        <div className="inbox-list-context">
          <span className="inbox-section-label">WhatsApp inbox</span>
          <span className="inbox-connection" role="status" data-live={connected}>
            <span aria-hidden="true" /> {connected ? "Live" : "Connecting"}
          </span>
        </div>
        <h1 id="inbox-heading">Conversations</h1>
        <Input
          className="inbox-search" label="Search conversations" type="search"
          autoComplete="off" placeholder="Search name or number" maxLength={100}
          value={search} onChange={(event) => onSearch(event.target.value)}
          leading={<MagnifyingGlassIcon size={19} />}
        />
        <div className="inbox-filters">
          <div className="inbox-segment" role="group" aria-label="Read status">
            {unreadOptions.map(({ value, label }) => (
              <button
                key={value} type="button" aria-pressed={filters.unread === value}
                onClick={() => onFilters({ unread: value })}
              >
                {label}
              </button>
            ))}
          </div>
          <AccountFilter accounts={accounts} value={filters.account} onChange={(account) => onFilters({ account })} />
        </div>
        <div className="inbox-label-filter" lang="fr">
          <label>
            <TagIcon size={17} aria-hidden="true" />
            <span className="ui-visually-hidden">Filtrer par étiquette</span>
            <select value={filters.label ?? ""} onChange={(event) => onLabelFilter(event.target.value)}>
              <option value="">Toutes les étiquettes</option>
              <option value={assistanceLabelId}>
                Assistance humaine{system ? ` (${system.customerCount})` : ""}
              </option>
              {filters.label && filters.label !== assistanceLabelId && !catalog.data?.some(({ id }) => id === filters.label) &&
                <option value={filters.label}>Étiquette sélectionnée</option>}
              {catalog.data?.filter(({ kind }) => kind === "custom").map((label) =>
                <option key={label.id} value={label.id}>{label.name} ({label.customerCount})</option>)}
            </select>
          </label>
          <Button variant="secondary" aria-label="Gérer les étiquettes" aria-haspopup="dialog" onClick={onManageLabels}>Gérer</Button>
        </div>
        {accountsError && (
          <div className="inbox-feedback">
            <p role="alert">Couldn’t load WhatsApp accounts.</p>
            <Button variant="quiet" onClick={retryAccounts}>Retry accounts</Button>
          </div>
        )}
      </header>
      <div className="inbox-list-scroll" ref={scroll} onScroll={(event) => {
        if (event.currentTarget.clientHeight) position.current = event.currentTarget.scrollTop;
      }}>
        {!conversations && !error && <div className="inbox-feedback"><Spinner label="Loading conversations" /> Loading conversations…</div>}
        {error ? (
          <div className="inbox-feedback">
            <p role="alert">{errorText(error, "Couldn’t load conversations.")}</p>
            <Button variant="secondary" onClick={retry}>Retry</Button>
          </div>
        ) : null}
        {conversations?.length === 0 && !error && (
          <div className="inbox-empty inbox-empty--list">
            <span className="inbox-empty-mark"><ChatsCircleIcon size={28} aria-hidden="true" /></span>
            <strong>{filtered ? "No matching conversations" : "No conversations yet"}</strong>
            <p>{filtered ? "Try another search or change your filters." : "Messages to your connected WhatsApp number will appear here."}</p>
          </div>
        )}
        <ul className="inbox-threads">
          {conversations?.map((item) => (
            <li key={item.id}>
              <Link className="inbox-thread" to={{ pathname: `/conversations/${item.id}`,
                search: filters.label ? `?${new URLSearchParams({ label_id: filters.label })}` : "" }}
                data-unread={item.unread > 0}
                aria-current={item.id === activeId ? "page" : undefined}>
                <ContactAvatar name={item.contact.name} />
                <span className="inbox-thread-copy">
                  <b dir="auto">{contactName(item)}</b>
                  <span dir="auto">{item.latest?.direction === "outbound" && "You: "}
                    {item.latest ? item.latest.text || `${item.latest.type[0]?.toUpperCase() ?? ""}${item.latest.type.slice(1)} message` : "No messages"}
                  </span>
                </span>
                <span className="inbox-thread-meta">
                  {item.activity && <time dateTime={item.activity}>{activityLabel(item.activity)}</time>}
                  {item.unread > 0 && <span className="inbox-unread" aria-label={`${item.unread} unread`}>{item.unread > 99 ? "99+" : item.unread}</span>}
                </span>
                {item.labels.length > 0 && <span className="inbox-thread-labels" lang="fr">
                  {item.labels.filter(({ kind }) => kind === "system").map((label) => <LabelChip key={label.id} label={label} />)}
                  <CustomChips labels={item.labels} limit={2} />
                </span>}
              </Link>
            </li>
          ))}
        </ul>
        {hasMore && !error && (
          <div className="inbox-page-more" ref={sentinel}>
            <Button variant="quiet" loading={loadingMore} loadingLabel="Loading conversations" onClick={loadMore}>Load more</Button>
          </div>
        )}
      </div>
    </section>
  );
}
