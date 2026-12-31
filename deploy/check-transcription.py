"""Check the private dependencies of the transcription worker."""

from urllib.parse import urljoin
from urllib.request import urlopen

from sqlalchemy import text

from app.core.config import ASRSettings
from app.db.session import get_session_factory

with get_session_factory()() as db:
    db.execute(text("SELECT 1"))
with urlopen(urljoin(str(ASRSettings().base_url), "/health"), timeout=3) as response:
    if response.status != 200:
        raise SystemExit("ASR is not ready.")
