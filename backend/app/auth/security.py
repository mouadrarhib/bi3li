from base64 import b32encode, b64encode
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from re import fullmatch
from secrets import token_bytes, token_urlsafe
from typing import TypeGuard

import pyotp
import qrcode
from cryptography.fernet import Fernet
from pwdlib import PasswordHash
from pwdlib.exceptions import HashVerificationError, UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher

password_hasher = PasswordHash((Argon2Hasher(),))


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    try:
        return password_hasher.verify(password, hashed_password)
    except (HashVerificationError, UnknownHashError):
        return False


# Perform Argon2 verification even when the email has no matching account.
DUMMY_PASSWORD_HASH = hash_password(token_urlsafe(32))


def generate_challenge_token() -> str:
    return token_urlsafe(32)


def hash_challenge_token(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def is_auth_token(token: str | None) -> TypeGuard[str]:
    return token is not None and fullmatch(r"[A-Za-z0-9_-]{43}", token) is not None


def generate_session_token() -> str:
    return token_urlsafe(32)


def hash_session_token(token: str) -> str:
    return sha256(b"session:" + token.encode("ascii")).hexdigest()


def generate_trusted_browser_token() -> str:
    return token_urlsafe(32)


def hash_trusted_browser_token(token: str) -> str:
    return sha256(b"trusted-browser:" + token.encode("ascii")).hexdigest()


def generate_recovery_codes() -> list[str]:
    codes: dict[str, None] = {}
    while len(codes) < 6:
        value = b32encode(token_bytes(10)).decode("ascii")
        code = "-".join(value[index:index + 4] for index in range(0, len(value), 4))
        codes[code] = None
    return list(codes)


def hash_recovery_code(code: str) -> str:
    # Each code has 80 bits of randomness; a SHA-256 digest avoids storing plaintext.
    return sha256(b"mfa-recovery:" + code.encode("ascii")).hexdigest()


def generate_totp_secret() -> str:
    return pyotp.random_base32()


def encrypt_totp_secret(secret: str, cipher: Fernet) -> str:
    return cipher.encrypt(secret.encode("ascii")).decode("ascii")


def decrypt_totp_secret(encrypted_secret: str, cipher: Fernet) -> str:
    return cipher.decrypt(encrypted_secret.encode("ascii")).decode("ascii")


def create_totp_qr_code(secret: str, email: str) -> str:
    uri = pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Bi3Li")
    with BytesIO() as png:
        qrcode.make(uri).save(png, format="PNG")
        return b64encode(png.getvalue()).decode("ascii")


def verify_totp_time_step(secret: str, code: str, now: datetime) -> int | None:
    totp = pyotp.TOTP(secret)
    return totp.timecode(now) if totp.verify(code, for_time=now) else None
