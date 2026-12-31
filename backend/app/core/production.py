"""Fail closed on inconsistent Compose configuration without printing inputs."""

from ipaddress import ip_address
from os import environ
from urllib.parse import urlsplit

from cryptography.fernet import Fernet

from app.core.config import (
    ASRSettings,
    AuthSettings,
    DatabaseSettings,
    MediaSettings,
    ProtectionSettings,
    WhatsAppSettings,
)


def main() -> None:
    auth = AuthSettings()
    database = DatabaseSettings()
    media = MediaSettings()
    asr = ASRSettings()
    protection = ProtectionSettings()
    if auth.environment != "production" or auth.mfa_encryption_key is None:
        raise ValueError
    Fernet(auth.mfa_encryption_key.get_secret_value())
    (origin,) = auth.allowed_csrf_origins
    url = urlsplit(origin)
    if (
        url.scheme != "https" or not url.hostname or url.username is not None
        or url.path or url.query or url.fragment or origin != f"https://{url.netloc}"
    ):
        raise ValueError
    if url.port == 0:
        raise ValueError
    ip_address(environ["FORWARDED_ALLOW_IPS"])
    if database.user != "bi3li_app" or not database.password.get_secret_value():
        raise ValueError
    if not media.max_storage_bytes or not protection.expensive_attempts or not asr.concurrency:
        raise ValueError
    if any(environ.get(f"META_{key}") for key in (
        "APP_SECRET", "VERIFY_TOKEN", "ACCESS_TOKEN", "WABA_ID", "PHONE_NUMBER_ID",
        "API_VERSION", "DISPLAY_NUMBER", "AUTHORIZED_RECIPIENT",
    )):
        WhatsAppSettings()
    media.directory.stat()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError):
        raise SystemExit("Invalid Bi3Li production configuration; check secrets, origins and limits.") from None
