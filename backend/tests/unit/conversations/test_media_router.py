from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from PIL import Image
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError
from app.conversations.models import MessageAttachment
from app.conversations.router import get_media_storage, get_send_settings
from app.conversations.schemas import OutgoingMessage
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app
from app.whatsapp.media import MediaStorage

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]


@pytest.fixture
async def media_api(tmp_path):
    db = Mock(spec=Session)
    user = UserProfile(id=uuid4(), email="user@example.com", full_name="Example User")
    storage = MediaStorage(tmp_path / "media")

    def authenticate(_db, token, _idle):
        if token != "valid":
            raise InvalidSessionError
        return user

    with (
        patch.dict(
            app.dependency_overrides,
            {
                get_db: lambda: db,
                get_media_storage: lambda: storage,
                get_send_settings: lambda: Mock(),
                get_auth_settings: lambda: AuthSettings(_env_file=None),
            },
        ),
        patch("app.auth.dependencies.authenticate_session", side_effect=authenticate),
        patch("app.conversations.router.WhatsAppCloudClient"),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, db, user, storage


@pytest.mark.parametrize(
    ("token", "origin", "valid_file", "expected"),
    [
        ("valid", "http://localhost:5173", True, 201),
        ("valid", "http://localhost:5173", False, 415),
        ("missing", "http://localhost:5173", True, 401),
        ("valid", "http://foreign.example", True, 403),
    ],
)
async def test_media_send_uses_session_csrf_and_validated_multipart(
    media_api, token, origin, valid_file, expected
):
    client, db, user, _ = media_api
    conversation_id, key = uuid4(), uuid4()
    file = BytesIO()
    Image.new("RGB", (4, 4)).save(file, format="PNG")
    with patch("app.conversations.router.send_attachment") as send:
        send.return_value = (
            OutgoingMessage(
                id=uuid4(),
                conversation_id=conversation_id,
                whatsapp_message_id="wamid.media",
                idempotency_key=key,
                status="sent",
                message_timestamp=datetime.now(UTC),
            ),
            True,
        )
        response = await client.post(
            f"/api/v1/conversations/{conversation_id}/messages/media",
            headers={
                "Cookie": f"bi3li_session={token}",
                "Origin": origin,
                "Idempotency-Key": str(key),
            },
            data={"caption": "Photo"},
            files={
                "file": (
                    "photo.png",
                    file.getvalue() if valid_file else b"bogus",
                    "image/png",
                )
            },
        )

    assert response.status_code == expected
    if expected == 201:
        assert send.call_args.args[0] is db
        assert send.call_args.kwargs["user_id"] == user.id
        assert send.call_args.kwargs["caption"] == "Photo"
        assert response.json()["idempotency_key"] == str(key)
    else:
        send.assert_not_called()


@pytest.mark.parametrize(
    ("scope", "expected"),
    [("owner", 206), ("other", 404), ("pending", 409), ("anonymous", 401)],
)
async def test_attachment_is_owner_scoped_supports_ranges_and_never_returns_storage_path(
    media_api,
    scope,
    expected,
):
    client, db, user, storage = media_api
    attachment_id = uuid4()
    attachment = MessageAttachment(
        id=attachment_id,
        user_id=user.id if scope != "other" else uuid4(),
        filename="sample.ogg",
        mime_type="audio/ogg",
        storage_path=attachment_id.hex,
        download_after=datetime.now(UTC) if scope == "pending" else None,
    )
    with storage.temporary() as path:
        path.write_bytes(b"test content")
        path.replace(storage.path(attachment_id))

    def select_owned(statement):
        assert "message_attachments.user_id = " in str(statement)
        assert statement.compile().params["id_1"] == attachment_id
        return attachment if statement.compile().params["user_id_1"] == attachment.user_id else None

    db.scalar.side_effect = select_owned
    response = await client.get(
        f"/api/v1/conversations/attachments/{attachment_id}/content?download=true",
        headers={
            "Cookie": f"bi3li_session={'none' if scope == 'anonymous' else 'valid'}",
            "Range": "bytes=0-3",
        },
    )

    assert response.status_code == expected
    assert response.headers["Cache-Control"] == "no-store"
    assert str(storage.root) not in response.text
    if scope == "owner":
        assert response.content == b"test"
        assert response.headers["content-disposition"].startswith("attachment")
        assert response.headers["x-content-type-options"] == "nosniff"
    elif scope == "anonymous":
        db.scalar.assert_not_called()


async def test_multipart_request_is_bounded_before_staging(media_api):
    client, _, _, storage = media_api
    with (
        patch("app.conversations.router.MAX_MULTIPART_BYTES", 256),
        patch.object(storage, "stage_upload") as stage,
    ):
        response = await client.post(
            f"/api/v1/conversations/{uuid4()}/messages/media",
            headers={
                "Cookie": "bi3li_session=valid",
                "Origin": "http://localhost:5173",
                "Idempotency-Key": str(uuid4()),
            },
            files={"file": ("photo.png", b"x" * 512, "image/png")},
        )
    assert response.status_code == 413
    stage.assert_not_called()
