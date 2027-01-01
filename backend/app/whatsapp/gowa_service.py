from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.queries import get_user_by_email
from app.contacts.models import Contact
from app.contacts.queries import upsert_whatsapp_contact
from app.conversations.models import Message, MessageAttachment
from app.conversations.queries import (
    find_reply_target,
    get_or_create_conversation,
    get_outgoing_target,
    insert_provider_message,
    link_waiting_replies,
    lock_inbound_version,
    record_outgoing_activity,
)
from app.conversations.service import apply_delivery_status
from app.customer_data.queries import (
    delivery_fingerprint,
    erased_delivery_fingerprints,
    gowa_erasure_reference,
)
from app.realtime.schemas import (
    ConversationEvent,
    ConversationEventData,
    MessageEvent,
    MessageEventData,
)
from app.realtime.service import EventBatch, event_transaction
from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError, provider_message_id
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.gowa_queries import (
    contacts_for_aliases,
    gowa_account,
    known_aliases,
    prune_event_tracking,
    reserve_delivery,
    save_aliases,
    stage_receipt,
    take_receipts,
)
from app.whatsapp.gowa_schemas import (
    GoWAEvent,
    GoWAPayload,
    GoWAReconcileResult,
    chat_identity,
    personal_jid,
    valid_event_time,
)
from app.whatsapp.media import FORMATS, mime_base, safe_filename
from app.whatsapp.models import GoWADelivery, WhatsAppAccount
from app.whatsapp.queries import get_whatsapp_account
from app.whatsapp.schemas import (
    InboundMedia,
    NormalizedInbound,
    ReplyContext,
    WebhookStatus,
    WebhookText,
)
from app.whatsapp.service import (
    DuplicateIncomingMessage,
    WhatsAppAssociationError,
    is_late_webhook,
    persist_incoming_message,
)


class GoWABindingError(Exception):
    pass


class GoWAReplayConflict(Exception):
    pass


@dataclass(frozen=True)
class ContactAliases:
    primary: str
    aliases: set[str]


def _contact_jid(contact: Contact) -> str:
    return personal_jid(contact.phone_number or contact.whatsapp_id.rsplit(":", 1)[-1])


def find_gowa_binding(
    db: Session, *, user_id: UUID, slot: str, number: str
) -> WhatsAppAccount | None:
    matches = list(db.scalars(
        select(WhatsAppAccount)
        .where(
            (WhatsAppAccount.phone_number_id == f"gowa:{slot}")
            | (WhatsAppAccount.phone_number == number)
        )
        .order_by(WhatsAppAccount.id)
        .with_for_update()
    ))
    if not matches:
        return None
    account = matches[0]
    if (
        len(matches) != 1
        or account.user_id != user_id
        or account.gowa_jid != personal_jid(number)
        or account.phone_number_id != f"gowa:{slot}"
    ):
        raise WhatsAppAssociationError("The GoWA slot or phone already has a binding.")
    return account


def new_gowa_binding(*, user_id: UUID, slot: str, number: str, active: bool) -> WhatsAppAccount:
    return WhatsAppAccount(
        user_id=user_id,
        phone_number=number,
        phone_number_id=f"gowa:{slot}",
        waba_id="",
        provider="gowa",
        gowa_jid=personal_jid(number),
        is_active=active,
        display_name="GoWA (experimental)",
    )


def associate_gowa(
    db: Session, settings: GoWASettings, *, slot: str, email: str, number: str,
    reserve: bool = False,
) -> None:
    device = settings.devices.get(slot)
    if device is None or not (
        settings.management_enabled and device.manage_session if reserve
        else settings.enabled or settings.management_enabled
    ):
        raise WhatsAppAssociationError("GoWA or the device is not configured.")
    binding = personal_jid(number)
    with db.begin():
        user = get_user_by_email(db, email)
        if user is None or not user.is_active:
            raise WhatsAppAssociationError("No active user was found for that email.")
        existing = find_gowa_binding(db, user_id=user.id, slot=slot, number=number)
        if not reserve:
            if (
                existing and existing.gowa_pairing_expires_at
                and existing.gowa_pairing_expires_at > datetime.now(UTC)
            ):
                raise WhatsAppAssociationError("Wait for the current pairing window to end.")
            with GoWAClient(settings.base_url, slot, device, jid=binding) as client:
                client.connected_status()
        if existing is not None:
            if not reserve:
                existing.is_active = True
                existing.gowa_pairing_session_id = None
                existing.gowa_pairing_expires_at = None
            return
        db.add(new_gowa_binding(user_id=user.id, slot=slot, number=number, active=not reserve))


def _event_aliases(payload: GoWAPayload, account: WhatsAppAccount) -> ContactAliases | None:
    primary = chat_identity(payload.chat_id)
    if primary is None or primary == account.phone_number:
        return None
    aliases = {primary}
    secondary = chat_identity(payload.chat_lid)
    if secondary is not None and secondary.endswith("@lid"):
        aliases.add(secondary)
    sender = chat_identity(payload.sender)
    if payload.is_from_me is False or payload.receipt_type is not None:
        # Only one-to-one events. Do not attach an own-account read or an
        # unrelated participant receipt to another person's conversation.
        if sender is None or sender == account.phone_number:
            return None
        sender_lid = chat_identity(payload.from_lid)
        if sender not in aliases and sender_lid not in aliases:
            return None
        aliases.add(sender)
        if sender_lid is not None and sender_lid.endswith("@lid"):
            aliases.add(sender_lid)
    if len([identity for identity in aliases if identity.isdecimal()]) > 1:
        return None
    return ContactAliases(primary, aliases)


def _contact(
    db: Session,
    account: WhatsAppAccount,
    identities: ContactAliases,
    name: str | None,
    *,
    create: bool,
) -> Contact | None:
    known = contacts_for_aliases(db, account, identities.aliases)
    # Never merge two existing threads solely because the provider sends a
    # new alias. Keep the original route until an operator resolves a conflict.
    if len(known) > 1:
        raise GoWABindingError
    if known:
        contact = known[0]
    elif not create:
        return None
    else:
        phone = next((alias for alias in identities.aliases if alias.isdecimal()), "")
        identity = phone or f"gowa:{account.id}:{identities.primary}"
        contact_id = upsert_whatsapp_contact(
            db,
            user_id=account.user_id,
            whatsapp_id=identity,
            profile_name=name,
            phone_number=phone,
        )
        contact = db.get(Contact, contact_id)
        assert contact is not None
    phone = next((alias for alias in identities.aliases if alias.isdecimal()), None)
    if phone is not None and contact.phone_number.isdecimal() and contact.phone_number != phone:
        raise GoWABindingError
    if phone is not None:
        contact.phone_number = phone
    elif not contact.phone_number.isdecimal():
        contact.phone_number = ""
    if name:
        contact.profile_name = name
    save_aliases(db, account=account, contact_id=contact.id, aliases=identities.aliases)
    return contact


def _delivery(
    db: Session,
    account: WhatsAppAccount,
    provider_id: str,
    status: str,
    timestamp: datetime,
    events: EventBatch,
) -> None:
    apply_delivery_status(
        db,
        account,
        WebhookStatus.model_construct(
            id=provider_id,
            status=status,
            timestamp=timestamp,
            recipient_id=None,
            biz_opaque_callback_data=None,
            errors=[],
        ),
        events=events,
    )


def _erased(db: Session, account: WhatsAppAccount, provider_ids: set[str]) -> bool:
    return bool(
        erased_delivery_fingerprints(
            db, [delivery_fingerprint(account.id, provider_id) for provider_id in provider_ids]
        )
    )


def _receipt_event(
    db: Session,
    account: WhatsAppAccount,
    event: GoWAEvent,
    identities: ContactAliases,
    events: EventBatch,
) -> None:
    status = event.payload.receipt_type
    if status not in ("delivered", "read"):
        return
    contact = _contact(db, account, identities, None, create=False)
    canonical = contact.whatsapp_id if contact else identities.primary
    for raw in sorted(set(event.payload.ids)):
        scoped = provider_message_id(account.id, canonical, raw)
        if _erased(
            db,
            account,
            {scoped, gowa_erasure_reference(raw)}
            | {provider_message_id(account.id, alias, raw) for alias in identities.aliases},
        ):
            continue
        existing = db.scalar(
            select(Message.id).where(
                Message.user_id == account.user_id,
                Message.whatsapp_message_id == scoped,
                Message.direction == "outbound",
            )
        )
        if existing is None:
            stage_receipt(db, account.id, scoped, status, event.timestamp)
        else:
            _delivery(db, account, scoped, status, event.timestamp, events)


def _media(
    payload: GoWAPayload, kind: str, raw: str
) -> tuple[InboundMedia | None, dict[str, object]]:
    if kind == "text":
        return None, {}
    info = payload.media_info
    mime = mime_base(info.mime_type) if info else ""
    spec = FORMATS.get(mime)
    validated = (
        info is not None
        and spec is not None
        and spec.type == kind
        and info.file_length is not None
        and info.file_length <= spec.limit
        and info.file_sha256
    )
    if not validated:
        return InboundMedia(id=raw, caption=payload.body), {}
    assert info is not None
    return InboundMedia(
        id=raw,
        mime_type=mime,
        filename=safe_filename(info.file_name, mime),
        caption=payload.body,
        sha256=info.file_sha256,
        voice=info.ptt if kind == "audio" else None,
    ), {"size": info.file_length}


def _linked_message(
    db: Session,
    account: WhatsAppAccount,
    contact: Contact,
    event: GoWAEvent,
    *,
    scoped: str,
    kind: str,
    media: InboundMedia | None,
    metadata: dict[str, object],
) -> tuple[UUID, UUID, bool] | None:
    # Match automatic dispatch's contact-before-conversation lock order.
    db.execute(select(Contact.id).where(Contact.id == contact.id).with_for_update())
    conversation, created = get_or_create_conversation(
        db, user_id=account.user_id, account_id=account.id, contact_id=contact.id
    )
    scope = {"user_id": account.user_id, "conversation_id": conversation}
    # Serialize a linked-phone answer with the existing automatic dispatch
    # guard, using the same conversation lock as manual application sends.
    lock_inbound_version(db, **scope)
    reply = event.payload.replied_to_id
    reply_id = None
    if reply and reply != event.payload.id:
        reply_ref = provider_message_id(account.id, contact.whatsapp_id, reply)
        metadata["reply_to_whatsapp_message_id"] = reply_ref
        reply_id = find_reply_target(db, **scope, whatsapp_message_id=reply_ref)
    message_id = insert_provider_message(
        db,
        Message(
            **scope,
            whatsapp_message_id=scoped,
            message_type=kind,
            content=event.payload.body,
            message_timestamp=event.timestamp,
            reply_to_id=reply_id,
            provider_metadata=metadata,
        ),
        direction="outbound",
        status="sent",
    )
    if message_id is None:
        return None
    if media is not None:
        db.add(
            MessageAttachment(
                user_id=account.user_id,
                message_id=message_id,
                media_id=media.id,
                media_type=kind,
                mime_type=media.mime_type,
                filename=media.filename,
                download_after=datetime.now(UTC) if media.sha256 else None,
            )
        )
    link_waiting_replies(db, **scope, message_id=message_id, whatsapp_message_id=scoped)
    record_outgoing_activity(db, **scope, timestamp=event.timestamp)
    return conversation, message_id, created


def _restore_media_metadata(
    db: Session,
    message: Message,
    media: InboundMedia | None,
    metadata: dict[str, object],
    events: EventBatch,
) -> None:
    old = message.provider_metadata or {}
    if media is None or media.sha256 is None or not old.get("history_recovered"):
        return
    attachment = db.scalar(
        select(MessageAttachment)
        .where(
            MessageAttachment.message_id == message.id,
            MessageAttachment.user_id == message.user_id,
            MessageAttachment.media_id == media.id,
            MessageAttachment.storage_path.is_(None),
            MessageAttachment.mime_type.is_(None),
        )
        .with_for_update()
    )
    if attachment is None:
        return
    message.provider_metadata = old | metadata
    attachment.mime_type = media.mime_type
    attachment.filename = media.filename
    attachment.download_after = datetime.now(UTC)
    events.append(
        (
            message.user_id,
            ConversationEvent(
                type="conversation.updated",
                data=ConversationEventData(conversation_id=message.conversation_id),
            ),
        )
    )


def apply_gowa_event(
    db: Session,
    account: WhatsAppAccount,
    event: GoWAEvent,
    events: EventBatch,
    *,
    recovered: bool = False,
    verified_contact: Contact | None = None,
) -> bool:
    payload = event.payload
    identities = (
        ContactAliases(verified_contact.whatsapp_id, {verified_contact.whatsapp_id})
        if verified_contact is not None
        else _event_aliases(payload, account)
    )
    if identities is None:
        return False
    if event.event == "message.ack":
        _receipt_event(db, account, event, identities, events)
        return False
    if (
        event.event != "message"
        or payload.id is None
        or payload.is_from_me is None
        or (payload.media_type is None and payload.body is None)
    ):
        return False
    raw = payload.id
    recovered = recovered or is_late_webhook(event.timestamp)
    possible_ids = {provider_message_id(account.id, alias, raw) for alias in identities.aliases}
    if _erased(db, account, possible_ids | {gowa_erasure_reference(raw)}):
        return False
    contact = verified_contact or _contact(
        db,
        account,
        identities,
        None if payload.is_from_me else payload.sender_display_name,
        create=True,
    )
    assert contact is not None
    scoped = provider_message_id(account.id, contact.whatsapp_id, raw)
    if scoped not in possible_ids and _erased(db, account, {scoped}):
        return False
    kind = payload.media_type or "text"
    media, download_metadata = _media(payload, kind, raw)
    metadata: dict[str, object] = {
        "gowa": {"id": raw, "chat": payload.chat_id, **download_metadata},
    }
    if media is not None and media.sha256:
        metadata["media"] = {"sha256": media.sha256, "voice": media.voice}
    if recovered:
        metadata["history_recovered"] = True
    elif payload.is_from_me:
        metadata["gowa_synced_outbound"] = True
    existing = db.scalar(
        select(Message).where(
            Message.user_id == account.user_id, Message.whatsapp_message_id == scoped
        )
    )
    if existing is not None:
        if (existing.direction == "outbound") == payload.is_from_me:
            _restore_media_metadata(db, existing, media, metadata, events)
            if payload.is_from_me and existing.status == "pending":
                _delivery(db, account, scoped, "sent", event.timestamp, events)
        return False
    if payload.is_from_me:
        stored = _linked_message(
            db,
            account,
            contact,
            event,
            scoped=scoped,
            kind=kind,
            media=media,
            metadata=metadata,
        )
        if stored is None:
            return False
        for status, timestamp in sorted(
            take_receipts(db, account.id, possible_ids | {scoped}),
            key=lambda item: item[1],
        ):
            _delivery(db, account, scoped, status, timestamp, events)
    else:
        context = None
        if payload.replied_to_id:
            context = ReplyContext(
                id=provider_message_id(account.id, contact.whatsapp_id, payload.replied_to_id)
            )
        incoming = NormalizedInbound(
            id=scoped,
            sender=contact.whatsapp_id,
            type=kind,
            timestamp=event.timestamp,
            context=context,
            media=media,
            text=WebhookText(body=payload.body or "") if kind == "text" else None,
        )
        try:
            with db.begin_nested():
                stored = persist_incoming_message(
                    db,
                    account,
                    incoming,
                    None,
                    contact_id=contact.id,
                    recovered=recovered,
                    transport_metadata=metadata,
                )
        except DuplicateIncomingMessage:
            return False
    conversation, message, created = stored
    events.extend(
        [
            (
                account.user_id,
                ConversationEvent(
                    type="conversation.created" if created else "conversation.updated",
                    data=ConversationEventData(conversation_id=conversation),
                ),
            ),
            (
                account.user_id,
                MessageEvent(
                    type="message.sent" if payload.is_from_me else "message.received",
                    data=MessageEventData(
                        conversation_id=conversation,
                        message_id=message,
                        status="sent" if payload.is_from_me else "received",
                    ),
                ),
            ),
        ]
    )
    return True


def receive_event(db: Session, slot: str, event: GoWAEvent, delivery_id: UUID, digest: str) -> None:
    with event_transaction(db) as events:
        account = gowa_account(db, slot=slot, lock=True)
        if account is None or event.device_id != slot or account.gowa_jid != event.device_jid:
            raise GoWABindingError
        if not reserve_delivery(db, account_id=account.id, delivery_id=delivery_id, digest=digest):
            previous = db.get(GoWADelivery, (account.id, delivery_id))
            if previous is None or previous.body_digest != digest:
                raise GoWAReplayConflict
            return
        # Match the incident recovery window and stay inside the erasure
        # suppression horizon even if a delayed provider event is signed today.
        if event.timestamp >= datetime.now(UTC) - timedelta(days=7):
            apply_gowa_event(db, account, event, events)


def _owned_target(
    db: Session, user_id: UUID, conversation_id: UUID
) -> tuple[WhatsAppAccount, Contact]:
    target = get_outgoing_target(db, user_id=user_id, conversation_id=conversation_id)
    if target is None or target[0].provider != "gowa" or not target[0].is_active:
        raise GoWABindingError
    return target


def reconcile(
    db: Session,
    settings: GoWASettings,
    *,
    user_id: UUID,
    since: datetime,
    conversation_id: UUID | None = None,
    account_id: UUID | None = None,
    peer: str | None = None,
) -> GoWAReconcileResult:
    now = datetime.now(UTC)
    # No open-ended imports, periodic scans or automatic dispatch on history.
    if not now - timedelta(days=7) <= since < now:
        raise ValueError("Reconciliation requires a start time in the last seven days.")
    with db.begin():
        if conversation_id is not None:
            account, contact = _owned_target(db, user_id, conversation_id)
            canonical, chat = contact.whatsapp_id, _contact_jid(contact)
        else:
            if account_id is None or peer is None or chat_identity(peer) is None:
                raise GoWABindingError
            account = get_whatsapp_account(db, user_id=user_id, account_id=account_id)
            if account is None or account.provider != "gowa" or not account.is_active:
                raise GoWABindingError
            canonical, chat = None, peer
        slot = account.phone_number_id.removeprefix("gowa:")
        expected_account, expected_jid = account.id, account.gowa_jid
    if not settings.enabled or slot not in settings.devices:
        raise GoWAConnectionError
    with GoWAClient(settings.base_url, slot, settings.devices[slot], jid=expected_jid) as client:
        items, truncated = client.history(chat, since, now)
    applied = 0
    with event_transaction(db, notify_push=False) as events:
        bound = gowa_account(db, slot=slot, user_id=user_id, lock=True)
        if bound is None or bound.id != expected_account or bound.gowa_jid != expected_jid:
            raise GoWABindingError
        contact = None
        accepted_identities = {chat_identity(chat)}
        if conversation_id is not None:
            _, contact = _owned_target(db, user_id, conversation_id)
            if canonical != contact.whatsapp_id or chat != _contact_jid(contact):
                raise GoWABindingError
            accepted_identities.update(
                known_aliases(db, account_id=bound.id, contact_id=contact.id)
            )
        for row in sorted(items, key=lambda item: (item.timestamp, item.id)):
            if (
                not since <= row.timestamp <= now
                or not valid_event_time(row.timestamp, now)
                or chat_identity(row.chat_jid) not in accepted_identities
                or (row.content is not None and "\0" in row.content)
            ):
                continue
            fields = (
                {row.media_type: "historical"}
                if row.media_type in ("audio", "document", "image", "video")
                else {}
            )
            if row.media_type and not fields:
                continue
            fields["from"] = row.chat_jid
            event = GoWAEvent(
                event="message",
                device_id=slot,
                device_jid=expected_jid,
                timestamp=row.timestamp,
                payload=GoWAPayload(
                    id=row.id,
                    chat_id=row.chat_jid,
                    body=row.content,
                    is_from_me=row.is_from_me,
                    **fields,
                ),
            )
            applied += apply_gowa_event(
                db, bound, event, events, recovered=True, verified_contact=contact
            )
        prune_event_tracking(
            db, bound.id, old_delivery=now - timedelta(days=2), old_receipt=now - timedelta(days=7)
        )
    return GoWAReconcileResult(examined=len(items), applied=applied, truncated=truncated)
