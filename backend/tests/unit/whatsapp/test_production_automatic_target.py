from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.whatsapp.automatic_target import gowa_automatic_target
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.models import WhatsAppAccount


@pytest.mark.parametrize(("origin", "production_flag", "has_send_key", "active", "allowed"), [
    ("https://gowa.example.test", True, True, True, True),
    ("http://localhost:30126", True, True, True, False),
    ("https://gowa.example.test", False, True, True, False),
    ("https://gowa.example.test", True, False, True, False),
    ("https://gowa.example.test", True, True, False, False),
])
def test_production_target_requires_https_active_binding_explicit_configuration_and_distinct_key(
    origin, production_flag, has_send_key, active, allowed,
):
    settings = GoWASettings(
        _env_file=None, enabled=True, outbound_enabled=True, automatic_enabled=True, base_url=origin,
        devices={"lab": {"api_key": "r" * 32, "webhook_secret": "w" * 32,
                         "production_auto_send": production_flag,
                         "production_send_api_key": "s" * 32 if has_send_key else None}},
    )
    account = WhatsAppAccount(
        id=uuid4(), provider="gowa", phone_number_id="gowa:lab", phone_number="12025550100",
        gowa_jid="12025550100@s.whatsapp.net", is_active=active,
    )

    target = gowa_automatic_target(account, settings, production=True)

    assert (target is not None) is allowed
    assert gowa_automatic_target(account, settings) is None
    if target is not None:
        assert target.production and target.account_id == account.id


def test_production_key_must_be_separate_from_other_device_credentials():
    with pytest.raises(ValidationError, match="separate credentials"):
        GoWASettings(_env_file=None, devices={
            "lab": {"api_key": "r" * 32, "webhook_secret": "w" * 32, "production_send_api_key": "r" * 32},
        })
