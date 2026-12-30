import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from app.customer_intelligence.evidence import InboxSource
from app.customer_intelligence.provider import DeepSeekExtractor
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.views import (
    catalog_exclusions_for_message,
    catalog_ids_for_message,
    vehicle_context,
)
from app.resource_library.schemas import CatalogVehicle
from tests.unit.customer_intelligence.wire import CAR, car, encode, event, fact, plan

EXPRESS = CatalogVehicle(id=uuid4(), make="Renault", model="Express Van")
CLIO = CatalogVehicle(id=uuid4(), make="Renault", model="Clio")


def message(text, source_id):
    return Message(
        source_message_id=str(source_id), source_part="text", revision=1, speaker="customer", text=text
    )


@pytest.mark.parametrize("name", ["Express", "إكسبريس"])
def test_extraction_sends_catalog_in_existing_request_and_keeps_literal_model(name):
    turn = message(f"Bghit {name}", uuid4())
    analysis = ConversationAnalysis()
    prepared = replace(analysis.prepare_extraction(turn), vehicle_catalog=(EXPRESS,))

    def respond(request):
        body = json.loads(request.content)
        context = json.loads(body["messages"][1]["content"])
        assert context["vehicle_catalog"] == [EXPRESS.model_dump(mode="json")]
        assert context["new_evidence"]["text"] == turn.text
        assert "catalog_vehicle_id" in body["messages"][0]["content"]
        raw = encode(turn, plan(), car(), fact(
            "model", name, CAR | {"catalog_vehicle_id": str(EXPRESS.id)}, evidence=name,
        ))
        return httpx.Response(200, json={"choices": [
            {"finish_reason": "stop", "message": {"content": raw}}
        ]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        completed = DeepSeekExtractor(client, model="offline", extraction_version=2).complete(prepared)
        receipt = analysis.submit(turn, completed.raw_json, catalog={EXPRESS.id: EXPRESS})

    assert not receipt.issues
    assert receipt.operations[-1].operation.evidence == name
    assert vehicle_context(analysis.state)["vehicles_of_interest"] == [
        {"model": name, "catalog_vehicle_id": str(EXPRESS.id)}
    ]


@pytest.mark.parametrize(
    ("name", "selected", "catalog"),
    [
        ("Express", CLIO, (EXPRESS, CLIO)),
        ("إكسبريس", EXPRESS, (CLIO,)),
        ("Express", EXPRESS, (EXPRESS, CatalogVehicle(
            id=uuid4(), make="Renault", model="Express Cargo"
        ))),
    ],
    ids=["conflicting", "not-owned-or-archived", "ambiguous"],
)
def test_bad_catalog_links_do_not_replace_customer_evidence(name, selected, catalog):
    turn = message(f"Bghit {name}", uuid4())
    analysis = ConversationAnalysis()
    receipt = analysis.submit(
        turn,
        encode(turn, plan(), car(), fact("model", name, CAR | {"catalog_vehicle_id": str(selected.id)})),
        catalog={vehicle.id: vehicle for vehicle in catalog},
    )

    assert receipt.issues == ("invalid_catalog_vehicle_resolution",)
    assert not receipt.automatic_review_safe
    assert vehicle_context(analysis.state)["vehicles_of_interest"] == [{"model": name}]


def test_vehicle_switch_preserves_older_catalog_link_without_using_it_for_latest_turn():
    first_id, next_id = uuid4(), uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first = message("Bghit Express", first_id)
    later = message("Ma b9itch baghi Express, daba bghit Clio", next_id)
    analysis = ConversationAnalysis(inbox={
        str(first_id): InboxSource(now, first_id),
        str(next_id): InboxSource(now + timedelta(seconds=1), next_id),
    })
    catalog = {EXPRESS.id: EXPRESS, CLIO.id: CLIO}
    opening = analysis.submit(first, encode(
        first, plan(), car(), fact("model", "Express", CAR | {"catalog_vehicle_id": str(EXPRESS.id)}),
    ), catalog=catalog)
    owner = {"opportunity_id": opening.keys["plan"]}
    new_scope = owner | {"vehicle_id": {"local": "new_car"}, "catalog_vehicle_id": str(CLIO.id)}

    switched = analysis.submit(later, encode(
        later, car(owner, operation_id="new_car"), fact("model", "Clio", new_scope, evidence="Clio"),
        event(
            "no_longer_interested", owner | {"vehicle_id": opening.keys["car"]},
            evidence="Ma b9itch baghi Express",
        ),
    ), catalog=catalog)

    assert not switched.issues
    assert catalog_ids_for_message(analysis.state, next_id) == {CLIO.id}
    assert catalog_exclusions_for_message(analysis.state, next_id) == {EXPRESS.id}
    assert catalog_ids_for_message(analysis.state_through(now, first_id), first_id) == {EXPRESS.id}
