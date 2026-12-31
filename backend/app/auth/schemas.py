from re import fullmatch
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StrictBool,
    StringConstraints,
    field_validator,
)


def normalize_email(email: str) -> str:
    email = email.lower()
    if len(email) > 254:
        raise ValueError("Email must be at most 254 characters.")
    return email


NormalizedEmail = Annotated[EmailStr, AfterValidator(normalize_email)]


def validate_password_encoding(password: SecretStr) -> SecretStr:
    try:
        password.get_secret_value().encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Password must be valid UTF-8.") from None
    return password


UTF8Password = Annotated[SecretStr, AfterValidator(validate_password_encoding)]


class AdminCredentials(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    full_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    email: NormalizedEmail
    password: Annotated[UTF8Password, Field(min_length=15, max_length=128)]

    @field_validator("password")
    @classmethod
    def reject_blank_password(cls, password: SecretStr) -> SecretStr:
        if not password.get_secret_value().strip():
            raise ValueError("Password cannot be blank.")
        return password


class LoginCredentials(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    email: NormalizedEmail
    password: Annotated[UTF8Password, Field(max_length=128)]


LoginStatus = Literal["mfa_setup_required", "mfa_required"]


class LoginResponse(BaseModel):
    status: LoginStatus | Literal["authenticated"]


class MFASetupResponse(BaseModel):
    qr_code_base64: str = Field(repr=False)


class RecoveryCodeRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    code: Annotated[SecretStr, Field(min_length=19, max_length=19)]

    @field_validator("code")
    @classmethod
    def validate_code(cls, code: SecretStr) -> SecretStr:
        value = code.get_secret_value()
        if not fullmatch(r"[A-Za-z2-7]{4}(?:-[A-Za-z2-7]{4}){3}", value):
            raise ValueError("Invalid recovery code format.")
        return SecretStr(value.upper())


class RecoveryChallengeResponse(BaseModel):
    status: Literal["mfa_setup_required"] = "mfa_setup_required"


class RecoveryCodesResponse(BaseModel):
    recovery_codes: list[str] = Field(repr=False)


class MFAVerifyRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    code: Annotated[SecretStr, Field(min_length=6, max_length=6)]
    remember_browser: StrictBool = False

    @field_validator("code")
    @classmethod
    def validate_code(cls, code: SecretStr) -> SecretStr:
        digits = code.get_secret_value()
        if not digits.isascii() or not digits.isdecimal():
            raise ValueError("Code must contain six ASCII digits.")
        return code


class MFAVerifyResponse(BaseModel):
    status: Literal["authenticated"] = "authenticated"
    recovery_codes: list[str] | None = Field(default=None, repr=False)


class LogoutRequest(BaseModel):
    forget_browser: StrictBool = False


class UserProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    full_name: str
    is_admin: bool = False
