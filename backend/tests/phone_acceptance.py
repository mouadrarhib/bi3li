"""Inject synthetic inputs into the isolated Milestone 12.7.1 phone staging instance."""

import argparse
import hmac
import json
import subprocess
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, null, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.auth.models import User
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message, MessageAttachment
from app.core.config import ENV_FILE, DatabaseSettings, MediaSettings, WhatsAppWebhookSettings
from app.customer_intelligence.fiche import read_fiche, save_sales_entry
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.sales_schemas import SaveSalesEntry, Task
from app.customer_intelligence.schemas import Message as Evidence
from app.db.session import get_session_factory
from app.notifications.push_models import PushDelivery, PushSubscription
from app.reply_suggestions import models as reply_models  # noqa: F401
from app.transcription.models import MessageTranscription
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import MediaStorage
from app.whatsapp.models import WhatsAppAccount
from tests.unit.customer_intelligence.wire import encode, event

OWNER_EMAIL = "phone-a@example.com"
CUSTOMER = "12025550123"
SLOT = "phone-fixture"
VOICE_TEXT = "Hello. This is the Bi3Li smartphone acceptance voice note. No real customer data."


def replay_provider(
    sessions: sessionmaker[Session], owner_id: UUID, provider: str, *, replay: bool
) -> None:
    stamp = datetime.now(UTC).replace(microsecond=0)
    marker = uuid4().hex
    content = f"Synthetic {provider.upper()} acceptance event {marker[:8]}"
    if provider == "meta":
        path = "/webhook"
        key = WhatsAppWebhookSettings().app_secret.get_secret_value().encode()
        payload = {"object": "whatsapp_business_account", "entry": [{
            "id": "127100", "changes": [{"field": "messages", "value": {
                "metadata": {"phone_number_id": "127101"},
                "contacts": [{"wa_id": CUSTOMER, "profile": {"name": "Synthetic Phone Contact"}}],
                "messages": [{
                    "id": f"wamid.phone-{marker}", "from": CUSTOMER,
                    "timestamp": str(int(stamp.timestamp())), "type": "text",
                    "text": {"body": content},
                }],
            }}],
        }]}
    else:
        path = f"/gowa/webhook/{SLOT}"
        key = GoWASettings().devices[SLOT].webhook_secret.get_secret_value().encode()
        jid = f"{CUSTOMER}@s.whatsapp.net"
        payload = {
            "event": "message", "device_id": SLOT, "device_jid": "12025550102@s.whatsapp.net",
            "timestamp": stamp.isoformat(),
            "payload": {"id": marker, "chat_id": jid, "from": jid, "body": content, "is_from_me": False},
        }
    body = json.dumps(payload).encode()
    headers = {"X-Hub-Signature-256": "sha256=" + hmac.digest(key, body, "sha256").hex()}
    if provider == "gowa":
        signed_at = str(int(stamp.timestamp()))
        headers.update({
            "X-Webhook-Timestamp": signed_at, "X-Webhook-Request-Id": str(uuid4()),
            "X-Webhook-Signature-256": "sha256=" + hmac.digest(
                key, signed_at.encode() + b"." + body, "sha256",
            ).hex(),
        })
    with httpx.Client(base_url="http://127.0.0.1:8071", trust_env=False, timeout=5) as http:
        for _ in range(2 if replay else 1):
            http.post(f"/api/v1/whatsapp{path}", content=body, headers=headers).raise_for_status()
        if replay and provider == "gowa":
            headers["X-Webhook-Request-Id"] = str(uuid4())
            http.post(f"/api/v1/whatsapp{path}", content=body, headers=headers).raise_for_status()
    with sessions() as db:
        message = db.scalars(select(Message).where(
            Message.user_id == owner_id, Message.content == content, Message.direction == "inbound",
        )).one()
        deliveries = db.scalars(select(PushDelivery).where(
            PushDelivery.user_id == owner_id, PushDelivery.source_id == message.id,
        )).all()
        print(f"{provider.upper()}: one stored message, conversation {message.conversation_id}, "
              f"{len(deliveries)} device delivery row(s).")


def meta_conversation(db: Session, owner_id: UUID) -> Conversation:
    return db.scalars(select(Conversation).join(
        WhatsAppAccount, WhatsAppAccount.id == Conversation.whatsapp_account_id,
    ).join(Contact, Contact.id == Conversation.contact_id).where(
        Conversation.user_id == owner_id, WhatsAppAccount.phone_number_id == "127101",
        Contact.whatsapp_id == CUSTOMER,
    )).one()


def add_message(db: Session, conversation: Conversation, *, body: str | None) -> Message:
    timestamp = datetime.now(UTC)
    conversation.last_message_at = timestamp
    conversation.unread_count += 1
    message = Message(
        id=uuid4(), user_id=conversation.user_id, conversation_id=conversation.id,
        content=body, message_type="audio" if body is None else "text", direction="inbound",
        status="received", message_timestamp=timestamp,
    )
    db.add(message)
    db.flush()
    return message


def add_voice(sessions: sessionmaker[Session], owner_id: UUID) -> None:
    settings = MediaSettings()
    storage = MediaStorage(settings.directory)
    storage.require_private_root()
    attachment_id = uuid4()
    path = storage.path(attachment_id)
    wave = subprocess.run(
        ["espeak-ng", "-v", "en", "--stdout", VOICE_TEXT],
        stdout=subprocess.PIPE, check=True, timeout=15,
    ).stdout
    with storage.temporary() as temporary:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "wav", "-i", "pipe:0", "-c:a", "libopus",
             "-application", "voip", "-f", "ogg", str(temporary)],
            input=wave, check=True, timeout=15,
        )
        with sessions.begin() as db:
            conversation = meta_conversation(db, owner_id)
            thread = conversation.id
            message = add_message(db, conversation, body=None)
            db.add(MessageAttachment(
                id=attachment_id, user_id=owner_id, message_id=message.id, media_type="audio",
                mime_type="audio/ogg", filename="phone-fixture.ogg", file_size=temporary.stat().st_size,
                storage_path=attachment_id.hex,
            ))
            db.flush()
            db.add(MessageTranscription(
                user_id=owner_id, message_id=message.id, attachment_id=attachment_id,
                transcription_text=VOICE_TEXT, detected_language="en", model_name="synthetic-fixture",
                status="completed", available_at=null(),
            ))
            temporary.rename(path)
    print(f"Opus voice note and predefined transcript added to conversation {thread}.")


def add_callback(sessions: sessionmaker[Session], owner_id: UUID, *, after: int) -> None:
    with sessions.begin() as db:
        conversation = meta_conversation(db, owner_id)
        thread = conversation.id
        message = add_message(db, conversation, body="Vous pouvez m'appeler.")
        message_id = message.id
    source = Evidence(
        source_message_id=str(message_id), source_part="text", revision=1,
        speaker="customer", text="Vous pouvez m'appeler.",
    )
    store = PersistentConversationAnalysis(sessions, user_id=owner_id, conversation_id=thread)
    result = store.submit(
        source, encode(source, event("contact_directive", {"action": "call", "allowed": True})),
        message_id=message_id,
    )
    if result.issues:
        raise RuntimeError("Synthetic permission was rejected by the existing evidence validator.")
    fiche = read_fiche(sessions, user_id=owner_id, conversation_id=thread)
    due = datetime.now(UTC) + timedelta(seconds=after)
    saved = save_sales_entry(
        sessions, user_id=owner_id, conversation_id=thread,
        request=SaveSalesEntry(expected_revision=fiche.revision, entry=Task(
            kind="task", action="callback", status="scheduled", title="Rappel téléphone de test",
            due_at=due,
        )),
    )
    print(f"Callback {saved.id} due at {due:%H:%M:%S} UTC for conversation {thread}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("meta", "gowa", "voice", "callback", "status"))
    parser.add_argument("--replay", action="store_true", help="Replay the same provider event.")
    parser.add_argument("--after", type=int, choices=range(5, 301), default=20, metavar="SECONDS")
    args = parser.parse_args()
    settings = DatabaseSettings()
    if (settings.host, settings.port, settings.name) != ("127.0.0.1", 55471, "bi3li_push_acceptance"):
        parser.error("Run only inside the dedicated 12.7.1 staging environment.")
    sessions = get_session_factory()
    with sessions() as db:
        if db.scalar(text("SHOW data_directory")) != str(ENV_FILE.parents[1] / "postgres"):
            parser.error("Refusing to access a database outside the staging directory.")
        owner_id = db.scalar(select(User.id).where(User.email == OWNER_EMAIL))
        if owner_id is None:
            parser.error("The staging owner has not been created.")
        if args.action == "status":
            devices = db.scalar(select(func.count()).select_from(PushSubscription).where(
                PushSubscription.user_id == owner_id,
            ))
            print(f"Account A: {devices} registered device(s).")
            return
    if args.action in {"meta", "gowa"}:
        replay_provider(sessions, owner_id, args.action, replay=args.replay)
    elif args.action == "voice":
        add_voice(sessions, owner_id)
    else:
        add_callback(sessions, owner_id, after=args.after)


if __name__ == "__main__":
    main()
