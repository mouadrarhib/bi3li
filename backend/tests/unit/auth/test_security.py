import pytest

from app.auth.security import hash_password, verify_password


@pytest.mark.parametrize("password", ["a test-only passphrase", "une phrase différente 🐈"])
def test_hash_password_uses_argon2id_and_verifies(password: str) -> None:
    hashed_password = hash_password(password)

    assert hashed_password.startswith("$argon2id$")
    assert password not in hashed_password
    assert verify_password(password, hashed_password)
    assert not verify_password("wrong test password", hashed_password)


@pytest.mark.parametrize("invalid_hash", ["invalid", "$argon2id$invalid"])
def test_verify_password_rejects_invalid_hash(invalid_hash: str) -> None:
    assert not verify_password("a test-only passphrase", invalid_hash)
