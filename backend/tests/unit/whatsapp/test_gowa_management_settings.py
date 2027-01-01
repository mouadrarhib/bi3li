import pytest
from pydantic import ValidationError

from app.whatsapp.gowa_config import PRIVATE_MANAGEMENT_ORIGIN, GoWASettings


def test_internal_http_is_available_for_management_only():
    settings = GoWASettings(
        _env_file=None,
        base_url=PRIVATE_MANAGEMENT_ORIGIN,
        private_management_http=True,
        management_enabled=True,
    )
    assert settings.base_url == PRIVATE_MANAGEMENT_ORIGIN


@pytest.mark.parametrize(
    "overrides",
    [
        {"enabled": True},
        {"outbound_enabled": True},
        {"automatic_enabled": True},
        {"private_management_http": False},
        {"management_enabled": False},
        {"base_url": "http://other.internal:3000"},
        {"base_url": "http://bi3li-gowa.internal:30126"},
    ],
)
def test_internal_http_refuses_other_origins_or_provider_activation(overrides):
    settings = {
        "base_url": PRIVATE_MANAGEMENT_ORIGIN,
        "private_management_http": True,
        "management_enabled": True,
    } | overrides
    with pytest.raises(ValidationError):
        GoWASettings(_env_file=None, **settings)
