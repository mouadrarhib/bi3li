from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError
from app.conversations.models import MessageAttachment
from app.core.config import ASRSettings, AuthSettings
from app.db.session import get_db
from app.main import app
from app.transcription.errors import TranscriptionError
from app.transcription.provider import Transcript, TranscriptionProvider
from app.transcription.router import get_asr_settings, get_transcription_provider
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]


@pytest.fixture
async def transcription_api(tmp_path):
    db = MagicMock(spec=Session)
    user = UserProfile(id=uuid4(), email="user@example.com", full_name="Example User")
    provider = Mock(spec=TranscriptionProvider)
    storage = MediaStorage(tmp_path / "media")

    def authenticate(_db, token, _timeout):
        if token != "valid":
            raise InvalidSessionError
        return user

    with (
        patch.dict(
            app.dependency_overrides,
            {
                get_db: lambda: db,
                get_auth_settings: lambda: AuthSettings(_env_file=None),
                get_asr_settings: lambda: ASRSettings(_env_file=None),
                get_media_storage: lambda: storage,
                get_transcription_provider: lambda: provider,
            },
        ),
        patch("app.auth.dependencies.authenticate_session", side_effect=authenticate),
        patch("app.transcription.service.run_ffmpeg_tool") as convert,
        patch("app.transcription.router.save_manual_transcript") as save,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, user, db, provider, storage, convert, save


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("success", 200),
        ("invalid_uuid", 422),
        ("anonymous", 401),
        ("no_origin", 403),
        ("foreign_origin", 403),
        ("wrong_owner", 404),
        ("pending", 409),
        ("non_audio", 415),
        ("unsafe_path", 404),
        ("missing_file", 404),
        ("invalid_audio", 422),
        ("unavailable", 503),
        ("timeout", 504),
        ("bad_response", 502),
    ],
)
async def test_transcription_endpoint_enforces_attachment_scope_and_maps_errors(
    transcription_api, case, expected
):
    client, user, db, provider, storage, convert, save = transcription_api
    attachment_id = uuid4()
    attachment = MessageAttachment(
        id=attachment_id,
        user_id=uuid4() if case == "wrong_owner" else user.id,
        media_type="video" if case == "non_audio" else "audio",
        mime_type="video/mp4" if case == "non_audio" else "audio/ogg",
        storage_path="../private" if case == "unsafe_path" else attachment_id.hex,
        download_after=datetime.now(UTC) if case == "pending" else None,
    )
    storage.root.mkdir(mode=0o700)
    if case != "missing_file":
        storage.path(attachment_id).write_bytes(b"original attachment")

    def select_owned(statement):
        compiled = statement.compile()
        assert "message_attachments.user_id =" in str(compiled)
        assert compiled.params["id_1"] == attachment_id
        return attachment if compiled.params["user_id_1"] == attachment.user_id else None

    db.scalar.side_effect = select_owned
    headers = {}
    if case != "anonymous":
        headers["Cookie"] = "bi3li_session=valid"
    if case != "no_origin":
        headers["Origin"] = (
            "https://foreign.example" if case == "foreign_origin" else "http://localhost:5173"
        )
    if case in {"unavailable", "timeout", "bad_response"}:
        provider.transcribe.side_effect = TranscriptionError(case, "Transcription failed.")
    else:
        provider.transcribe.return_value = Transcript("نعم", "Darija")
    convert.return_value = b"" if case == "invalid_audio" else bytes(128)

    path_id = "not-a-uuid" if case == "invalid_uuid" else attachment_id
    response = await client.post(f"/api/v1/transcription/attachments/{path_id}", headers=headers)

    assert response.status_code == expected
    assert str(storage.root) not in response.text
    if case != "invalid_uuid":
        assert response.headers["Cache-Control"] == "no-store"
    if case in {"success", "unavailable", "timeout", "bad_response"}:
        provider.transcribe.assert_called_once()
    else:
        provider.transcribe.assert_not_called()
    if case in {"anonymous", "no_origin", "foreign_origin", "invalid_uuid"}:
        db.scalar.assert_not_called()
    if case == "success":
        save.assert_called_once()
        assert save.call_args.kwargs["user_id"] == user.id
        assert save.call_args.kwargs["attachment_id"] == attachment_id
        result = response.json()
        assert result["text"] == "نعم"
        assert result["language"] == "Darija"
        assert result["processing_duration_seconds"] >= 0
    else:
        save.assert_not_called()
