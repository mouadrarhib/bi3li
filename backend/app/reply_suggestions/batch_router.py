from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai_admin.router import provider_settings
from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.conversations.pagination import InvalidCursor
from app.core.admission import limit_expensive
from app.core.config import DeepSeekSettings, WhatsAppSettings
from app.db.session import get_db
from app.operations.storage import storage_is_critical
from app.reply_suggestions import batch_queries, batch_service
from app.reply_suggestions.batch_schemas import ApprovalRequest, BatchView, PreviewRequest
from app.reply_suggestions.router import NO_STORE, automatic_transport_settings

router = APIRouter(prefix="/api/v1/account/reply-batches")
Owner = Annotated[UserProfile, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_db)]
Provider = Annotated[DeepSeekSettings | None, Depends(provider_settings)]
Meta = Annotated[WhatsAppSettings | None, Depends(automatic_transport_settings)]


def require_batch_space() -> None:
    if storage_is_critical():
        raise HTTPException(503, "Bulk processing is paused: critically low disk space", headers=NO_STORE)


@router.post("/preview", dependencies=[Depends(limit_expensive)])
def preview(
    payload: PreviewRequest, response: Response, owner: Owner, db: Database, provider: Provider, meta: Meta,
) -> BatchView:
    response.headers.update(NO_STORE)
    require_batch_space()
    try:
        with db.begin():
            batch, next_cursor = batch_service.preview(db, owner.id, payload.mode, provider, meta, cursor=payload.cursor)
            return batch_queries.view(db, batch, next_cursor=next_cursor)
    except InvalidCursor:
        raise HTTPException(422, "Invalid conversation cursor", headers=NO_STORE) from None


@router.get("/latest")
def latest(response: Response, owner: Owner, db: Database) -> BatchView | None:
    response.headers.update(NO_STORE)
    batch = batch_queries.latest_batch(db, owner.id)
    return batch_queries.view(db, batch) if batch is not None else None


@router.get("/{batch_id}")
def status(batch_id: UUID, response: Response, owner: Owner, db: Database) -> BatchView:
    response.headers.update(NO_STORE)
    batch = batch_queries.owner_batch(db, owner.id, batch_id)
    if batch is None:
        raise HTTPException(404, "Batch not found", headers=NO_STORE)
    return batch_queries.view(db, batch)


@router.post("/{batch_id}/approve", dependencies=[Depends(limit_expensive)])
def approve(
    batch_id: UUID, payload: ApprovalRequest, response: Response,
    owner: Owner, db: Database, provider: Provider, meta: Meta,
) -> BatchView:
    response.headers.update(NO_STORE)
    try:
        with db.begin():
            batch = batch_queries.owner_batch(db, owner.id, batch_id, lock=True)
            if batch is None:
                raise HTTPException(404, "Batch not found", headers=NO_STORE)
            if batch.status == "preview":
                require_batch_space()
            batch_service.approve(db, batch, payload.mode, provider, meta)
            return batch_queries.view(db, batch)
    except batch_service.BatchConflict as exc:
        raise HTTPException(409, str(exc), headers=NO_STORE) from exc
    except IntegrityError as exc:
        raise HTTPException(409, "A batch is already running", headers=NO_STORE) from exc


@router.post("/{batch_id}/cancel")
def cancel(batch_id: UUID, response: Response, owner: Owner, db: Database) -> BatchView:
    response.headers.update(NO_STORE)
    with db.begin():
        batch = batch_queries.owner_batch(db, owner.id, batch_id, lock=True)
        if batch is None:
            raise HTTPException(404, "Batch not found", headers=NO_STORE)
        if batch.status in ("preview", "running"):
            batch_queries.end_batch(db, batch, "cancelled", "cancelled")
        return batch_queries.view(db, batch)
