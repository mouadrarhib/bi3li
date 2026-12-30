from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from httpx import Client
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.core.config import DeepSeekSettings
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.pipeline import AnalysisResult, analyze_message
from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.db.session import get_session_factory

router = APIRouter(prefix="/api/v1/conversations", tags=["customer intelligence"])
NO_STORE = {"Cache-Control": "no-store"}


def get_deepseek() -> Iterator[DeepSeekExtractor]:
    try:
        settings = DeepSeekSettings()
    except ValidationError:
        raise HTTPException(503, "Extraction unavailable", headers=NO_STORE) from None
    if not settings.enabled:
        raise HTTPException(503, "Extraction unavailable", headers=NO_STORE)
    with Client(
        headers={"Authorization": f"Bearer {settings.api_key.get_secret_value()}"},
        trust_env=False,
    ) as client:
        yield DeepSeekExtractor(client, model=settings.model, thinking="enabled")


@router.post("/{conversation_id}/messages/{message_id}/analyze", response_model_exclude_none=True)
def analyze_inbox_message(
    conversation_id: UUID,
    message_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    provider: Annotated[DeepSeekExtractor, Depends(get_deepseek)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    evaluate: bool = False,
) -> AnalysisResult:
    store = PersistentConversationAnalysis(
        sessions, user_id=user.id, conversation_id=conversation_id
    )
    response.headers.update(NO_STORE)
    try:
        return analyze_message(store, message_id, provider, evaluate=evaluate)
    except LookupError:
        raise HTTPException(404, "Message not found", headers=NO_STORE) from None
    except ValueError:
        raise HTTPException(409, "Message unavailable or changed", headers=NO_STORE) from None
    except ExtractionError:
        raise HTTPException(502, "Extraction unavailable", headers=NO_STORE) from None
    except SQLAlchemyError:
        raise HTTPException(503, "Database unavailable", headers=NO_STORE) from None
