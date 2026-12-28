from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.router import router as auth_router
from app.conversations.router import router as conversations_router
from app.core.config import Settings
from app.db.session import get_db
from app.realtime.router import router as realtime_router
from app.whatsapp.media_worker import media_worker_lifespan
from app.whatsapp.router import router as whatsapp_router

app = FastAPI(title=Settings().app_name, lifespan=media_worker_lifespan)
app.include_router(auth_router)
app.include_router(conversations_router)
app.include_router(realtime_router)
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
