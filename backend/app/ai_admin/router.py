from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.ai_admin.models import AIAccountPolicy, AIPrice
from app.ai_admin.queries import current_price, database_time, period_spend, policy
from app.ai_admin.report import snapshot
from app.ai_admin.schemas import AccountSettings, AdminSnapshot, GlobalSettings, Price, PriceInput
from app.ai_admin.service import periods
from app.auth.dependencies import (
    SESSION_COOKIE,
    get_auth_settings,
    get_current_user,
    require_csrf_origin,
    require_platform_admin,
)
from app.auth.models import User
from app.auth.schemas import UserProfile
from app.core.config import AuthSettings, DeepSeekSettings
from app.db.session import get_db

NO_STORE = {"Cache-Control": "no-store"}
Database = Annotated[Session, Depends(get_db)]
Auth = Annotated[AuthSettings, Depends(get_auth_settings)]
Token = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]
router = APIRouter(
    prefix="/api/v1/administration/ai", tags=["platform administration"],
    dependencies=[Depends(require_csrf_origin)],
)
availability_router = APIRouter(prefix="/api/v1/ai", tags=["AI availability"])


def provider_settings() -> DeepSeekSettings | None:
    try:
        return DeepSeekSettings()
    except ValidationError:
        return None


@router.get("")
def administration(response: Response, db: Database, auth: Auth, token: Token = None) -> AdminSnapshot:
    response.headers.update(NO_STORE)
    with db.begin():
        require_platform_admin(db, auth, token, recent=False)
        return snapshot(db, provider_settings())


@router.put("/policy", status_code=204)
def update_policy(payload: GlobalSettings, db: Database, auth: Auth, token: Token = None) -> Response:
    with db.begin():
        require_platform_admin(db, auth, token, recent=True)
        gate = policy(db, lock=True)
        if payload.enabled:
            settings = provider_settings()
            if settings is None or current_price(db, settings.model) is None:
                raise HTTPException(409, "Configure the provider and its pricing first", headers=NO_STORE)
        if gate.enabled != payload.enabled:
            gate.changed_at = database_time(db)
        gate.enabled, gate.daily_limit, gate.monthly_limit = payload.enabled, payload.daily_limit, payload.monthly_limit
    return Response(status_code=204, headers=NO_STORE)


@router.put("/accounts/{owner_id}", status_code=204)
def update_account(
    owner_id: UUID, payload: AccountSettings, db: Database, auth: Auth, token: Token = None,
) -> Response:
    with db.begin():
        require_platform_admin(db, auth, token, recent=True)
        policy(db, lock=True)
        if db.get(User, owner_id) is None:
            raise HTTPException(404, "Account not found", headers=NO_STORE)
        account = db.get(AIAccountPolicy, owner_id)
        if account is None:
            account = AIAccountPolicy(owner_id=owner_id)
            db.add(account)
        if account.paused != payload.paused:
            account.changed_at = database_time(db)
        account.paused, account.daily_limit, account.monthly_limit = (
            payload.paused, payload.daily_limit, payload.monthly_limit,
        )
    return Response(status_code=204, headers=NO_STORE)


@router.post("/prices", status_code=201)
def publish_price(payload: PriceInput, response: Response, db: Database, auth: Auth, token: Token = None) -> Price:
    response.headers.update(NO_STORE)
    with db.begin():
        require_platform_admin(db, auth, token, recent=True)
        policy(db, lock=True)
        price = AIPrice(**payload.model_dump())
        db.add(price)
        db.flush()
        return Price.model_validate(price)


@availability_router.get("/availability")
def availability(
    response: Response, db: Database, user: Annotated[UserProfile, Depends(get_current_user)],
) -> dict[str, bool]:
    response.headers.update(NO_STORE)
    settings = provider_settings()
    if not settings or not settings.enabled:
        return {"available": False}
    try:
        with db.begin():
            gate = policy(db)
            price = current_price(db, settings.model)
            if not gate.enabled or gate.daily_limit is None or gate.monthly_limit is None or price is None:
                return {"available": False}
            account = db.get(AIAccountPolicy, user.id)
            if account is not None and account.paused:
                return {"available": False}
            day, month = periods(database_time(db))
            for owner, limits in ((None, gate), (user.id, account)):
                if limits is not None:
                    daily, monthly = period_spend(db, day, month, owner=owner)
                    if ((limits.daily_limit is not None and daily >= limits.daily_limit)
                            or (limits.monthly_limit is not None and monthly >= limits.monthly_limit)):
                        return {"available": False}
            return {"available": True}
    except SQLAlchemyError:
        return {"available": False}
