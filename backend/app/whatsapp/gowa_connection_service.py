from base64 import b64encode
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.auth.models import User, UserSession
from app.reply_suggestions.automatic_queries import set_enabled
from app.whatsapp.client import WhatsAppAPIError
from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError, GoWAStatus
from app.whatsapp.gowa_connection_schemas import (
    ConnectionAction,
    GoWAConnectionResult,
    GoWAPairingQR,
)
from app.whatsapp.models import WhatsAppAccount


class GoWAConnectionConflict(Exception):
    pass


def connection_state(account: WhatsAppAccount, status: GoWAStatus) -> GoWAConnectionResult:
    if status.jid and status.jid != account.gowa_jid:
        return GoWAConnectionResult(state="mismatch")
    if not status.jid:
        # GoWA v10.11.1 reports both flags false when there is no saved identity.
        if status.is_connected or status.is_logged_in:
            return GoWAConnectionResult(state="unavailable")
        return GoWAConnectionResult(state="qr_required")
    if status.is_connected and status.is_logged_in:
        if account.is_active:
            return GoWAConnectionResult(state="connected", connected_number=account.phone_number)
        return GoWAConnectionResult(state="verification_required")
    if status.is_connected:
        return GoWAConnectionResult(state="reconnecting")
    return GoWAConnectionResult(state="disconnected", can_reconnect=account.is_active)


def _unbind(db: Session, account: WhatsAppAccount, owner: User) -> None:
    account.is_active = False
    account.gowa_pairing_session_id = None
    account.gowa_pairing_expires_at = None
    if owner.auto_send_gowa_account_id == account.id:
        set_enabled(db, owner.id, None)
    db.flush()


def _verify_pairing(
    account: WhatsAppAccount, session: UserSession, current: GoWAConnectionResult
) -> GoWAConnectionResult:
    if current.state == "connected":
        return current
    expiry = account.gowa_pairing_expires_at
    if (
        account.gowa_pairing_session_id != session.id
        or expiry is None
        or datetime.now(UTC) >= expiry
    ):
        raise GoWAConnectionConflict
    if current.state == "verification_required":
        account.is_active = True
        account.gowa_pairing_session_id = None
        account.gowa_pairing_expires_at = None
        return GoWAConnectionResult(state="connected", connected_number=account.phone_number)
    return current


def change_connection(
    db: Session,
    client: GoWAClient,
    account: WhatsAppAccount,
    owner: User,
    session: UserSession,
    action: ConnectionAction,
    *,
    confirm: bool,
    mfa_deadline: datetime,
) -> GoWAConnectionResult:
    # Caller locks the owner/session and account in one transaction. A QR or
    # logout failure can be ambiguous; commit the inactive binding in that case.
    try:
        status = client.status()
        current = connection_state(account, status)
        if current.state in {"mismatch", "unavailable"}:
            return current
        now = datetime.now(UTC)
        if now >= mfa_deadline:
            raise GoWAConnectionConflict
        if action == "verify":
            return _verify_pairing(account, session, current)
        if action == "disconnect":
            if not confirm or not status.jid:
                raise GoWAConnectionConflict
            _unbind(db, account, owner)
            client.disconnect()
            return connection_state(account, client.status())
        if action == "reconnect":
            if current.state != "disconnected" or not account.is_active:
                return current
            client.reconnect()
            observed = connection_state(account, client.status())
            if observed.state == "disconnected":
                return GoWAConnectionResult(state="reconnecting")
            return observed
        if current.state != "qr_required":
            return current
        if account.gowa_pairing_expires_at and account.gowa_pairing_expires_at > now:
            raise GoWAConnectionConflict
        _unbind(db, account, owner)
        # Even an ambiguous provider response must not grant pairing authority.
        # GoWA's detached login window can last up to three minutes.
        account.gowa_pairing_expires_at = now + timedelta(minutes=3)
        image, duration = client.pairing_image()
        expires_at = min(now + timedelta(seconds=duration), mfa_deadline, session.expires_at)
        if expires_at <= datetime.now(UTC):
            raise GoWAConnectionError
        account.gowa_pairing_session_id = session.id
        account.gowa_pairing_expires_at = expires_at
        return GoWAConnectionResult(
            state="qr_required",
            qr=GoWAPairingQR(png=b64encode(image).decode("ascii"), expires_at=expires_at),
        )
    except (GoWAConnectionError, WhatsAppAPIError):
        return GoWAConnectionResult(state="unavailable")
