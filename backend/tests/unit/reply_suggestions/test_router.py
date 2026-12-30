from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest

from app.auth.dependencies import get_auth_settings
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError
from app.core.config import AuthSettings
from app.customer_intelligence.provider import ExtractionError
from app.customer_intelligence.router import get_deepseek
from app.db.session import get_db, get_session_factory
from app.main import app
from app.reply_suggestions.router import get_reply_guidance
from app.reply_suggestions.schemas import SuggestedReply
from app.resource_recommendations.queries import MessageUnavailable
from app.whatsapp.media_dependencies import get_media_storage

AUTH = {"Origin": "http://localhost:5173", "Cookie": "bi3li_session=valid"}
pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]


@pytest.fixture
async def endpoint():
    user = UserProfile(id=uuid4(), email="owner@example.com", full_name="Owner")
    conversation_id, message_id = uuid4(), uuid4()
    url = f"/api/v1/conversations/{conversation_id}/messages/{message_id}/reply-suggestion"
    db, sessions, provider, storage = (Mock() for _ in range(4))

    def no_guidance():
        return {}

    def authenticate(_db, token, _idle):
        if token != "valid":
            raise InvalidSessionError
        return user

    with (
        patch.dict(
            app.dependency_overrides,
            {
                get_db: lambda: db,
                get_session_factory: lambda: sessions,
                get_deepseek: lambda: provider,
                get_media_storage: lambda: storage,
                get_auth_settings: lambda: AuthSettings(_env_file=None),
                get_reply_guidance: no_guidance,
            },
        ),
        patch("app.auth.dependencies.authenticate_session", side_effect=authenticate),
        patch("app.reply_suggestions.router.suggest_reply") as suggest,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield (
                client,
                url,
                suggest,
                (sessions, provider, storage, {}),
                {
                    "user_id": user.id,
                    "conversation_id": conversation_id,
                    "message_id": message_id,
                },
            )


async def test_reply_endpoint_returns_only_the_contract(endpoint):
    client, url, suggest, args, kwargs = endpoint
    suggest.return_value = SuggestedReply(
        suggested_reply="Bonjour, quel modèle vous intéresse ?",
        supporting_resource_ids=[],
        human_assistance_required=False,
    )

    response = await client.post(url, headers=AUTH)

    assert response.status_code == 200
    assert response.json() == suggest.return_value.model_dump(mode="json")
    assert response.headers["Cache-Control"] == "no-store"
    suggest.assert_called_once_with(*args, **kwargs)


@pytest.mark.parametrize(
    ("headers", "status"),
    [({"Origin": AUTH["Origin"]}, 401), (AUTH | {"Origin": "https://untrusted.example"}, 403)],
)
async def test_reply_endpoint_requires_auth_and_trusted_origin(endpoint, headers, status):
    client, url, suggest, _, _ = endpoint

    response = await client.post(url, headers=headers)

    assert response.status_code == status
    suggest.assert_not_called()


@pytest.mark.parametrize(
    ("error", "status"), [(LookupError, 404), (MessageUnavailable, 409), (ExtractionError, 502)]
)
async def test_reply_endpoint_does_not_expose_private_errors(endpoint, error, status):
    client, url, suggest, _, _ = endpoint
    suggest.side_effect = error("private input")

    response = await client.post(url, headers=AUTH)

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    assert "private input" not in response.text
