from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.models import AIAccountPolicy, AIAttempt, AIPolicy
from app.ai_admin.queries import current_price, database_time, period_spend, policy
from app.auth.models import User

AI_UNAVAILABLE = "L’assistance IA est temporairement indisponible."
MAX_JOB_AGE = timedelta(minutes=5)
RESERVATION_AGE = timedelta(minutes=15)
BATCH_APPROVAL_AGE = timedelta(hours=1)
BATCH_REQUEST_BYTES = 524_288


class AIBlocked(RuntimeError):
    """The caller must not contact the provider."""


@dataclass(frozen=True)
class Scope:
    owner: UUID
    feature: str
    caller: str
    queued_at: datetime | None = None


_queued_at: ContextVar[datetime | None] = ContextVar("ai_queued_at", default=None)
_scope: ContextVar[Scope | None] = ContextVar("ai_scope", default=None)
_batch: ContextVar[tuple[datetime, int, Callable[[Session], None]] | None] = ContextVar("ai_batch", default=None)


@contextmanager
def approved_batch_ai(
    approved_at: datetime, price_id: int, check_admission: Callable[[Session], None],
) -> Iterator[None]:
    token = _batch.set((approved_at, price_id, check_admission))
    try:
        yield
    finally:
        _batch.reset(token)


@contextmanager
def background_ai(queued_at: datetime) -> Iterator[None]:
    token = _queued_at.set(queued_at)
    try:
        yield
    finally:
        _queued_at.reset(token)


@contextmanager
def ai_scope(owner: UUID, feature: str) -> Iterator[None]:
    queued = _queued_at.get()
    token = _scope.set(Scope(owner, feature, "background" if queued else "manual", queued))
    try:
        yield
    finally:
        _scope.reset(token)


def periods(now: datetime) -> tuple[datetime, datetime]:
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day, day.replace(day=1)


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None
    reasoning_tokens: int | None = None

    @classmethod
    def parse(cls, body: object) -> "Usage":
        usage = body.get("usage") if isinstance(body, dict) else None
        if not isinstance(usage, dict):
            return cls()
        details = usage.get("completion_tokens_details")
        counts = (
            usage.get("prompt_tokens"), usage.get("completion_tokens"),
            usage.get("prompt_cache_hit_tokens"), usage.get("prompt_cache_miss_tokens"),
            details.get("reasoning_tokens") if isinstance(details, dict) else None,
        )
        return cls(*(n if type(n) is int and 0 <= n <= 100_000_000 else None for n in counts))


@dataclass(frozen=True)
class Rates:
    cached_input: int
    uncached_input: int
    output: int

    def ceiling(self, request_bytes: int, max_output: int) -> int:
        return (request_bytes + 2048) * self.uncached_input + max_output * self.output

    def estimate(self, usage: Usage) -> int | None:
        prompt, output = usage.prompt_tokens, usage.completion_tokens
        if prompt is None or output is None:
            return None
        hit, miss = usage.cache_hit_tokens, usage.cache_miss_tokens
        if hit is None:
            hit = prompt - miss if miss is not None else 0
        if not 0 <= hit <= prompt or (miss is not None and hit + miss != prompt):
            return None
        return hit * self.cached_input + (prompt - hit) * self.uncached_input + output * self.output


@dataclass(frozen=True)
class Reservation:
    id: UUID
    rates: Rates


def _denial(
    db: Session, scope: Scope | None, current: AIPolicy, account: AIAccountPolicy | None,
    now: datetime, amount: int,
) -> str | None:
    if scope is None:
        return "missing_owner"
    if not current.enabled or (account is not None and account.paused):
        return "paused"
    if current.daily_limit is None or current.monthly_limit is None:
        return "missing_budget"
    day, month = periods(now)
    if scope.queued_at is not None and not _fresh(scope.queued_at, now, day, current, account):
        return "stale_background"
    for owner, limits in ((None, current), (scope.owner, account)):
        if limits is not None:
            daily, monthly = period_spend(db, day, month, owner=owner)
            if ((limits.daily_limit is not None and daily + amount > limits.daily_limit)
                    or (limits.monthly_limit is not None and monthly + amount > limits.monthly_limit)):
                return "budget_blocked"
    return None


def _fresh(
    queued_at: datetime, now: datetime, day: datetime, current: AIPolicy, account: AIAccountPolicy | None,
) -> bool:
    return queued_at >= max(day, now - MAX_JOB_AGE, current.changed_at) and (
        account is None or queued_at >= account.changed_at
    )


def allow_automatic_dispatch(db: Session, owner_id: UUID, queued_at: datetime) -> bool:
    gate = policy(db)
    account = db.get(AIAccountPolicy, owner_id)
    now = database_time(db)
    day, _ = periods(now)
    return (gate.enabled and (account is None or not account.paused)
            and _fresh(queued_at, now, day, gate, account))


def batch_policy_current(db: Session, owner_id: UUID, approved_at: datetime, *, lock: bool = False) -> bool:
    gate = policy(db, lock=lock)
    account = db.get(AIAccountPolicy, owner_id)
    return _batch_is_current(approved_at, database_time(db), gate, account)


def _batch_is_current(
    approved_at: datetime, now: datetime, gate: AIPolicy, account: AIAccountPolicy | None
) -> bool:
    day, _ = periods(now)
    return (gate.enabled and gate.daily_limit is not None and gate.monthly_limit is not None
            and max(day, now - BATCH_APPROVAL_AGE, gate.changed_at) <= approved_at
            and (account is None or (not account.paused and account.changed_at <= approved_at)))


class Accounting:
    def __init__(self, sessions: sessionmaker[Session], *, evaluation_owner: UUID | None = None):
        self.sessions = sessions
        self.evaluation_owner = evaluation_owner

    def reserve(self, model: str, request_bytes: int, max_output: int) -> Reservation:
        scope = _scope.get()
        if self.evaluation_owner is not None:
            scope = Scope(self.evaluation_owner, scope.feature if scope else "extraction", "evaluation")
        reservation = None
        try:
            with self.sessions.begin() as db:
                batch = _batch.get()
                # Order batch authorization before the policy lock, as in dispatch.
                # Once booked, the request is in flight and can finish after a stop.
                if batch is not None:
                    batch[2](db)
                gate = policy(db, lock=True)
                now = database_time(db)
                owner = db.get(User, scope.owner) if scope else None
                if (scope is None or owner is None or not owner.is_active
                        or (scope.caller == "evaluation" and not owner.is_admin)):
                    scope = None
                account = db.get(AIAccountPolicy, scope.owner) if scope else None
                price = current_price(db, model)
                rates = Rates(price.cached_input, price.uncached_input, price.output) if price else None
                cost = rates.ceiling(request_bytes, max_output) if rates else 0
                denial = _denial(db, scope, gate, account, now, cost)
                if not denial and batch is not None:
                    approved_at, price_id, _ = batch
                    if not _batch_is_current(approved_at, now, gate, account):
                        denial = "stale_background"
                    elif price is None or price.id != price_id or request_bytes > BATCH_REQUEST_BYTES:
                        denial = "batch_quote_changed"
                if not denial and rates is None:
                    denial = "missing_price"
                attempt = AIAttempt(
                    owner_id=scope.owner if scope else None, feature=scope.feature if scope else "unknown",
                    caller=scope.caller if scope else "unknown", model=model, started_at=now,
                    price_id=price.id if price else None, outcome=denial or "reserved",
                    reserved=0 if denial else cost, booked=0 if denial else cost,
                )
                db.add(attempt)
                if not denial and rates is not None:
                    db.flush()
                    reservation = Reservation(attempt.id, rates)
        except SQLAlchemyError:
            raise AIBlocked from None
        if reservation is None:
            raise AIBlocked
        return reservation

    def settle(
        self, reservation: Reservation, *, usage: Usage, outcome: str, status: int | None, elapsed_ms: int,
    ) -> None:
        try:
            with self.sessions.begin() as db:
                gate = policy(db, lock=True)
                attempt = db.get(AIAttempt, reservation.id)
                if attempt is None or attempt.outcome != "reserved":
                    raise AIBlocked
                attempt.http_status = status
                attempt.latency_ms = elapsed_ms
                attempt.outcome = outcome
                attempt.prompt_tokens = usage.prompt_tokens
                attempt.completion_tokens = usage.completion_tokens
                attempt.cache_hit_tokens = usage.cache_hit_tokens
                attempt.cache_miss_tokens = usage.cache_miss_tokens
                attempt.reasoning_tokens = usage.reasoning_tokens
                estimate = reservation.rates.estimate(usage)
                attempt.estimated_cost = estimate
                exceeded = estimate is not None and estimate > attempt.reserved
                if estimate is not None:
                    attempt.booked = estimate
                    if exceeded:
                        attempt.outcome = "reservation_exceeded"
                        gate.enabled = False
                        gate.changed_at = database_time(db)
        except SQLAlchemyError:
            # The committed reservation remains charged if reconciliation fails.
            raise AIBlocked from None
        if exceeded:
            raise AIBlocked
