import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.customer_intelligence.evidence import InboxSource
from app.customer_intelligence.provider import ExtractionError
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.views import vehicle_context
from app.resource_library.schemas import CatalogVehicle
from evaluation.recommendations import (
    CASES, CLIO, CLIO_PDF, EXPRESS, EXPRESS_PHOTOS, NOT_OFFERED, output, run_case,
)
from tests.unit.customer_intelligence.wire import CAR, car, encode, fact, plan


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_recommendations(case):
    assert run_case(case).model_dump(mode="json") == case.expected


EMPTY_PROPOSAL = {
    "intent": "other",
    "vehicle_id": None,
    "human_assistance_required": False,
    "requested_items": [],
}


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        "{}",
        (
            '{"intent":"other","intent":"resource_request","vehicle_id":null,'
            '"recommended_resource_ids":[],"human_assistance_required":false}'
        ),
        json.dumps(EMPTY_PROPOSAL | {"reply": "Bonjour"}),
        json.dumps(EMPTY_PROPOSAL | {"human_assistance_required": "false"}),
        json.dumps(EMPTY_PROPOSAL | {"vehicle_id": "Clio"}),
        json.dumps(EMPTY_PROPOSAL | {"requested_items": [{}] * 6}),
        json.dumps(EMPTY_PROPOSAL | {"requested_items": "audio"}),
        json.dumps(EMPTY_PROPOSAL | {"intent": "send_whatsapp"}),
        json.dumps({"intent": "other", "vehicle_id": None, "human_assistance_required": False}),
        json.dumps({
            "intent": "other", "vehicle_id": None, "human_assistance_required": False,
            "requested_items": [{
                "vehicle_id": None, "topic": "presentation", "format": "voice",
                "candidate_resource_ids": [],
            }],
        }),
        json.dumps({
            "intent": "other", "vehicle_id": None, "human_assistance_required": False,
            "requested_items": [{
                "vehicle_id": None, "topic": "presentation", "format": "audio",
                "candidate_resource_ids": [str(CLIO_PDF.id)] * 4,
            }],
        }),
        json.dumps({
            "intent": "other", "vehicle_id": None, "human_assistance_required": False,
            "requested_items": [{
                "vehicle_id": None, "topic": "presentation", "format": "audio",
                "candidate_resource_ids": [True],
            }],
        }),
    ],
)
def test_rejects_invalid_json_contract(raw):
    with pytest.raises(ExtractionError, match="Invalid recommendation completion"):
        run_case(CASES[0], raw=raw)


def test_ids_are_verified_against_offered_resources_and_deduplicated():
    case = replace(
        CASES[0],
        proposal=output("resource_request", CLIO, NOT_OFFERED, CLIO_PDF.id, CLIO_PDF.id),
    )
    assert run_case(case).model_dump(mode="json") == output("resource_request", CLIO, CLIO_PDF.id)


def test_guessed_vehicle_cannot_authorize_vehicle_specific_resources():
    case = replace(CASES[0], proposal=output("resource_request", NOT_OFFERED, CLIO_PDF.id))
    assert run_case(case).model_dump(mode="json") == output("resource_request")


def test_archived_vehicle_after_provider_cannot_be_returned():
    case = replace(
        CASES[0],
        proposal=output("resource_request", CLIO, CLIO_PDF.id),
        archived_vehicles=(CLIO,),
    )
    assert run_case(case).model_dump(mode="json") == output("resource_request")


@pytest.mark.parametrize("mention", ["Express", "إكسبريس"])
def test_recommendations_resolve_short_and_arabic_vehicle_mentions(mention):
    case = replace(
        CASES[0],
        text=f"Sift lia tswira dyal {mention}",
        catalog=(EXPRESS_PHOTOS,),
        proposal=output("resource_request", EXPRESS, EXPRESS_PHOTOS.id) | {"vehicle_evidence": mention},
    )
    assert run_case(case).model_dump(mode="json") == output(
        "resource_request", EXPRESS, EXPRESS_PHOTOS.id
    )


def test_recommendations_do_not_choose_between_two_matching_catalog_models():
    case = replace(
        CASES[0],
        text="Sift lia tswira dyal Express",
        catalog=(EXPRESS_PHOTOS,),
        vehicles=(CatalogVehicle(id=uuid4(), make="Example", model="Express Cargo"),),
        proposal=output("resource_request", EXPRESS, EXPRESS_PHOTOS.id) | {"vehicle_evidence": "Express"},
    )
    assert run_case(case).model_dump(mode="json") == output("ambiguous", human=True)


def test_recommendations_can_resolve_active_vehicle_without_a_saved_resource():
    case = replace(
        CASES[0],
        text="Sift lia tswira dyal Express",
        catalog=(),
        vehicles=(CatalogVehicle(id=EXPRESS, make="Renault", model="Express Van"),),
        proposal=output("resource_request", EXPRESS) | {"vehicle_evidence": "Express"},
    )
    assert run_case(case).model_dump(mode="json") == output("resource_request", EXPRESS)


def test_verified_intelligence_only_includes_relevant_facts_through_the_target():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first_id, later_id = uuid4(), uuid4()
    first = Message(
        source_message_id=str(first_id),
        source_part="text",
        revision=1,
        speaker="customer",
        text="Je suis Samira, je cherche une Clio.",
    )
    later = first.model_copy(
        update={"source_message_id": str(later_id), "text": "Une Sandero aussi."}
    )
    greeting_ids = [uuid4() for _ in range(12)]
    analysis = ConversationAnalysis(
        inbox={
            str(first_id): InboxSource(now, first_id),
            **{
                str(mid): InboxSource(now + timedelta(seconds=index + 1), mid)
                for index, mid in enumerate(greeting_ids)
            },
            str(later_id): InboxSource(now + timedelta(minutes=1), later_id),
        }
    )
    assert not analysis.submit(
        first, encode(first, plan(), car(), fact("model", "Clio", CAR))
    ).issues
    for mid in greeting_ids:
        greeting = first.model_copy(update={"source_message_id": str(mid), "text": "Salam, labas?"})
        assert not analysis.submit(greeting, encode(greeting)).issues
    assert not analysis.submit(
        later, encode(later, plan(), car(), fact("model", "Sandero", CAR))
    ).issues

    state = analysis.state_through(now + timedelta(seconds=len(greeting_ids)), greeting_ids[-1])

    assert vehicle_context(state) == {
        "vehicles_of_interest": [{"model": "Clio", "as_of": now.isoformat()}],
        "recent_signal_types": [],
    }
    assert len(analysis.state.vehicles) == 2
