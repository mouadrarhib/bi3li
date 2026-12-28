import { useLayoutEffect, useRef } from "react";
import { CaretDownIcon, ChatsCircleIcon, MagnifyingGlassIcon } from "@phosphor-icons/react";
import { Link } from "react-router";
import { Button } from "../../components/ui/Button";
import { Input } from "../../components/ui/Input";
import { Spinner } from "../../components/ui/Spinner";
import type { Account, Conversation, Filters } from "./api";
import { accountName, activityLabel, contactName, errorText } from "./presentation";
import { ContactAvatar } from "./ContactAvatar";
import { useScrollSentinel } from "./useScrollSentinel";

type ListProps = {
  filters: Filters; accounts: Account[]; conversations: Conversation[] | undefined;
  connected: boolean;
  accountsError: boolean; retryAccounts: () => void;
  search: string; activeId?: string; error: unknown; hasMore: boolean; loadingMore: boolean;
  onSearch: (search: string) => void; onFilters: (patch: Partial<Filters>) => void;
  loadMore: () => void; retry: () => void;
};

const unreadOptions: { label: string; value: Filters["unread"] }[] = [
  { label: "All", value: "" }, { label: "Unread", value: "true" }, { label: "Read", value: "false" },
];

export function ConversationList(props: ListProps) {
  const {
    conversations, search, filters, accounts, connected, activeId, error, hasMore, loadingMore,
    onSearch, onFilters, loadMore, retry, accountsError, retryAccounts,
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
  const filtered = Boolean(filters.search || filters.unread || filters.account);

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
          <label className="inbox-account">
            <span className="ui-visually-hidden">WhatsApp account</span>
            <select value={filters.account} onChange={(event) => onFilters({ account: event.target.value })}>
              <option value="">All accounts</option>
              {accounts.map((account) => <option key={account.id} value={account.id}>{accountName(account)}</option>)}
            </select>
            <CaretDownIcon className="inbox-account-caret" size={14} aria-hidden="true" />
          </label>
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
              <Link className="inbox-thread" to={`/conversations/${item.id}`} data-unread={item.unread > 0}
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
