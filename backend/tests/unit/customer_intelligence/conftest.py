import pytest

from app.customer_intelligence.schemas import Message
from tests.unit.customer_intelligence.wire import encode


@pytest.fixture
def customer():
    def make(text, mid="1", **kwargs):
        return Message(
            source_message_id=mid,
            source_part=kwargs.pop("source_part", "text"),
            revision=kwargs.pop("revision", 1),
            speaker=kwargs.pop("speaker", "customer"),
            text=text,
            **kwargs,
        )

    return make


@pytest.fixture
def output():
    return encode
