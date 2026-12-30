import json
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import httpx
import pytest

from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.state import CustomerState
from app.reply_suggestions.prompts import SUGGEST_REPLY
from app.reply_suggestions.service import suggest_reply
from app.resource_library.models import ResourceItem
from app.resource_library.schemas import CatalogResource
from app.resource_recommendations.queries import CustomerTurn, MessageUnavailable

USER, CONVERSATION, MESSAGE, VEHICLE, GROUP, ITEM = (uuid4() for _ in range(6))
CATALOG = CatalogResource(
    id=GROUP,
    title="Financement Express",
    description="Dossier de financement général",
    vehicle_id=VEHICLE,
    vehicle="Renault Express",
)
APPROVED = ResourceItem(
    id=ITEM, resource_id=GROUP, language="fr", text="Préparez une pièce d’identité."
)
PAST = {
    "earlier_turns": [{"speaker": "inbound", "text": "Je cherche un Express."}],
    "older_anchors": [{"speaker": "inbound", "source": "voice_transcript", "text": "بغيت إكسبريس"}],
    "previously_sent": [{"vehicle": "Renault Express", "resource": "Photos"}],
}
GUIDANCE = {"sales_playbook": "Fixture for sales guidance", "darija_examples": "Fixture for style"}
PATH = "app.reply_suggestions.service"


def proposal(kind, language="fr", *, draft=None, item=None, resources=()):
    return {
        "kind": kind,
        "language": language,
        "draft": draft,
        "approved_text_id": str(item) if item else None,
        "supporting_resource_ids": [str(resource) for resource in resources],
    }


@pytest.fixture
def run():
    def perform(
        output,
        *,
        message="Quelles pièces faut-il préparer ?",
        source="text",
        guidance=None,
        current_text=APPROVED,
        current_catalog=(CATALOG,),
        stale=False,
        quoted_resource=None,
    ):
        db = Mock()
        sessions = MagicMock()
        transaction = sessions.begin.return_value
        transaction.__enter__.return_value = db
        turn = CustomerTurn(MESSAGE, datetime(2026, 1, 1, tzinfo=UTC), None, source, message)
        sent_turn = replace(turn, text="Changed transcript") if stale else turn
        requests = []
        past = PAST.copy()
        expected_message = {"source": source, "text": message}
        if quoted_resource:
            past["previously_sent"] = [quoted_resource, *past["previously_sent"]]
            expected_message["quoted_resources"] = [quoted_resource]

        def complete(request):
            transaction.__exit__.assert_called_once()
            payload = json.loads(request.content)
            requests.append(payload)
            assert payload["messages"][0]["content"] == SUGGEST_REPLY
            assert payload["thinking"] == {"type": "disabled"}
            data = json.loads(payload["messages"][1]["content"])
            assert data["customer_message"] == expected_message
            assert data["older_anchors"] == PAST["older_anchors"]
            assert data["previously_sent"] == past["previously_sent"]
            assert data["verified_intelligence"] == {
                "vehicles_of_interest": [],
                "recent_signal_types": [],
            }
            assert data.get("guidance") == guidance
            assert data["approved_texts"] == [
                {
                    "id": str(ITEM),
                    "resource_id": str(GROUP),
                    "language": "fr",
                    "text": APPROVED.text,
                }
            ]
            raw = json.dumps(output) if isinstance(output, dict) else output
            return httpx.Response(
                200, json={"choices": [{"finish_reason": "stop", "message": {"content": raw}}]}
            )

        with (
            httpx.Client(transport=httpx.MockTransport(complete)) as client,
            patch(f"{PATH}.inbox.customer_turn", side_effect=[turn, sent_turn]) as load,
            patch(f"{PATH}.inbox.conversation_context", return_value=past) as context,
            patch(f"{PATH}.PersistentConversationAnalysis") as intelligence,
            patch(f"{PATH}.ResourceLibrary") as library,
            patch(f"{PATH}.approved_text_items", return_value=[APPROVED]) as approved,
            patch(
                f"{PATH}.lock_shareable_items", return_value=[current_text] if current_text else []
            ) as lock,
        ):
            intelligence.return_value.state_through.return_value = CustomerState()
            library.return_value.recommendation_catalog.side_effect = [
                [CATALOG],
                list(current_catalog),
            ]
            try:
                return suggest_reply(
                    sessions,
                    DeepSeekExtractor(client, model="offline"),
                    Mock(),
                    guidance or {},
                    user_id=USER,
                    conversation_id=CONVERSATION,
                    message_id=MESSAGE,
                )
            finally:
                assert len(requests) == 1
                load.assert_any_call(db, USER, CONVERSATION, MESSAGE)
                context.assert_called_once_with(db, USER, CONVERSATION, turn, customer_burst=())
                intelligence.return_value.state_through.assert_called_once_with(
                    db, turn.timestamp, MESSAGE
                )
                assert approved.call_args.args == (db, USER, {GROUP})
                if lock.called:
                    lock.assert_called_once_with(db, USER, (ITEM,), text=True)
                db.add.assert_not_called()

    return perform


def test_quoted_attachment_is_also_identified_on_the_current_turn(run):
    result = run(
        proposal("follow_up", draft="Voici les vues de l’Express.", resources=[GROUP]),
        message="Vous avez d’autres vues comme sur cette photo ?",
        quoted_resource={
            "vehicle": "Renault Express",
            "resource": "Photo de profil",
            "quoted": True,
        },
    )

    assert result.supporting_resource_ids == [GROUP]


@pytest.mark.parametrize(
    ("kind", "lang", "source", "message", "draft"),
    [
        ("greeting", "darija", "text", "السلام عليكم", "وعليكم السلام، مرحبا!"),
        (
            "qualification",
            "arabizi",
            "text",
            "Kan9elleb 3la tomobil.",
            "Chno howa l-isti3mal dyalk?",
        ),
        (
            "follow_up",
            "fr",
            "text",
            "Je confirme mon intérêt.",
            "Quand souhaitez-vous en discuter ?",
        ),
        (
            "clarification",
            "darija",
            "voice_transcript",
            "بغيت معلومات عليها.",
            "شنو هو الموديل اللي قصدتي؟",
        ),
    ],
)
def test_dialogue_drafts_reuse_context_without_writing(run, kind, lang, source, message, draft):
    result = run(
        proposal(kind, lang, draft=draft), source=source, message=message, guidance=GUIDANCE
    )
    assert result.model_dump() == {
        "suggested_reply": draft,
        "supporting_resource_ids": [],
        "human_assistance_required": False,
    }


def test_factual_reply_uses_the_exact_approved_text_and_its_parent_resource(run):
    result = run(proposal("approved_text", item=ITEM, resources=[GROUP, GROUP]))
    assert result.suggested_reply == APPROVED.text
    assert result.supporting_resource_ids == [GROUP]
    assert not result.human_assistance_required


@pytest.mark.parametrize(
    "case",
    [
        {"output": proposal("approved_text", item=uuid4())},
        {"output": proposal("approved_text", "arabizi", item=ITEM)},
        {"output": proposal("approved_text", item=ITEM), "current_text": None},
        {
            "output": proposal("approved_text", item=ITEM),
            "current_text": ResourceItem(
                id=ITEM, resource_id=GROUP, language="fr", text="Le texte a changé."
            ),
        },
        {"output": proposal("approved_text", item=ITEM), "current_catalog": ()},
        {"output": proposal("follow_up", draft="Je peux vous aider ?", resources=[uuid4()])},
    ],
)
def test_rejects_unknown_foreign_changed_or_wrong_language_support(run, case):
    result = run(**case)
    assert result.suggested_reply is None
    assert result.supporting_resource_ids == []
    assert result.human_assistance_required


@pytest.mark.parametrize(
    "message",
    [
        "Faites-moi un devis personnalisé.",
        "واش تصادق على الكريدي ديالي؟",
        "wach mazal kayna lyoum f stock?",
        "Quel est le prix de cette finition ?",
    ],
)
def test_sensitive_or_unsupported_request_goes_to_salesperson(run, message):
    result = run(proposal("handoff"), message=message)
    assert result.model_dump() == {
        "suggested_reply": None,
        "supporting_resource_ids": [],
        "human_assistance_required": True,
    }


def test_no_reply_respects_contact_refusal_without_creating_a_handoff(run):
    result = run(
        proposal("no_reply", "arabizi"),
        message="Ma b9itch intéressé. Mat3ayetch lia o matsiftch lia messages.",
    )
    assert result.model_dump() == {
        "suggested_reply": None,
        "supporting_resource_ids": [],
        "human_assistance_required": False,
    }


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        "not json",
        json.dumps(proposal("approved_text", item=ITEM, draft="Un prix inventé.")),
        json.dumps(proposal("handoff", draft="Votre crédit est accepté.")),
        json.dumps(proposal("greeting", draft="Bonjour.") | {"unexpected": True}),
        json.dumps(proposal("clarification", draft="   ")),
        json.dumps(proposal("follow_up", draft="x" * 361)),
        json.dumps(proposal("greeting", draft="Bonjour.") | {"language": "en"}),
        json.dumps(proposal("greeting", draft="Bonjour."))[:-1] + ',"kind":"handoff"}',
    ],
)
def test_malformed_or_contradictory_model_output_is_rejected(run, raw):
    with pytest.raises(ExtractionError, match="Invalid reply completion"):
        run(raw)


def test_reply_is_not_returned_after_the_transcript_changes(run):
    with pytest.raises(MessageUnavailable):
        run(proposal("clarification", draft="Quel modèle ?"), source="voice_transcript", stale=True)
