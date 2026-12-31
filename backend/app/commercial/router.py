from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.commercial.reporting import read_drilldown, read_summary
from app.commercial.reporting_schemas import (
    CommercialSummary,
    DrilldownFilters,
    DrilldownPage,
    Metric,
)
from app.commercial.schemas import ActionFilters, ActionPage, PeriodScope
from app.commercial.service import read_actions
from app.conversations.pagination import InvalidCursor
from app.core.admission import limit_expensive
from app.db.session import get_session_factory

router = APIRouter(
    prefix="/api/v1/commercial", tags=["commercial"], dependencies=[Depends(limit_expensive)]
)
NO_STORE = {"Cache-Control": "no-store"}


@router.get("/actions")
def commercial_actions(
    filters: Annotated[ActionFilters, Query()],
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> ActionPage:
    response.headers.update(NO_STORE)
    try:
        return read_actions(sessions, user_id=user.id, filters=filters)
    except InvalidCursor:
        raise HTTPException(422, "Invalid action cursor", headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Commercial queue unavailable", headers=NO_STORE) from None


@router.get("/summary")
def commercial_summary(
    filters: Annotated[PeriodScope, Query()],
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> CommercialSummary:
    response.headers.update(NO_STORE)
    try:
        return read_summary(sessions, user_id=user.id, filters=filters)
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Commercial summary unavailable", headers=NO_STORE) from None


@router.get("/summary/{metric}")
def commercial_drilldown(
    metric: Metric,
    filters: Annotated[DrilldownFilters, Query()],
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> DrilldownPage:
    response.headers.update(NO_STORE)
    if not filters.accepts_bucket(metric):
        raise HTTPException(422, "Invalid bucket for this metric", headers=NO_STORE)
    try:
        return read_drilldown(sessions, user_id=user.id, filters=filters, metric=metric)
    except InvalidCursor:
        raise HTTPException(422, "Invalid reporting cursor", headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Commercial drilldown unavailable", headers=NO_STORE) from None
