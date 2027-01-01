"""Exercise the library through HTTP with PostgreSQL, private storage and fake Meta."""

import json
import subprocess
from asyncio import gather
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from PIL import Image
from pypdf import PdfWriter
from sqlalchemy import MetaData, Table, select, text
from sqlalchemy.orm import sessionmaker

from app.auth.dependencies import get_auth_settings
from app.auth.models import User, UserSession
from app.auth.security import generate_session_token, hash_session_token
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.conversations.router import get_send_settings
from app.conversations.service import apply_delivery_status
from app.core.config import AuthSettings, WhatsAppSettings
from app.db.session import get_db
from app.main import app
from app.realtime.service import event_transaction
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage
from app.whatsapp.models import WhatsAppAccount
from app.whatsapp.schemas import WebhookStatus


@pytest.fixture
def anyio_backend():
    return "asyncio"


def seed_inbox(sessions):
    token = generate_session_token()
    now = datetime.now(UTC)
    phone_id = str(uuid4().int)
    recipient = "12025550100"
    with sessions.begin() as db:
        user = User(
            email=f"{uuid4().hex}@example.test", full_name="Resource fixture", hashed_password="!"
        )
        db.add(user)
        db.flush()
        db.add(
            UserSession(
                user_id=user.id,
                token_hash=hash_session_token(token),
                last_activity_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
        accounts = [
            WhatsAppAccount(
                user_id=user.id, phone_number_id=number, phone_number="0", waba_id="123"
            )
            for number in (phone_id, str(uuid4().int))
        ]
        contact = Contact(user_id=user.id, phone_number=recipient, whatsapp_id=recipient)
        db.add_all([*accounts, contact])
        db.flush()
        threads = [
            Conversation(user_id=user.id, contact_id=contact.id, whatsapp_account_id=account.id)
            for account in accounts
        ]
        db.add_all(threads)
        db.flush()
        inbound = Message(
            user_id=user.id,
            conversation_id=threads[0].id,
            direction="inbound",
            message_type="text",
            content="Existing customer message",
            status="received",
            message_timestamp=now - timedelta(minutes=1),
        )
        db.add(inbound)
        db.flush()
        return SimpleNamespace(
            user=user.id,
            thread=threads[0].id,
            other_thread=threads[1].id,
            inbound=inbound.id,
            account=accounts[0].id,
            phone_id=phone_id,
            recipient=recipient,
            headers={"Cookie": f"bi3li_session={token}"},
        )


@pytest.fixture
async def api(sessions, tmp_path):
    owner, other = seed_inbox(sessions), seed_inbox(sessions)
    storage = MediaStorage(tmp_path / "private")
    settings = WhatsAppSettings(
        _env_file=None,
        waba_id="123",
        phone_number_id=owner.phone_id,
        display_number="12025550101",
        authorized_recipient=owner.recipient,
        outbound_enabled=True,
        api_version="v99.0",
        access_token="test-token",
        app_secret="test-secret",
        verify_token="test-verify",
    )
    messages, uploads, outcomes, events = [], [], [], []

    def meta(request):
        assert request.url.host == "graph.facebook.com"
        if request.url.path.endswith("/media"):
            uploads.append(request.read())
            return httpx.Response(200, json={"id": str(len(uploads))})
        assert request.url.path.endswith("/messages")
        messages.append(json.loads(request.content))
        outcome = outcomes.pop(0) if outcomes else "accept"
        if outcome == "reject":
            return httpx.Response(400, json={"error": {"code": 131000}})
        if outcome == "timeout":
            raise httpx.ReadTimeout("fixture timeout", request=request)
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{uuid4().hex}"}]})

    def get_sql_session():
        with sessions() as session:
            yield session

    overrides = {
        get_db: get_sql_session,
        get_send_settings: lambda: settings,
        get_media_storage: lambda: storage,
        get_auth_settings: lambda: AuthSettings(
            _env_file=None, csrf_trusted_origins=["http://test"]
        ),
    }
    with (
        patch.dict(app.dependency_overrides, overrides),
        patch(
            "app.conversations.router.WhatsAppCloudClient",
            side_effect=lambda settings: WhatsAppCloudClient(
                settings, transport=httpx.MockTransport(meta)
            ),
        ),
        patch(
            "app.realtime.service.connection_manager.publish",
            side_effect=lambda user, event: events.append((user, event)),
        ),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Origin": "http://test"},
        ) as client:
            yield SimpleNamespace(
                client=client,
                owner=owner,
                other=other,
                sessions=sessions,
                storage=storage,
                messages=messages,
                uploads=uploads,
                outcomes=outcomes,
                events=events,
            )


def payload(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


async def create_resource(api, *, principal=None, vehicle=None):
    actor = principal or api.owner
    return payload(
        await api.client.post(
            "/api/v1/resources",
            headers=actor.headers,
            json={"title": "Vehicle info", "category": "Specs", "vehicle_model_id": vehicle},
        ),
        201,
    )["id"]


async def add_text(api, resource, *, visibility="customer_facing"):
    return payload(
        await api.client.post(
            f"/api/v1/resources/{resource}/items",
            headers=api.owner.headers,
            json={"text": "واش كاين؟", "language": "darija", "visibility": visibility},
        ),
        201,
    )["id"]


async def upload_resource(api, resource, filename, content, mime, position=0):
    return payload(
        await api.client.post(
            f"/api/v1/resources/{resource}/items/upload",
            headers=api.owner.headers,
            files={"file": (filename, content, mime)},
            data={"visibility": "customer_facing", "position": str(position)},
        ),
        201,
    )["id"]


def image_bytes():
    buffer = BytesIO()
    Image.new("RGB", (480, 320), "#147857").save(buffer, format="PNG")
    return buffer.getvalue()


def video_and_voice(tmp_path):
    voice = tmp_path / "note.webm"
    video = tmp_path / "clip.mp4"
    encoders = subprocess.check_output(
        ["ffmpeg", "-hide_banner", "-encoders"], text=True, timeout=10
    )
    h264 = "libx264" if " libx264 " in encoders else "libopenh264"
    for switches, path in (
        (["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-c:a", "libopus"], voice),
        (
            ["-f", "lavfi", "-i", "color=c=white:s=32x32:r=5", "-c:v", h264, "-pix_fmt", "yuv420p"],
            video,
        ),
    ):
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", *switches, "-t", "0.5", str(path)],
            check=True,
            timeout=15,
        )
    return voice.read_bytes(), video.read_bytes()


def send(api, item, *, key=None, text_content=None, principal=None, thread=None):
    actor = principal or api.owner
    path = f"/api/v1/conversations/{thread or api.owner.thread}/messages"
    body = {"content": text_content, "resource_item_ids": [item]}
    if text_content is None:
        path += "/resource"
        body = {"item_id": item}
    return api.client.post(
        path,
        headers=actor.headers | {"Idempotency-Key": str(key or uuid4())},
        json=body,
    )


async def picker(api, *, thread=None, **filters):
    return payload(
        await api.client.get(
            "/api/v1/resources/picker",
            headers=api.owner.headers,
            params={"conversation_id": str(thread or api.owner.thread), **filters},
        )
    )


@pytest.mark.anyio
async def test_all_saved_content_formats_history_and_preview(api, tmp_path):
    vehicle = payload(
        await api.client.post(
            "/api/v1/vehicle-models",
            headers=api.owner.headers,
            json={"make": "Renault", "model": "Express Van"},
        ),
        201,
    )["id"]
    resource = await create_resource(api, vehicle=vehicle)
    source_text = await add_text(api, resource)
    internal = await add_text(api, resource, visibility="internal")
    voice, video = video_and_voice(tmp_path)
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    pdf = BytesIO()
    writer.write(pdf)
    files = [
        ("voice.webm", voice, "audio/webm"),
        ("photo.png", image_bytes(), "image/png"),
        ("clip.mp4", video, "video/mp4"),
        ("specs.pdf", pdf.getvalue(), "application/pdf"),
    ]
    item_ids = [
        await upload_resource(api, resource, *entry, position=index + 1)
        for index, entry in enumerate(files)
    ]
    stored_content = [api.storage.path(UUID(item_id)).read_bytes() for item_id in item_ids]
    photo_path = f"/api/v1/resources/{resource}/items/{item_ids[1]}"
    thumb = await api.client.get(f"{photo_path}/thumbnail", headers=api.owner.headers)
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
    with Image.open(BytesIO(thumb.content)) as image:
        assert image.size == (240, 160)
    assert (
        await api.client.get(f"{photo_path}/thumbnail", headers=api.other.headers)
    ).status_code == 404
    partial = await api.client.get(
        f"{photo_path}/preview", headers=api.owner.headers | {"Range": "bytes=0-7"}
    )
    assert partial.status_code == 206 and partial.content == files[1][1][:8]

    assert [entry["item"]["id"] for entry in await picker(api, q="واش", language="darija")] == [
        source_text
    ]
    assert (await send(api, internal, text_content="Edited")).status_code == 404
    preference = f"/api/v1/resources/picker/{api.owner.thread}/vehicle"
    payload(
        await api.client.patch(
            preference, json={"vehicle_model_id": vehicle}, headers=api.owner.headers
        )
    )
    assert (
        payload(await api.client.get(preference, headers=api.owner.headers))["vehicle_model_id"]
        == vehicle
    )
    assert (await api.client.get(preference, headers=api.other.headers)).status_code == 404
    assert (
        await api.client.patch(
            preference, json={"vehicle_model_id": vehicle}, headers=api.other.headers
        )
    ).status_code == 404
    foreign_vehicle = payload(
        await api.client.post(
            "/api/v1/vehicle-models",
            headers=api.other.headers,
            json={"make": "Other", "model": "Owner"},
        ),
        201,
    )["id"]
    assert (
        await api.client.patch(
            preference,
            headers=api.owner.headers,
            json={"vehicle_model_id": foreign_vehicle},
        )
    ).status_code == 404

    payload(
        await api.client.patch(
            f"/api/v1/resources/{resource}", json={"favorite": True}, headers=api.owner.headers
        )
    )
    assert (
        len(await picker(api, favorites_only="true", category="specs", vehicle_model_id=vehicle))
        == 5
    )
    assert await picker(api, recent_only="true") == []

    edited = "Edited reply — متوفرة الآن"
    sent_text = payload(await send(api, source_text, text_content=edited), 201)
    sent = [payload(await send(api, item), 201) for item in item_ids]
    assert [message["type"] for message in api.messages] == [
        "text",
        "audio",
        "image",
        "video",
        "document",
    ]
    assert api.messages[0]["text"]["body"] == edited
    assert api.messages[1]["audio"]["voice"] is True
    assert api.messages[-1]["document"]["filename"] == "specs.pdf"
    assert len(api.uploads) == 4
    matched = await picker(api, thread=api.owner.other_thread, recent_only="true")
    assert {entry["item"]["id"] for entry in matched} == {source_text, *item_ids}
    assert all(entry["last_sent_at"] for entry in matched)
    assert (
        await api.client.get(
            "/api/v1/resources/picker",
            headers=api.other.headers,
            params={"conversation_id": str(api.owner.thread), "recent_only": "true"},
        )
    ).status_code == 404
    assert all(user == api.owner.user for user, _ in api.events)
    assert sum(event.type == "message.sent" for _, event in api.events) == 5

    timeline = f"/api/v1/conversations/{api.owner.thread}/messages"
    before = payload(await api.client.get(timeline, headers=api.owner.headers))["items"]
    assert {row["id"] for row in before} == {
        str(api.owner.inbound),
        sent_text["id"],
        *(row["id"] for row in sent),
    }
    assert (
        await api.client.delete(f"/api/v1/resources/{resource}", headers=api.owner.headers)
    ).status_code == 204
    after = payload(await api.client.get(timeline, headers=api.owner.headers))["items"]
    assert after == before
    attachments_by_message = {row["id"]: row["attachments"] for row in after}
    for message, expected in zip(sent, stored_content, strict=True):
        (attachment,) = attachments_by_message[message["id"]]
        download = await api.client.get(
            f"/api/v1/conversations/attachments/{attachment['id']}/content",
            headers=api.owner.headers,
        )
        assert download.status_code == 200 and download.content == expected
        assert not api.storage.path(UUID(attachment["id"])).stat().st_mode & 0o077


@pytest.mark.anyio
async def test_failure_retry_concurrency_and_archive_guards(api):
    vehicle = payload(
        await api.client.post(
            "/api/v1/vehicle-models",
            headers=api.owner.headers,
            json={"make": "Dacia", "model": "Duster"},
        ),
        201,
    )["id"]
    resource = await create_resource(api, vehicle=vehicle)
    item = await upload_resource(api, resource, "photo.png", image_bytes(), "image/png")
    source = await add_text(api, resource)
    foreign = await create_resource(api, principal=api.other)
    foreign_item = payload(
        await api.client.post(
            f"/api/v1/resources/{foreign}/items",
            headers=api.other.headers,
            json={"text": "Private to the other user", "visibility": "customer_facing"},
        ),
        201,
    )["id"]
    assert (await send(api, foreign_item, text_content="Attempt")).status_code == 404
    assert (await send(api, item, principal=api.other)).status_code == 404
    assert api.messages == []

    api.outcomes.append("reject")
    failed_key = uuid4()
    failed = payload(await send(api, item, key=failed_key), 502)
    assert failed["status"] == "failed"
    assert await picker(api, recent_only="true") == []
    assert payload(await send(api, item, key=failed_key)) == failed
    assert len(api.messages) == len(api.uploads) == 1

    key = uuid4()
    api.outcomes.append("timeout")
    attempts = await gather(send(api, item, key=key), send(api, item, key=key))
    assert sorted(response.status_code for response in attempts) == [200, 202]
    pending = attempts[0].json()
    assert all(response.json() == pending for response in attempts)
    assert pending["status"] == "pending" and len(api.messages) == len(api.uploads) == 2
    assert await picker(api, recent_only="true") == []
    assert (await send(api, source, key=key, text_content="Different payload")).status_code == 409

    delivery = WebhookStatus.model_validate(
        {
            "id": "wamid.recovered",
            "status": "delivered",
            "timestamp": str(int(datetime.now(UTC).timestamp())),
            "recipient_id": api.owner.recipient,
            "biz_opaque_callback_data": pending["id"],
        }
    )
    with api.sessions() as db, event_transaction(db) as events:
        apply_delivery_status(
            db, db.get(WhatsAppAccount, api.owner.account), delivery, events=events
        )
    assert payload(await send(api, item, key=key))["status"] == "delivered"
    assert [entry["item"]["id"] for entry in await picker(api, recent_only="true")] == [item]

    for path in (f"/api/v1/resources/{resource}", f"/api/v1/vehicle-models/{vehicle}"):
        payload(await api.client.patch(path, headers=api.owner.headers, json={"archived": True}))
        assert await picker(api) == []
        assert (await send(api, item)).status_code == 404
        assert (await send(api, source, text_content="Archived text")).status_code == 404
        assert payload(await send(api, item, key=key))["status"] == "delivered"
        payload(await api.client.patch(path, headers=api.owner.headers, json={"archived": False}))
    assert len(api.messages) == len(api.uploads) == 2


def test_upgrade_backfills_existing_resource_sends_without_changing_messages(postgres_at):
    item_id, message_id, resource_id = uuid4(), uuid4(), uuid4()
    owner, account, contact, thread, inbound = (uuid4() for _ in range(5))
    with postgres_at("ac1f83b702df") as (engine, config):
        metadata = MetaData()
        with engine.begin() as connection:

            def insert_historical(table_name, **values):
                table = Table(table_name, metadata, autoload_with=connection)
                connection.execute(table.insert().values(**values))

            insert_historical(
                "users",
                id=owner,
                email="historical@example.test",
                full_name="Resource fixture",
                hashed_password="!",
            )
            insert_historical(
                "whatsapp_accounts",
                id=account,
                user_id=owner,
                phone_number="12025550198",
                phone_number_id="1",
                waba_id="2",
            )
            insert_historical(
                "contacts",
                id=contact,
                user_id=owner,
                whatsapp_id="12025550100",
                phone_number="12025550100",
            )
            insert_historical(
                "conversations",
                id=thread,
                user_id=owner,
                whatsapp_account_id=account,
                contact_id=contact,
            )
            insert_historical(
                "resources",
                id=resource_id,
                user_id=owner,
                title="Before",
                category="Specs",
            )
            insert_historical(
                "messages",
                id=inbound,
                user_id=owner,
                conversation_id=thread,
                direction="inbound",
                message_type="text",
                status="received",
                message_timestamp=datetime.now(UTC),
                content="Existing customer message",
            )
            insert_historical(
                "messages",
                id=message_id,
                user_id=owner,
                conversation_id=thread,
                direction="outbound",
                message_type="image",
                status="sent",
                message_timestamp=datetime.now(UTC),
                whatsapp_message_id="wamid.before",
                provider_metadata={"upload": {"resource_item_id": str(item_id)}},
            )
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            command.check(config)
        with sessionmaker(bind=engine)() as db:
            message = db.scalar(select(Message).where(Message.id == message_id))
            assert message.whatsapp_message_id == "wamid.before" and message.status == "sent"
            assert (
                db.scalar(
                    text(
                        "SELECT resource_item_id FROM message_resource_items WHERE message_id=:id"
                    ),
                    {"id": message_id},
                )
                == item_id
            )
            assert db.get(Message, inbound).content == "Existing customer message"
            assert db.execute(
                text("SELECT title, archived, favorite FROM resources WHERE id=:id"),
                {"id": resource_id},
            ).one() == ("Before", False, False)
