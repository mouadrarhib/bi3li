from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Path, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.service import AI_UNAVAILABLE
from app.auth.dependencies import (
    SESSION_COOKIE,
    get_auth_settings,
    get_current_user,
    require_platform_admin,
)
from app.auth.schemas import UserProfile
from app.core.admission import limit_expensive
from app.core.config import AuthSettings, DeepSeekSettings
from app.customer_intelligence.fiche import (
    edit_field,
    read_fiche,
    read_field_history,
    save_sales_entry,
)
from app.customer_intelligence.fiche_schemas import ClientFiche, EditFicheField, FicheFieldHistory
from app.customer_intelligence.manual import InvalidFieldEdit, StaleFiche
from app.customer_intelligence.persistence import AnalysisBusy, PersistentConversationAnalysis
from app.customer_intelligence.pipeline import AnalysisResult, analyze_message
from app.customer_intelligence.provider import (
    AIUnavailable,
    DeepSeekExtractor,
    ExtractionError,
    deepseek_client,
)
from app.customer_intelligence.sales_schemas import SavedSalesEntry, SaveSalesEntry
from app.db.session import get_session_factory

router = APIRouter(prefix="/api/v1/conversations", tags=["customer intelligence"])
NO_STORE = {"Cache-Control": "no-store"}
FieldId = Annotated[str, Path(min_length=1, max_length=150)]


@router.get("/{conversation_id}/fiche", dependencies=[Depends(limit_expensive)])
def get_client_fiche(
    conversation_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> ClientFiche:
    response.headers.update(NO_STORE)
    try:
        return read_fiche(sessions, user_id=user.id, conversation_id=conversation_id)
    except LookupError:
        raise HTTPException(404, "Conversation not found", headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Client fiche unavailable", headers=NO_STORE) from None


@router.get("/{conversation_id}/fiche/fields/{field_id}/history")
def get_fiche_field_history(
    conversation_id: UUID,
    field_id: FieldId,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> FicheFieldHistory:
    response.headers.update(NO_STORE)
    try:
        return read_field_history(
            sessions, user_id=user.id, conversation_id=conversation_id, field_id=field_id
        )
    except LookupError:
        raise HTTPException(404, "Client fiche field not found", headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Client fiche unavailable", headers=NO_STORE) from None


@router.patch("/{conversation_id}/fiche/fields/{field_id}")
def patch_fiche_field(
    conversation_id: UUID,
    field_id: FieldId,
    request: EditFicheField,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> FicheFieldHistory:
    response.headers.update(NO_STORE)
    try:
        return edit_field(
            sessions, user_id=user.id, conversation_id=conversation_id,
            field_id=field_id, request=request,
        )
    except LookupError:
        raise HTTPException(404, "Editable fiche field not found", headers=NO_STORE) from None
    except StaleFiche as exc:
        raise HTTPException(409, str(exc), headers=NO_STORE) from None
    except InvalidFieldEdit as exc:
        raise HTTPException(422, str(exc), headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Client fiche unavailable", headers=NO_STORE) from None


@router.post("/{conversation_id}/fiche/sales")
def post_fiche_sales_entry(
    conversation_id: UUID,
    request: SaveSalesEntry,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> SavedSalesEntry:
    response.headers.update(NO_STORE)
    try:
        return save_sales_entry(sessions, user_id=user.id, conversation_id=conversation_id, request=request)
    except LookupError:
        raise HTTPException(404, "Client fiche or sales record not found", headers=NO_STORE) from None
    except StaleFiche as exc:
        raise HTTPException(409, str(exc), headers=NO_STORE) from None
    except InvalidFieldEdit as exc:
        raise HTTPException(422, str(exc), headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Client fiche unavailable", headers=NO_STORE) from None


def get_deepseek(
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> Iterator[DeepSeekExtractor]:
    try:
        settings = DeepSeekSettings()
    except ValidationError:
        raise HTTPException(503, AI_UNAVAILABLE, headers=NO_STORE) from None
    if not settings.enabled:
        raise HTTPException(503, AI_UNAVAILABLE, headers=NO_STORE)
    with deepseek_client(settings, sessions) as provider:
        yield provider


def require_evaluation_role(
    user: Annotated[UserProfile, Depends(get_current_user)], evaluate: bool = False,
) -> None:
    if evaluate and not user.is_admin:
        raise HTTPException(403, "Administrator access required", headers=NO_STORE)


def authorize_history_extraction(
    auth: Annotated[AuthSettings, Depends(get_auth_settings)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    historical: bool = False,
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> bool:
    if historical:
        with sessions.begin() as db:
            require_platform_admin(db, auth, token, recent=True)
    return historical


@router.post(
    "/{conversation_id}/messages/{message_id}/analyze",
    response_model_exclude_none=True,
    dependencies=[Depends(require_evaluation_role), Depends(limit_expensive)],
)
def analyze_inbox_message(
    conversation_id: UUID,
    message_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    historical: Annotated[bool, Depends(authorize_history_extraction)],
    provider: Annotated[DeepSeekExtractor, Depends(get_deepseek)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    evaluate: bool = False,
) -> AnalysisResult:
    store = PersistentConversationAnalysis(
        sessions, user_id=user.id, conversation_id=conversation_id
    )
    response.headers.update(NO_STORE)
    try:
        return analyze_message(
            store, message_id, provider, evaluate=evaluate,
            intent="authorized_history" if historical else "current",
        )
    except AnalysisBusy:
        raise HTTPException(409, "Conversation extraction is in progress", headers=NO_STORE) from None
    except LookupError:
        raise HTTPException(404, "Message not found", headers=NO_STORE) from None
    except ValueError:
        raise HTTPException(409, "Message unavailable or changed", headers=NO_STORE) from None
    except AIUnavailable:
        raise HTTPException(503, AI_UNAVAILABLE, headers=NO_STORE) from None
    except ExtractionError:
        raise HTTPException(502, AI_UNAVAILABLE, headers=NO_STORE) from None
    except SQLAlchemyError:
        raise HTTPException(503, "Database unavailable", headers=NO_STORE) from None
