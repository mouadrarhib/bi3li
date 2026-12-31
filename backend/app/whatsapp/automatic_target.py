from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError
from pydantic_settings import SettingsError

from app.core.config import WhatsAppSettings
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.models import WhatsAppAccount


@dataclass(frozen=True)
class GoWAAutomaticTarget:
    account_id: UUID
    slot: str
    jid: str
    automatic_recipient: str


type AutomaticSettings = WhatsAppSettings | GoWAAutomaticTarget


def gowa_automatic_target(
    account: WhatsAppAccount, settings: GoWASettings | None = None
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
    if device is None or not device.automatic_recipient:
        return None
    return GoWAAutomaticTarget(account.id, slot, account.gowa_jid, device.automatic_recipient)
