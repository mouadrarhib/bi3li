from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.auth.dependencies import get_auth_settings
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError
from app.core.config import AuthSettings
from app.customer_intelligence.provider import ExtractionError
from app.customer_intelligence.router import get_deepseek
from app.db.session import get_db, get_session_factory
from app.main import app
from app.resource_recommendations.queries import MessageUnavailable
from app.resource_recommendations.schemas import (
    RecommendationFeedbackSummary,
    ResourceRecommendation,
)
from app.whatsapp.media_dependencies import get_media_storage

AUTH = {"Origin": "http://localhost:5173", "Cookie": "bi3li_session=valid"}
pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]


@pytest.fixture
async def endpoint():
    user = UserProfile(id=uuid4(), email="owner@example.com", full_name="Owner")
    conversation_id, message_id = uuid4(), uuid4()
    url = f"/api/v1/conversations/{conversation_id}/messages/{message_id}/resource-recommendations"
    db, sessions, provider, storage = (Mock() for _ in range(4))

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
            },
        ),
        patch("app.auth.dependencies.authenticate_session", side_effect=authenticate),
        patch("app.resource_recommendations.router.recommend_resources") as recommend,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield (
                client,
                url,
                recommend,
                (sessions, provider, storage),
                {
                    "user_id": user.id,
                    "conversation_id": conversation_id,
                    "message_id": message_id,
                },
            )


@pytest.mark.parametrize(
    ("error", "status"), [(LookupError, 404), (MessageUnavailable, 409), (ExtractionError, 502)]
)
async def test_public_errors_are_safe(endpoint, error, status):
    client, url, recommend, _, _ = endpoint
    recommend.side_effect = error("private input")
    response = await client.post(url, headers=AUTH)
    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    assert "private input" not in response.text


@pytest.mark.parametrize(
    ("headers", "status"),
    [({"Origin": AUTH["Origin"]}, 401), (AUTH | {"Origin": "https://untrusted.example"}, 403)],
)
async def test_requires_auth_and_trusted_origin(endpoint, headers, status):
    client, url, recommend, _, _ = endpoint
    assert (await client.post(url, headers=headers)).status_code == status
    recommend.assert_not_called()


async def test_authenticated_endpoint_returns_only_the_contract(endpoint):
    client, url, recommend, args, kwargs = endpoint
    result = ResourceRecommendation(
        intent="other",
        vehicle_id=None,
        recommended_resource_ids=[],
        human_assistance_required=False,
    )
    recommend.return_value = result

    response = await client.post(url, headers=AUTH)

    assert response.status_code == 200
    assert response.json() == result.model_dump(mode="json")
    assert response.headers["Cache-Control"] == "no-store"
    assert "X-Recommendation-Id" not in response.headers
    recommend.assert_called_once_with(*args, **kwargs, on_demand=True)


@pytest.mark.parametrize("tracking_error", [False, True])
async def test_tracking_header_does_not_change_the_json_or_block_suggestions(
    endpoint, tracking_error
):
    client, url, recommend, args, kwargs = endpoint
    review_id, resource_id = uuid4(), uuid4()
    result = ResourceRecommendation(
        intent="resource_request",
        vehicle_id=None,
        recommended_resource_ids=[resource_id],
        human_assistance_required=False,
    )
    recommend.return_value = result
    with patch(
        "app.resource_recommendations.router.track_suggestions",
        return_value=review_id,
        side_effect=SQLAlchemyError if tracking_error else None,
    ) as track:
        response = await client.post(url, headers=AUTH)
    assert response.status_code == 200
    assert response.json() == result.model_dump(mode="json")
    assert response.headers.get("X-Recommendation-Id") == (
        None if tracking_error else str(review_id)
    )
    track.assert_called_once_with(args[0], **kwargs, resource_ids=[resource_id])


async def test_feedback_routes_require_auth_and_trusted_origin(endpoint):
    client, _, _, _, _ = endpoint
    path = "/api/v1/conversations/recommendation-feedback"
    assert (await client.get(f"{path}/summary")).status_code == 401
    response = await client.post(
        f"{path}/{uuid4()}",
        headers=AUTH | {"Origin": "https://untrusted.example"},
        json={"action": "dismiss"},
    )
    assert response.status_code == 403


async def test_sends_feedback_only_to_the_authenticated_owners_review(endpoint):
    client, _, _, args, kwargs = endpoint
    path = "/api/v1/conversations/recommendation-feedback"
    review = uuid4()
    with patch("app.resource_recommendations.router.record_feedback") as record:
        response = await client.post(f"{path}/{review}", headers=AUTH, json={"action": "dismiss"})
        assert response.status_code == 204
        assert response.headers["Cache-Control"] == "no-store"
        assert record.call_args.args[:3] == (args[0], kwargs["user_id"], review)
        record.side_effect = LookupError
        assert (
            await client.post(f"{path}/{review}", headers=AUTH, json={"action": "dismiss"})
        ).status_code == 404


async def test_feedback_summary_uses_only_authenticated_owner(endpoint):
    client, _, _, args, kwargs = endpoint
    summary = RecommendationFeedbackSummary(
        accepted=1, dismissed=0, replaced=1, acceptance_rate=0.5, corrections=[]
    )
    with patch(
        "app.resource_recommendations.router.summarize_feedback", return_value=summary
    ) as load:
        response = await client.get(
            "/api/v1/conversations/recommendation-feedback/summary", headers=AUTH
        )
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == summary.model_dump(mode="json")
    load.assert_called_once_with(args[0], kwargs["user_id"])
