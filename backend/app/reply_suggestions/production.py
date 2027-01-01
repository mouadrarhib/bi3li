from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.ai_admin.models import AIAccountPolicy
from app.ai_admin.queries import current_price, database_time, period_spend, policy
from app.ai_admin.service import periods
from app.core.config import DeepSeekSettings


def production_ai_blocker(
    db: Session, owner: UUID, settings: DeepSeekSettings | None, *, check_remaining: bool = False,
) -> str | None:
    if settings is None or not settings.enabled or settings.model != "deepseek-flash":
        return "Configure and enable deepseek-flash on the server."
    gate = policy(db)
    account = db.get(AIAccountPolicy, owner)
    if not gate.enabled or (account is not None and account.paused):
        return "AI processing is paused by the platform or owner policy."
    if not gate.daily_limit or not gate.monthly_limit:
        return "Set positive platform AI daily and monthly budgets."
    if account is None or not account.daily_limit or not account.monthly_limit:
        return "Set positive owner AI daily and monthly budgets."
    if current_price(db, settings.model) is None:
        return "Publish current deepseek-flash pricing."
    if check_remaining:
        day, month = periods(database_time(db))
        for scope, limits in ((None, gate), (owner, account)):
            daily, monthly = period_spend(db, day, month, owner=scope)
            if daily >= limits.daily_limit or monthly >= limits.monthly_limit:
                return "The platform or owner AI budget is exhausted."
    return None


def production_ai_ready(db: Session, owner: UUID) -> bool:
    try:
        settings = DeepSeekSettings()
    except ValidationError:
        return False
    return production_ai_blocker(db, owner, settings) is None
