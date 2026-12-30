from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.core.config import ReplyGuidanceSettings
from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.router import get_deepseek
from app.db.session import get_session_factory
from app.reply_suggestions.guidance import GuidanceUnavailable, load_guidance
from app.reply_suggestions.schemas import SuggestedReply
from app.reply_suggestions.service import suggest_reply
from app.resource_recommendations.queries import MessageUnavailable
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage

router = APIRouter(prefix="/api/v1/conversations", tags=["reply suggestions"])
NO_STORE = {"Cache-Control": "no-store"}


def get_reply_guidance() -> dict[str, str]:
    try:
        return load_guidance(ReplyGuidanceSettings())
    except (ValidationError, GuidanceUnavailable):
        raise HTTPException(503, "Reply guidance unavailable", headers=NO_STORE) from None


@router.post("/{conversation_id}/messages/{message_id}/reply-suggestion")
def suggest_inbox_reply(
    conversation_id: UUID,
    message_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    provider: Annotated[DeepSeekExtractor, Depends(get_deepseek)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
    guidance: Annotated[dict[str, str], Depends(get_reply_guidance)],
) -> SuggestedReply:
    response.headers.update(NO_STORE)
    try:
        return suggest_reply(
            sessions,
            provider,
            storage,
            guidance,
            user_id=user.id,
            conversation_id=conversation_id,
            message_id=message_id,
        )
    except LookupError:
        raise HTTPException(404, "Message not found", headers=NO_STORE) from None
    except MessageUnavailable:
        raise HTTPException(
            409, "Customer message unavailable or changed", headers=NO_STORE
        ) from None
    except ExtractionError:
        raise HTTPException(502, "Reply suggestion unavailable", headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Reply suggestion data unavailable", headers=NO_STORE) from None
