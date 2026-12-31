from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import (
    SESSION_COOKIE,
    get_auth_settings,
    require_csrf_origin,
    require_platform_admin,
)
from app.core.config import AuthSettings
from app.db.session import get_db
from app.operations.config import OperationsSettings, operations_settings
from app.operations.models import SendReview
from app.operations.queries import active_hold, unconfirmed_message, unreviewed_count
from app.operations.schemas import ApproveRecovery, RecordReview, Status
from app.operations.service import read_status

NO_STORE = {"Cache-Control": "no-store"}
router = APIRouter(
    prefix="/api/v1/operations", tags=["operations"], dependencies=[Depends(require_csrf_origin)]
)
Database = Annotated[Session, Depends(get_db)]
Auth = Annotated[AuthSettings, Depends(get_auth_settings)]
Token = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


@router.get("")
def status(
    response: Response, db: Database, auth: Auth,
    settings: Annotated[OperationsSettings, Depends(operations_settings)],
    token: Token = None, page: Annotated[int, Query(ge=1, le=1000)] = 1,
) -> Status:
    response.headers.update(NO_STORE)
    try:
        with db.begin():
            require_platform_admin(db, auth, token, recent=False)
            return read_status(db, settings, page=page)
    except SQLAlchemyError:
        raise HTTPException(503, "Operational database unavailable", headers=NO_STORE) from None


@router.put("/sends/{message_id}/review", status_code=204)
def review(message_id: UUID, payload: RecordReview, db: Database, auth: Auth,
           token: Token = None) -> Response:
    with db.begin():
        user = require_platform_admin(db, auth, token, recent=True)
        if unconfirmed_message(db, message_id) is None:
            raise HTTPException(409, "Message is no longer awaiting confirmation", headers=NO_STORE)
        stmt = insert(SendReview).values(
            message_id=message_id, reviewed_by=user, disposition=payload.disposition,
        )
        db.execute(stmt.on_conflict_do_update(index_elements=[SendReview.message_id], set_={
            "reviewed_by": user, "disposition": payload.disposition, "reviewed_at": func.now(),
        }))
    return Response(status_code=204, headers=NO_STORE)


@router.post("/recovery/approve", status_code=204)
def approve_recovery(_payload: ApproveRecovery, db: Database, auth: Auth,
                     token: Token = None) -> Response:
    with db.begin():
        user = require_platform_admin(db, auth, token, recent=True)
        hold = active_hold(db, lock=True)
        if hold is None or hold.approved_at is not None:
            raise HTTPException(409, "No active recovery hold", headers=NO_STORE)
        if unreviewed_count(db, all_pending=True):
            raise HTTPException(409, "Review all unconfirmed sends first", headers=NO_STORE)
        hold.approved_at = func.now()
        hold.approved_by = user
    return Response(status_code=204, headers=NO_STORE)
