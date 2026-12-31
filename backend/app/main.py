from contextlib import asynccontextmanager
from logging import getLogger
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.router import router as auth_router
from app.commercial.router import router as commercial_router
from app.commercial.worker import commercial_projection_lifespan
from app.conversations.router import router as conversations_router
from app.core.config import ASRAutomationSettings, Settings
from app.customer_intelligence.router import router as customer_intelligence_router
from app.customer_intelligence.worker import intelligence_lifespan
from app.db.session import get_db
from app.labels.router import router as labels_router
from app.notifications.router import router as notifications_router
from app.realtime.router import router as realtime_router
from app.reply_suggestions.router import router as reply_suggestions_router
from app.reply_suggestions.router import settings_router as reply_settings_router
from app.reply_suggestions.worker import reply_preparation_lifespan
from app.resource_library.router import router as resource_library_router
from app.resource_recommendations.router import router as resource_recommendations_router
from app.transcription.notifications import transcription_notifications_lifespan
from app.transcription.router import router as transcription_router
from app.whatsapp.media_worker import media_worker_lifespan
from app.whatsapp.router import router as whatsapp_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        auto_transcribe = ASRAutomationSettings().auto_transcribe
    except ValidationError:
        getLogger(__name__).warning(
            "Invalid ASR_AUTO_TRANSCRIBE setting. Automatic transcription disabled."
        )
        auto_transcribe = False
    async with (
        media_worker_lifespan(app, auto_transcribe=auto_transcribe),
        commercial_projection_lifespan(),
        intelligence_lifespan(),
        reply_preparation_lifespan(auto_transcribe=auto_transcribe) as preparations,
        transcription_notifications_lifespan(
            auto_transcribe, preparations=preparations, fiches=True, assistance=True,
            commercial_notifications=True,
        ),
    ):
        yield


app = FastAPI(title=Settings().app_name, lifespan=lifespan)
app.include_router(auth_router)
app.include_router(commercial_router)
app.include_router(conversations_router)
app.include_router(customer_intelligence_router)
app.include_router(labels_router)
app.include_router(notifications_router)
app.include_router(realtime_router)
app.include_router(reply_suggestions_router)
app.include_router(reply_settings_router)
app.include_router(resource_library_router)
app.include_router(resource_recommendations_router)
app.include_router(transcription_router)
app.include_router(whatsapp_router)


@app.get("/api/v1/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/health/db")
def database_health(db: Annotated[Session, Depends(get_db)]) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Database unavailable") from None

    return {"status": "ok"}
