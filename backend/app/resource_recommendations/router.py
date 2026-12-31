from logging import getLogger
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.service import AI_UNAVAILABLE
from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.core.admission import limit_expensive
from app.customer_intelligence.provider import AIUnavailable, DeepSeekExtractor, ExtractionError
from app.customer_intelligence.router import get_deepseek
from app.db.session import get_session_factory
from app.resource_recommendations.feedback import (
    record_feedback,
    summarize_feedback,
    track_suggestions,
)
from app.resource_recommendations.queries import MessageUnavailable
from app.resource_recommendations.schemas import (
    RecommendationFeedback,
    RecommendationFeedbackSummary,
    ResourceRecommendation,
)
from app.resource_recommendations.service import recommend_resources
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage

router = APIRouter(prefix="/api/v1/conversations", tags=["resource recommendations"])
NO_STORE = {"Cache-Control": "no-store"}
logger = getLogger(__name__)


@router.post(
    "/{conversation_id}/messages/{message_id}/resource-recommendations",
    dependencies=[Depends(limit_expensive)],
)
def recommend_inbox_resources(
    conversation_id: UUID,
    message_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    provider: Annotated[DeepSeekExtractor, Depends(get_deepseek)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
) -> ResourceRecommendation:
    response.headers.update(NO_STORE)
    try:
        result = recommend_resources(
            sessions,
            provider,
            storage,
            user_id=user.id,
            conversation_id=conversation_id,
            message_id=message_id,
            on_demand=True,
        )
    except LookupError:
        raise HTTPException(404, "Message not found", headers=NO_STORE) from None
    except MessageUnavailable:
        raise HTTPException(
            409, "Customer message unavailable or changed", headers=NO_STORE
        ) from None
    except AIUnavailable:
        raise HTTPException(503, AI_UNAVAILABLE, headers=NO_STORE) from None
    except ExtractionError:
        raise HTTPException(502, AI_UNAVAILABLE, headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Recommendation data unavailable", headers=NO_STORE) from None
    if result.recommended_resource_ids:
        try:
            review_id = track_suggestions(
                sessions,
                user_id=user.id,
                conversation_id=conversation_id,
                message_id=message_id,
                resource_ids=result.recommended_resource_ids,
            )
            response.headers["X-Recommendation-Id"] = str(review_id)
        except SQLAlchemyError:
            logger.warning("Could not track resource recommendation feedback")
    return result


@router.get("/recommendation-feedback/summary")
def feedback_summary(
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> RecommendationFeedbackSummary:
    response.headers.update(NO_STORE)
    try:
        return summarize_feedback(sessions, user.id)
    except SQLAlchemyError:
        raise HTTPException(503, "Recommendation feedback unavailable", headers=NO_STORE) from None


@router.post("/recommendation-feedback/{review_id}", status_code=204)
def submit_feedback(
    review_id: UUID,
    payload: RecommendationFeedback,
    user: Annotated[UserProfile, Depends(get_current_user)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> Response:
    try:
        record_feedback(sessions, user.id, review_id, payload)
    except LookupError:
        raise HTTPException(
            404, "Recommendation or selected resource not found", headers=NO_STORE
        ) from None
    except SQLAlchemyError:
        raise HTTPException(503, "Recommendation feedback unavailable", headers=NO_STORE) from None
    return Response(status_code=204, headers=NO_STORE)
