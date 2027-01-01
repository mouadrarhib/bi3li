from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool

ConnectionState = Literal[
    "connected",
    "reconnecting",
    "disconnected",
    "qr_required",
    "verification_required",
    "mismatch",
    "unavailable",
]
ConnectionAction = Literal["reconnect", "pair", "verify", "disconnect"]


class GoWAConnectionAccount(BaseModel):
    id: UUID
    number: str
    manageable: bool


class GoWAConnectionStatus(BaseModel):
    state: ConnectionState
    connected_number: str | None = None
    can_reconnect: bool = False


class GoWAConnectionChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: StrictBool = False


class GoWAPairingQR(BaseModel):
    png: str
    expires_at: datetime


class GoWAConnectionResult(GoWAConnectionStatus):
    qr: GoWAPairingQR | None = None


class GoWAConnectionSetup(BaseModel):
    enabled: bool
    number: str | None = None


class GoWAConnectionSetupResult(BaseModel):
    account: GoWAConnectionAccount
    connection: GoWAConnectionResult
