import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import httpx
import pytest

from app.customer_intelligence.evidence import InboxSource
from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.state import CustomerState
from app.customer_intelligence.views import vehicle_context
from app.reply_suggestions.prompts import AUTOMATIC_REPLY, SUGGEST_REPLY
from app.reply_suggestions.schemas import AutomaticAction, CatalogAction, CatalogVehicle
from app.reply_suggestions.service import (
    _select_automatic_item,
    _select_catalog_reply,
    suggest_reply,
)
from app.resource_library.models import ResourceItem
from app.resource_library.schemas import CatalogResource, ItemView
from app.resource_recommendations.queries import CustomerTurn, MessageUnavailable
from tests.unit.customer_intelligence.wire import CAR, car, encode, event, fact, plan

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


def catalog_proposal(intent, language="fr", *, vehicles=(), evidence=None):
    return {
        "decision": "send_catalog_reply",
        "action": {
            "intent": intent,
            "language": language,
            "vehicle_ids": [str(vehicle) for vehicle in vehicles],
            "vehicle_evidence": evidence,
        },
        "review_reply": None,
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
        automatic_item=None,
        consent=None,
        catalog=CATALOG,
        vehicles=None,
        history=None,
        verified_ids=None,
        excluded_ids=None,
        evidence_state=None,
        vehicle_photos=None,
        photo_only_resource=False,
    ):
        automatic = automatic_item is not None or vehicles is not None
        if vehicles is None and catalog.vehicle_id is not None and catalog.vehicle:
            make, model = catalog.vehicle.split(" ", 1)
            vehicles = (CatalogVehicle(id=catalog.vehicle_id, make=make, model=model),)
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
            prompt = AUTOMATIC_REPLY if automatic else SUGGEST_REPLY
            assert payload["messages"][0]["content"] == prompt
            assert payload["thinking"] == {"type": "disabled"}
            assert payload["response_format"] == {"type": "json_object"}
            if automatic:
                rendered = payload["messages"][0]["content"]
                assert rendered.startswith("Decide whether to send one approved item")
                assert "Return only JSON with exactly these keys" not in rendered
                assert "rules above" not in rendered
                assert '"decision":"send_approved_item"' in rendered
                assert '"decision":"human_review"' in rendered
                assert '"decision":"no_reply"' in rendered
            else:
                assert '"decision":"send_approved_item"' not in payload["messages"][0]["content"]
            data = json.loads(payload["messages"][1]["content"])
            if automatic:
                assert {entry["id"] for entry in data["vehicle_catalog"]} == {
                    str(row.id) for row in vehicles or ()
                }
                assert {
                    entry["id"] for entry in data["vehicle_catalog"] if entry["has_approved_photos"]
                } == ({str(catalog.vehicle_id)} if vehicle_photos is not None else set())
                assert "automatic_photo_galleries" not in data
                assert all(item["kind"] != "photo" for item in data["automatic_items"])
                for photo in vehicle_photos or ():
                    assert str(photo.id) not in payload["messages"][1]["content"]
                    if photo.title:
                        assert photo.title not in payload["messages"][1]["content"]
                if photo_only_resource:
                    assert data["resources"] == []
                if vehicles and automatic_item and automatic_item.automatic_use == "information":
                    assert data["vehicle_catalog"][0]["approved_information_ids"] == [str(ITEM)]
            else:
                assert "vehicle_catalog" not in data
            assert data["customer_message"] == expected_message
            assert data["older_anchors"] == PAST["older_anchors"]
            assert data["previously_sent"] == past["previously_sent"]
            assert data["verified_intelligence"] == (vehicle_context(evidence_state) if evidence_state else {
                "vehicles_of_interest": [],
                "recent_signal_types": [],
            })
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
                f"{PATH}.catalog_vehicles", return_value={row.id: row for row in vehicles or ()}
            ) as catalog_lookup,
            patch(f"{PATH}.catalog_ids_for_message", return_value=frozenset(verified_ids or ())),
            patch(
                f"{PATH}.catalog_exclusions_for_message", return_value=frozenset(excluded_ids or ())
            ),
            patch(
                f"{PATH}._automatic_items",
                return_value={ITEM: automatic_item} if automatic_item else {},
            ),
            patch(
                f"{PATH}.vehicles_with_automatic_photos",
                return_value={catalog.vehicle_id} if vehicle_photos is not None else set(),
            ),
            patch(f"{PATH}.automatic_vehicle_photos", return_value=vehicle_photos or ()) as photos,
            patch(
                f"{PATH}.non_photo_resource_ids",
                return_value=set() if photo_only_resource else {catalog.id},
            ),
            patch(
                f"{PATH}.lock_shareable_items", return_value=[current_text] if current_text else []
            ) as lock,
        ):
            intelligence.return_value.state_through.return_value = CustomerState()
            if automatic:
                intelligence.return_value.state_through.return_value = Mock(
                    spec=CustomerState,
                    history=history or {},
                    events={},
                    quotations={},
                    active_signals=[],
                    vehicles={},
                    permission=Mock(return_value=consent),
                )
            if evidence_state is not None:
                intelligence.return_value.state_through.return_value = evidence_state
            library.return_value.recommendation_catalog.side_effect = [
                [catalog],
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
                    automatic=automatic,
                )
            finally:
                assert len(requests) == 1
                load.assert_any_call(db, USER, CONVERSATION, MESSAGE)
                context.assert_called_once_with(db, USER, CONVERSATION, turn, customer_burst=())
                intelligence.return_value.state_through.assert_called_once_with(
                    db, turn.timestamp, MESSAGE
                )
                assert approved.call_args.args == (db, USER, {GROUP})
                if automatic:
                    catalog_lookup.assert_called_once_with(db, USER)
                else:
                    catalog_lookup.assert_not_called()
                if lock.called:
                    lock.assert_called_once_with(db, USER, (ITEM,), text=True)
                if photos.called:
                    photos.assert_called_once_with(db, USER, catalog.vehicle_id)
                db.add.assert_not_called()

    return perform


@pytest.mark.parametrize(
    "problem", [None, "conflict", "ambiguous", "withdrawal", "unapproved", "empty", "unavailable"],
)
def test_photo_request_retrieves_all_approved_photos_across_resources(run, problem):
    express = CatalogVehicle(id=VEHICLE, make="Renault", model="Express")
    clio = CatalogVehicle(id=uuid4(), make="Renault", model="Clio")
    second_group = CATALOG.model_copy(update={"id": uuid4()})
    photos = tuple(
        ItemView(
            id=uuid4(), resource_id=GROUP if index < 20 else second_group.id,
            kind="photo", position=index, language="darija", title="UNEXPOSED PHOTO NAME",
            filename="express.jpg", mime_type="image/jpeg", size_bytes=1, text=None,
            automatic_use="vehicle_photo", visibility="customer_facing",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        for index in range(40)
    )
    wording = {
        "conflict": "Des photos de la Clio ?",
        "ambiguous": "Une photo de l’Express ou de la Clio ?",
    }.get(problem, "Une photo de l’Express ?")
    result = run(
        {
            "decision": "send_vehicle_photos",
            "action": {"vehicle_id": str(VEHICLE)},
            "review_reply": None,
        },
        message=wording,
        vehicles=(express, clio),
        vehicle_photos=None if problem == "unapproved" else () if problem == "empty" else photos,
        current_catalog=[CATALOG] if problem == "unavailable" else [CATALOG, second_group],
        photo_only_resource=True,
        consent=False if problem == "withdrawal" else None,
    )

    assert tuple(photo for photo, _ in result._automatic_photos) == (() if problem else photos)
    assert result.human_assistance_required is (problem is not None)
    assert result._automatic_item is None


@pytest.mark.parametrize("decision", ["send_approved_item", "send_approved_gallery", "send_vehicle_photos"])
def test_photo_automation_rejects_actions_with_individual_item_ids(run, decision):
    express = CatalogVehicle(id=VEHICLE, make="Renault", model="Express")
    if decision == "send_approved_item":
        action = automatic_action("vehicle_photo", vehicle=VEHICLE)
    else:
        action = {"vehicle_id": str(VEHICLE), "item_ids": [str(ITEM)]}
    result = run(
        {"decision": decision, "action": action, "review_reply": None},
        message="Une photo de l’Express ?", vehicles=(express,), vehicle_photos=(),
    )

    assert result._automatic_item is None
    assert not result._automatic_photos
    assert result.human_assistance_required


@pytest.mark.parametrize(
    ("variant", "allowed"),
    [
        ("selected", True), ("switch", True), ("outdated", False),
        ("ambiguous", False), ("unscoped", False), ("not_approved", False),
        ("conflicting", False), ("withdrawal", False),
    ],
)
def test_implicit_photo_request_requires_verified_current_and_historical_evidence(
    run, variant, allowed, caplog,
):
    express = CatalogVehicle(id=VEHICLE, make="Renault", model="Express Van")
    clio = CatalogVehicle(id=uuid4(), make="Renault", model="Clio")
    vehicles = {model.id: model for model in (express, clio)}
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first_id, switch_id = uuid4(), uuid4()
    analysis = ConversationAnalysis(inbox={
        str(first_id): InboxSource(now - timedelta(seconds=2), first_id),
        str(switch_id): InboxSource(now - timedelta(seconds=1), switch_id),
        str(MESSAGE): InboxSource(now, MESSAGE),
    })
    first = Message(
        source_message_id=str(first_id), source_part="text", revision=1,
        speaker="customer", text="Bghit Express",
    )
    original = analysis.submit(first, encode(
        first, plan(), car(), fact(
            "model", "Express", CAR | {"catalog_vehicle_id": str(express.id)}, evidence="Express",
        ),
    ), catalog=vehicles)
    owner = {"opportunity_id": original.keys["plan"]}
    scope = owner | {"vehicle_id": original.keys["car"]}
    chosen = express
    if variant in {"switch", "outdated", "ambiguous"}:
        wording = "Bghit Renault Clio"
        if variant != "ambiguous":
            wording = f"Ma b9itch baghi Express. {wording}"
        switched = first.model_copy(update={"source_message_id": str(switch_id), "text": wording})
        clio_scope = owner | {"vehicle_id": {"local": "new_car"}, "catalog_vehicle_id": str(clio.id)}
        ops = [car(owner, operation_id="new_car"), fact(
            "model", clio.name, clio_scope, evidence=clio.name,
        )]
        if variant != "ambiguous":
            ops.append(event("no_longer_interested", scope, evidence="Ma b9itch baghi Express"))
        change = analysis.submit(switched, encode(switched, *ops), catalog=vehicles)
        assert not change.issues
        scope = owner | {"vehicle_id": change.keys["new_car"]}
        if variant != "outdated":
            chosen = clio
    wording = "Sift lia tssawer"
    if variant == "conflicting":
        wording += " dyal Clio"
    if variant == "withdrawal":
        wording += ". Ma tsift lia ta message."
    latest = first.model_copy(update={"source_message_id": str(MESSAGE), "text": wording})
    operations = [] if variant == "unscoped" else [event("general_inquiry", scope)]
    if variant == "withdrawal":
        operations.append(event(
            "contact_directive", {"action": "message", "allowed": False},
            evidence="Ma tsift lia ta message.",
        ))
    assert not analysis.submit(latest, encode(latest, *operations)).issues
    resource = CATALOG.model_copy(update={"vehicle_id": chosen.id, "vehicle": chosen.name})
    photo = ItemView(
        id=uuid4(), resource_id=GROUP, kind="photo", text=None, filename="photo.jpg",
        size_bytes=1, mime_type="image/jpeg", automatic_use="vehicle_photo",
        visibility="customer_facing", created_at=now,
    )

    caplog.set_level("INFO", logger="uvicorn.error.bi3li.automatic_sending")
    result = run(
        {"decision": "send_vehicle_photos", "action": {"vehicle_id": str(chosen.id)}, "review_reply": None},
        message=wording, vehicles=tuple(vehicles.values()), catalog=resource,
        current_catalog=[resource], vehicle_photos=None if variant == "not_approved" else [photo],
        evidence_state=analysis.state,
    )

    assert result._automatic_photos == (((photo, resource),) if allowed else ())
    assert (result._contextual_vehicle is not None) is allowed
    assert result.human_assistance_required is not allowed
    if variant == "not_approved":
        assert '"reason": "vehicle_has_no_approved_photos"' in caplog.text
    if variant == "unscoped":
        assert '"reason": "vehicle_evidence_not_verified"' in caplog.text


@pytest.mark.parametrize(
    ("intent", "language", "message", "evidence", "contains"),
    [
        ("list_models", "fr", "Quels modèles avez-vous ?", None, "Renault Express"),
        ("ask_model", "darija", "بغيت معلومات", None, "الموديل"),
        ("select_model", "arabizi", "Bghit Renault Express", "Express", "Renault Express"),
    ],
)
def test_catalog_actions_work_without_saved_resources(run, intent, language, message, evidence, contains):
    vehicle = CatalogVehicle(id=VEHICLE, make="Renault", model="Express")
    ids = () if intent == "ask_model" else (vehicle.id,)
    result = run(
        catalog_proposal(intent, language, vehicles=ids, evidence=evidence),
        message=message,
        vehicles=(vehicle,),
    )

    assert result._catalog_send is not None
    assert contains in result._catalog_send.text
    assert result.suggested_reply == result._catalog_send.text
    assert result._catalog_send.vehicles == (vehicle,)
    assert result._automatic_item is None
    assert not result.human_assistance_required


@pytest.mark.parametrize("quote", ["Express", None, "Renault Express Van"])
def test_catalog_reply_accepts_express_for_express_van(run, quote):
    express = CatalogVehicle(id=VEHICLE, make="Renault", model="Express Van")
    result = run(
        catalog_proposal("select_model", "arabizi", vehicles=(express.id,), evidence=quote),
        message="Bghit Express",
        vehicles=(express,),
    )
    assert result._catalog_send is not None
    assert "Renault Express Van" in result._catalog_send.text


def test_automatic_photo_uses_the_verified_arabic_vehicle_reference(run):
    express = CatalogVehicle(id=VEHICLE, make="Renault", model="Express Van")
    resource = CATALOG.model_copy(update={"vehicle": express.name, "vehicle_model": express.model})
    photo = ItemView(
        id=uuid4(), resource_id=GROUP, kind="photo", text=None, filename="express.jpg",
        size_bytes=1, mime_type="image/jpeg", automatic_use="vehicle_photo",
        visibility="customer_facing", created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    reply = {
        "decision": "send_vehicle_photos",
        "action": {"vehicle_id": str(express.id)},
        "review_reply": None,
    }
    result = run(
        reply, message="بغيت صورة ديال إكسبريس", vehicles=(express,),
        catalog=resource, current_catalog=[resource], vehicle_photos=[photo], verified_ids=(express.id,),
    )

    assert result._automatic_photos == ((photo, resource),)
    assert not result.human_assistance_required


@pytest.mark.parametrize("ambiguous", [True, False])
def test_catalog_reply_blocks_ambiguous_aliases_and_stale_vehicle_after_switch(run, ambiguous):
    express = CatalogVehicle(id=VEHICLE, make="Renault", model="Express Van")
    next_vehicle = CatalogVehicle(
        id=uuid4(), make="Renault", model="Express Cargo" if ambiguous else "Clio"
    )
    result = run(
        catalog_proposal("select_model", "arabizi", vehicles=(express.id,), evidence="Express"),
        message="Bghit Express" if ambiguous else "Ma b9itch baghi Express, daba bghit Clio",
        vehicles=(express, next_vehicle),
        verified_ids=(express.id if ambiguous else next_vehicle.id,),
    )

    assert result._catalog_send is None
    assert result.human_assistance_required


def test_catalog_reply_confirms_verified_new_vehicle_in_an_explicit_switch(run):
    express = CatalogVehicle(id=VEHICLE, make="Renault", model="Express Van")
    clio = CatalogVehicle(id=uuid4(), make="Renault", model="Clio")
    result = run(
        catalog_proposal("select_model", "arabizi", vehicles=(clio.id,), evidence="Clio"),
        message="Ma b9itch baghi Express, daba bghit Clio",
        vehicles=(express, clio),
        verified_ids=(clio.id,),
        excluded_ids=(express.id,),
    )
    assert result._catalog_send is not None
    assert result._catalog_send.vehicles == (clio,)


def test_catalog_reply_holds_a_choice_between_two_explicit_models():
    express = CatalogVehicle(id=VEHICLE, make="Renault", model="Express Van")
    clio = CatalogVehicle(id=uuid4(), make="Renault", model="Clio")
    result = _select_catalog_reply(
        CatalogAction.model_validate(catalog_proposal(
            "select_model", "arabizi", vehicles=(clio.id,), evidence="Clio"
        )["action"]),
        {row.id: row for row in (express, clio)},
        "Express wla Clio?",
        set(),
        frozenset({clio.id}),
    )
    assert result is None


@pytest.mark.parametrize("problem", ["unknown_id", "empty_catalog", "repeated_id", "free_text",
                                     "review_draft", "unrelated_quote", "withdrawal", "pricing"])
def test_catalog_actions_fail_closed(run, problem):
    vehicle = CatalogVehicle(id=VEHICLE, make="Renault", model="Express")
    output = catalog_proposal("list_models", vehicles=(vehicle.id,))
    options = {"message": "Bonjour", "vehicles": (vehicle,)}
    if problem == "unknown_id":
        output["action"]["vehicle_ids"] = [str(uuid4())]
    elif problem == "empty_catalog":
        options["vehicles"] = ()
    elif problem == "repeated_id":
        output["action"]["vehicle_ids"] *= 2
    elif problem == "free_text":
        output["action"]["text"] = "Only 100 DH!"
    elif problem == "review_draft":
        output["review_reply"] = proposal("follow_up", draft="Only 100 DH!")
    elif problem == "unrelated_quote":
        output = catalog_proposal("select_model", vehicles=(vehicle.id,), evidence="Bonjour")
    elif problem == "withdrawal":
        options["consent"] = False
    elif problem == "pricing":
        options["history"] = {
            "pricing": SimpleNamespace(inbox=SimpleNamespace(message_id=MESSAGE), kind="pricing_request")
        }

    result = run(output, **options)

    assert result._catalog_send is None
    assert result.suggested_reply is None
    assert result.human_assistance_required


@pytest.mark.parametrize(
    ("kind", "consent", "selected", "withdrawn"),
    [
        ("greeting", True, True, False),
        ("greeting", None, True, False),
        ("greeting", False, False, False),
        ("clarification", True, False, False),
        ("qualification", True, False, False),
        ("handoff", True, False, False),
        ("no_reply", True, False, True),
    ],
)
def test_automatic_selection_uses_mock_ai_and_never_uses_draft_as_payload(
    run,
    kind,
    consent,
    selected,
    withdrawn,
):
    greeting = ItemView(
        id=ITEM,
        resource_id=GROUP,
        kind="text",
        text="Bonjour !",
        language="fr",
        visibility="customer_facing",
        automatic_use="greeting",
        mime_type=None,
        filename=None,
        size_bytes=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    draft = None if kind in ("handoff", "no_reply") else "An unverified AI sales statement"
    catalog = CATALOG.model_copy(update={"vehicle_id": None, "vehicle": None})
    output = {
        "decision": "consent_withdrawn" if withdrawn else "send_approved_item",
        "action": automatic_action("greeting"),
        "review_reply": proposal(kind, draft=draft),
    }
    result = run(output, automatic_item=greeting, consent=consent, catalog=catalog)
    assert result._automatic_item == (greeting if selected else None)
    assert result._withdrawn is withdrawn
    assert set(result.model_dump()) == {
        "suggested_reply",
        "supporting_resource_ids",
        "human_assistance_required",
    }


def automatic_action(use, *, language="fr", vehicle=None, evidence=None):
    return {
        "item_id": str(ITEM),
        "use": use,
        "language": language,
        "vehicle_id": str(vehicle) if vehicle else None,
        "vehicle_evidence": evidence,
    }


@pytest.mark.parametrize(
    "variant", ["legacy", "mixed-contracts", "fenced", "duplicate", "invalid-action"]
)
def test_automatic_response_never_repairs_or_authorizes_invalid_wire_output(run, variant):
    greeting = ItemView(
        id=ITEM,
        resource_id=GROUP,
        kind="text",
        text="Bonjour !",
        language="fr",
        visibility="customer_facing",
        automatic_use="greeting",
        mime_type=None,
        filename=None,
        size_bytes=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    draft = proposal("greeting", draft="Bonjour !")
    approved = {
        "decision": "send_approved_item",
        "action": automatic_action("greeting"),
        "review_reply": None,
    }
    raw = {
        "legacy": json.dumps(draft),
        "mixed-contracts": json.dumps(approved | draft),
        "fenced": f"```json\n{json.dumps(approved)}\n```",
        "duplicate": json.dumps(approved)[:-1] + ',"decision":"human_review"}',
        "invalid-action": json.dumps(
            approved | {"action": {"item_id": str(ITEM)}, "review_reply": draft}
        ),
    }[variant]

    result = run(
        raw,
        message="Bonjour !",
        automatic_item=greeting,
        consent=True,
        catalog=CATALOG.model_copy(update={"vehicle_id": None, "vehicle": None}),
    )

    assert result._automatic_item is None
    assert result.human_assistance_required
    assert result.suggested_reply == (draft["draft"] if variant == "invalid-action" else None)


@pytest.mark.parametrize("decision", ["no_reply", "consent_withdrawn"])
def test_automatic_no_response_distinguishes_consent_withdrawal(run, decision):
    greeting = ItemView(
        id=ITEM,
        resource_id=GROUP,
        kind="text",
        text="Bonjour !",
        language="fr",
        visibility="customer_facing",
        automatic_use="greeting",
        mime_type=None,
        filename=None,
        size_bytes=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    result = run(
        {"decision": decision, "action": None, "review_reply": None},
        automatic_item=greeting,
        consent=True,
    )
    assert result._automatic_item is None
    assert result.suggested_reply is None
    assert not result.human_assistance_required
    assert result._withdrawn is (decision == "consent_withdrawn")


@pytest.mark.parametrize(
    ("kind", "use", "mime"),
    [
        ("audio", "presentation_audio", "audio/mpeg"),
        ("document", "information", "application/pdf"),
    ],
)
def test_mocked_ai_selects_only_the_approved_requested_media(run, kind, use, mime):
    media = ItemView(
        id=ITEM,
        resource_id=GROUP,
        kind=kind,
        visibility="customer_facing",
        automatic_use=use,
        text=None,
        filename="test.file",
        size_bytes=1,
        mime_type=mime,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    output = {
        "decision": "send_approved_item",
        "action": automatic_action(use, vehicle=VEHICLE, evidence="Renault Express"),
        "review_reply": None,
    }
    message = "Envoyez-moi le document Renault Express."
    assert run(output, automatic_item=media, consent=True, message=message)._automatic_item == media
    assert (
        run(
            output | {"action": output["action"] | {"use": "greeting"}},
            automatic_item=media,
            consent=True,
            message=message,
        )._automatic_item
        is None
    )
    assert (
        run(
            output,
            automatic_item=media,
            consent=True,
            message="Vous parlez de laquelle ?",
        )._automatic_item
        is None
    )


@pytest.mark.parametrize(
    ("message", "lang"),
    [("Salam, labas?", "arabizi"), ("السلام عليكم", "darija")],
    ids=["arabizi-missing-selection", "darija-null-draft"],
)
def test_greetings_require_an_explicit_action_but_no_generated_draft(run, message, lang):
    catalog = CATALOG.model_copy(update={"vehicle_id": None, "vehicle": None})
    greeting = ItemView(
        id=ITEM,
        resource_id=GROUP,
        kind="text",
        text=message,
        language=lang,
        visibility="customer_facing",
        automatic_use="greeting",
        mime_type=None,
        filename=None,
        size_bytes=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    options = {"automatic_item": greeting, "consent": True, "message": message, "catalog": catalog}
    draft = proposal("greeting", lang, draft=message if lang == "arabizi" else None)
    result = run({"decision": "send_approved_item", "review_reply": draft}, **options)
    assert result._automatic_item is None
    assert result.human_assistance_required
    result = run(
        {
            "decision": "send_approved_item",
            "action": automatic_action("greeting", language=lang),
            "review_reply": draft if lang == "darija" else None,
        },
        **options,
    )
    assert result._automatic_item == greeting
    assert result.suggested_reply == greeting.text


def test_clio_photo_recommendation_is_not_an_automatic_selection(run):
    message = "Sift lia ghir tswira mn jnab dyal Clio, 3afak."
    catalog = CATALOG.model_copy(update={"vehicle": "Renault Clio"})
    review = proposal("follow_up", "arabizi", draft="Hadi tswira dyal Clio.", resources=[GROUP])
    options = {
        "vehicles": (CatalogVehicle(id=VEHICLE, make="Renault", model="Clio"),),
        "vehicle_photos": (),
        "consent": True,
        "message": message,
        "catalog": catalog,
        "current_catalog": [catalog],
    }
    response = {"decision": "send_approved_item", "action": None, "review_reply": review}
    result = run(response, **options)
    assert result.supporting_resource_ids == [GROUP]
    assert not result._automatic_photos
    assert result.human_assistance_required


def test_automatic_vehicle_selection_rejects_a_conflicting_catalog_model_name():
    duster = CATALOG.model_copy(update={"vehicle": "Dacia Duster", "vehicle_model": "Duster"})
    clio = CATALOG.model_copy(
        update={
            "id": uuid4(),
            "vehicle_id": uuid4(),
            "vehicle": "Renault Clio",
            "vehicle_model": "Clio",
        }
    )
    document = ItemView(
        id=ITEM,
        resource_id=GROUP,
        kind="document",
        visibility="customer_facing",
        automatic_use="information",
        text=None,
        filename="duster.pdf",
        size_bytes=1,
        mime_type="application/pdf",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    action = AutomaticAction.model_validate(
        automatic_action("information", vehicle=VEHICLE, evidence="Clio")
    )
    assert (
        _select_automatic_item(
            action,
            {ITEM: document},
            {duster.id: duster, clio.id: clio},
            "Un document sur la Clio, merci.",
            set(),
            {
                VEHICLE: CatalogVehicle(id=VEHICLE, make="Dacia", model="Duster"),
                clio.vehicle_id: CatalogVehicle(id=clio.vehicle_id, make="Renault", model="Clio"),
            },
        )
        == (None, "current_vehicle_reference_conflicts")
    )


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
