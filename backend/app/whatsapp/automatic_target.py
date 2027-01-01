from dataclasses import dataclass
from re import fullmatch
from uuid import UUID

from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contacts.models import Contact
from app.core.config import WhatsAppSettings
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.models import GoWAAlias, WhatsAppAccount


@dataclass(frozen=True)
class GoWAAutomaticTarget:
    account_id: UUID
    slot: str
    jid: str
    automatic_recipient: str | None

    @property
    def production(self) -> bool:
        return self.automatic_recipient is None


type AutomaticSettings = WhatsAppSettings | GoWAAutomaticTarget


def gowa_automatic_target(
    account: WhatsAppAccount, settings: GoWASettings | None = None, *, production: bool = False,
) -> GoWAAutomaticTarget | None:
    if account.provider != "gowa" or not account.is_active or not account.gowa_jid:
        return None
    try:
        settings = settings if settings is not None else GoWASettings()
    except (SettingsError, ValidationError):
        return None
    if not (settings.enabled and settings.outbound_enabled and settings.automatic_enabled):
        return None
    slot = account.phone_number_id.removeprefix("gowa:")
    device = settings.devices.get(slot)
    if device is None:
        return None
    if production:
        if device.production_credentials() is None or not settings.base_url.startswith("https://"):
            return None
        if account.gowa_jid != f"{account.phone_number}@s.whatsapp.net":
            return None
        return GoWAAutomaticTarget(account.id, slot, account.gowa_jid, None)
    if not device.automatic_recipient:
        return None
    return GoWAAutomaticTarget(account.id, slot, account.gowa_jid, device.automatic_recipient)


def production_recipient(db: Session, account: WhatsAppAccount, contact: Contact) -> str | None:
    """Only send to a phone identity observed on this account by signed GoWA intake."""
    phone = contact.phone_number
    if (contact.user_id != account.user_id or contact.auto_send_withdrawn_at is not None
            or not fullmatch(r"[1-9][0-9]{1,14}", phone) or phone == account.phone_number):
        return None
    confirmed = db.scalar(select(GoWAAlias.identity).where(
        GoWAAlias.user_id == account.user_id,
        GoWAAlias.account_id == account.id,
        GoWAAlias.contact_id == contact.id,
        GoWAAlias.identity == phone,
    ))
    return phone if confirmed is not None else None
