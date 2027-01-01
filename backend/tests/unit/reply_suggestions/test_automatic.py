from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest

from app.core.config import WhatsAppSettings
from app.reply_suggestions.automatic import AutomaticCandidate, send_prepared
from app.reply_suggestions.automatic_queries import source_is_current
from app.reply_suggestions.schemas import (
    CatalogSend,
    CatalogVehicle,
    ContextualVehicleEvidence,
    SuggestedReply,
)
from app.resource_library.schemas import CatalogResource, ItemView

PATH = "app.reply_suggestions.automatic"


@pytest.fixture
def scenario():
    now = datetime(2026, 12, 30, tzinfo=UTC)
    candidate = AutomaticCandidate(uuid4(), uuid4(), (uuid4(),), 1, 2, now)
    group = CatalogResource(
        id=uuid4(), title="Test", description="Test", vehicle_id=uuid4(), vehicle="Test"
    )
    item = ItemView(
        id=uuid4(),
        resource_id=group.id,
        kind="text",
        text="Approved greeting",
        automatic_use="greeting",
        language="fr",
        visibility="customer_facing",
        mime_type=None,
        filename=None,
        size_bytes=None,
        created_at=now,
    )
    result = SuggestedReply(
        suggested_reply="Unverified draft",
        supporting_resource_ids=[],
        human_assistance_required=False,
    )
    result._automatic_item = item
    result._automatic_resource = group

    def simulate(_db, client, _settings, *, dispatch_guard, content, **_kwargs):
        dispatch_guard(_db, False)
        dispatch_guard(_db, True)
        client.send_text(content)
        return SimpleNamespace(status=client.send_text.return_value), True

    with (
        patch(f"{PATH}.queries") as queries,
        patch(f"{PATH}.lock_inbound_version", return_value=2) as read_version,
        patch(f"{PATH}.PersistentConversationAnalysis") as intelligence,
        patch(f"{PATH}.lock_shareable_items", return_value=[item]) as approved,
        patch(f"{PATH}.ResourceLibrary") as library,
        patch(f"{PATH}.send_text", side_effect=simulate),
    ):
        queries.activation.return_value = now
        queries.lock_contact.return_value = SimpleNamespace(auto_send_withdrawn_at=None)
        queries.earlier_delivery_blocked.return_value = False
        state = intelligence.return_value.state_in_transaction.return_value
        state.permission.return_value = True
        state.history = {}
        state.directives = {"message": SimpleNamespace(inbox=SimpleNamespace(message_id=uuid4()))}
        library.return_value.recommendation_catalog.return_value = [group]
        args = MagicMock(), Mock(), Mock(), Mock(), candidate, result
        args[1].send_text.return_value = "sent"
        yield SimpleNamespace(
            args=args,
            queries=queries,
            client=args[1],
            read_version=read_version,
            approved=approved,
            item=item,
            result=result,
            intelligence=intelligence,
        )


@pytest.mark.parametrize(
    ("provider_status", "outcome"),
    [
        ("sent", "submitted"),
        ("pending", "uncertain"),
        ("failed", "failed"),
    ],
)
def test_only_exact_approved_text_goes_to_transport(scenario, provider_status, outcome):
    scenario.client.send_text.return_value = provider_status

    send_prepared(*scenario.args)

    scenario.client.send_text.assert_called_once_with("Approved greeting")
    assert scenario.queries.finish_activity.call_args.args[3] == outcome


@pytest.mark.parametrize(
    ("stop", "outcome", "sent_count"),
    [
        (None, "submitted", 3),
        ("failed", "failed", 2),
        ("pending", "uncertain", 2),
        ("outdated", "outdated", 1),
        ("approval", "approval_changed", 1),
        ("delivery", "delivery_blocked", 1),
    ],
)
def test_gallery_dispatch_runs_each_guard_in_order_and_stops(scenario, stop, outcome, sent_count):
    photos = tuple(
        scenario.item.model_copy(
            update={"id": uuid4(), "kind": "photo", "position": index, "text": None}
        )
        for index in range(3)
    )
    scenario.result._automatic_item = None
    scenario.result._automatic_photos = tuple(
        (photo, scenario.result._automatic_resource) for photo in photos
    )
    scenario.queries.gallery_delivery_blocked.return_value = False
    scenario.queries.reserve_activity.side_effect = [True, False]
    sent = []
    keys = set()

    def simulate(db, _client, _settings, _storage, *, item_id, key, dispatch_guard, **kwargs):
        photo = photos[len(sent)]
        assert item_id == photo.id
        assert key not in keys and key != kwargs["automatic_send_id"]
        keys.add(key)
        scenario.approved.return_value = [photo]
        dispatch_guard(db, False)
        if sent and stop == "approval":
            scenario.approved.return_value = []
        dispatch_guard(db, True)
        sent.append(item_id)
        if len(sent) == 1:
            if stop == "outdated":
                scenario.read_version.return_value += 1
            if stop == "delivery":
                scenario.queries.gallery_delivery_blocked.return_value = True
        status = stop if len(sent) == 2 and stop in {"failed", "pending"} else "sent"
        return SimpleNamespace(status=status), True

    with patch(f"{PATH}.send_resource_attachment", side_effect=simulate):
        send_prepared(*scenario.args)
        send_prepared(*scenario.args)

    assert sent == [photo.id for photo in photos[:sent_count]]
    scenario.queries.finish_activity.assert_called_once()
    assert scenario.queries.finish_activity.call_args.args[3] == outcome


@pytest.mark.parametrize(
    ("gate", "value", "outcome"),
    [
        ("matches_automatic_target", False, "unauthorized"),
        ("lock_contact", None, "consent_withdrawn"),
        ("generation_is_current", False, "outdated"),
        ("source_is_current", False, "outdated"),
        ("covers_unanswered_burst", False, "human_review"),
        ("earlier_delivery_blocked", True, "delivery_blocked"),
        ("reviewed_since_inbound", False, "evidence_unresolved"),
    ],
)
def test_automatic_guards_hold_messages(scenario, gate, value, outcome):
    getattr(scenario.queries, gate).return_value = value

    send_prepared(*scenario.args)

    scenario.client.send_text.assert_not_called()
    assert scenario.queries.finish_activity.call_args.args[3] == outcome


@pytest.mark.parametrize("reviewed", [True, False])
def test_customer_initiated_reply_without_opt_in_checks_burst_and_pilot_history(scenario, reviewed):
    state = scenario.intelligence.return_value.state_in_transaction.return_value
    state.permission.return_value = None
    state.directives = {}
    scenario.queries.reviewed_since_inbound.return_value = reviewed
    candidate = scenario.args[4]

    send_prepared(*scenario.args)

    if reviewed:
        scenario.client.send_text.assert_called_once_with("Approved greeting")
    else:
        scenario.client.send_text.assert_not_called()
    assert scenario.queries.finish_activity.call_args.args[3] == (
        "submitted" if reviewed else "evidence_unresolved"
    )
    for review in scenario.queries.reviewed_since_inbound.call_args_list:
        assert review.args[1:] == (
            candidate.user_id, candidate.conversation_id, candidate.messages[0],
        )
        assert review.kwargs == {"pilot_started": candidate.started}
    assert scenario.queries.reviewed_since_inbound.call_count == (2 if reviewed else 1)


def test_customer_initiated_reply_honors_opt_out_between_reservation_and_dispatch(scenario):
    state = scenario.intelligence.return_value.state_in_transaction.return_value
    state.permission.side_effect = [None, False]
    state.directives = {}

    send_prepared(*scenario.args)

    scenario.client.send_text.assert_not_called()
    assert scenario.queries.finish_activity.call_args.args[3] == "consent_withdrawn"


@pytest.mark.parametrize(
    ("age", "current"),
    [
        (None, False),
        (timedelta(hours=24, microseconds=-1), True),
        (timedelta(hours=24), False),
        (timedelta(microseconds=-1), False),
    ],
)
def test_automatic_source_requires_an_inbound_message_in_the_active_window(age, current):
    now = datetime(2026, 12, 30, tzinfo=UTC)
    user_id, conversation_id, source_id, reservation = (uuid4() for _ in range(4))
    db = Mock()
    source = None if age is None else SimpleNamespace(
        message_timestamp=now - age, created_at=now - age
    )
    db.scalar.side_effect = [source, source_id, False]

    with patch("app.reply_suggestions.automatic_queries.datetime") as clock:
        clock.now.return_value = now
        result = source_is_current(
            db, user_id, conversation_id, source_id, now - timedelta(days=2), reservation
        )

    assert result is current
    assert db.scalar.call_count == (3 if current else 1)


def test_emergency_stop_between_reservation_and_dispatch(scenario):
    started = scenario.args[4].started
    scenario.queries.activation.side_effect = [started, started, None]

    send_prepared(*scenario.args)

    scenario.client.send_text.assert_not_called()
    assert scenario.queries.finish_activity.call_args.args[3] == "stopped"


@pytest.mark.parametrize("before_reservation", [True, False])
def test_disabled_or_duplicate_activity_never_reaches_transport(scenario, before_reservation):
    if before_reservation:
        scenario.queries.activation.return_value = None
    else:
        scenario.queries.reserve_activity.return_value = False

    send_prepared(*scenario.args)

    scenario.client.send_text.assert_not_called()
    scenario.queries.finish_activity.assert_not_called()


def test_edited_approval_never_reaches_transport(scenario):
    changed = scenario.item.model_copy(update={"text": "Edited after preparation"})
    scenario.approved.side_effect = [[scenario.item], [changed]]

    send_prepared(*scenario.args)

    scenario.client.send_text.assert_not_called()
    assert scenario.queries.finish_activity.call_args.args[3] == "approval_changed"


@pytest.mark.parametrize("stale", ["selection", "receipt", None])
def test_contextual_vehicle_evidence_is_rechecked_at_dispatch(scenario, stale):
    vehicle_id = scenario.result._automatic_resource.vehicle_id
    evidence = ContextualVehicleEvidence(
        vehicle_id, "latest-inquiry", "past-selection", uuid4()
    )
    scenario.result._contextual_vehicle = evidence
    scenario.queries.reviewed_since_inbound.side_effect = [
        True, True, True, stale != "receipt",
    ]

    with patch(
        f"{PATH}.contextual_vehicle_evidence",
        side_effect=[evidence, None if stale == "selection" else evidence],
    ) as validate:
        send_prepared(*scenario.args)

    assert validate.call_count == 2
    assert validate.call_args.args[1:] == (scenario.args[4].messages[-1], vehicle_id)
    if stale:
        scenario.client.send_text.assert_not_called()
    else:
        scenario.client.send_text.assert_called_once_with("Approved greeting")
    assert scenario.queries.finish_activity.call_args.args[3] == (
        "evidence_unresolved" if stale else "submitted"
    )


@pytest.mark.parametrize("change", [None, "renamed", "archived"])
def test_catalog_send_revalidates_owned_catalog_at_dispatch(scenario, change):
    vehicle = CatalogVehicle(id=uuid4(), make="Brand", model="Model")
    scenario.result._automatic_item = None
    scenario.result._automatic_resource = None
    scenario.result._catalog_send = CatalogSend("Approved catalog reply", (vehicle,))
    initial = {vehicle.id: vehicle}
    last = initial
    if change == "renamed":
        last = {vehicle.id: vehicle.model_copy(update={"model": "Edited"})}
    elif change == "archived":
        last = {}
    with patch(f"{PATH}.catalog_vehicles", side_effect=[initial, last]):
        send_prepared(*scenario.args)

    if change is None:
        scenario.client.send_text.assert_called_once_with("Approved catalog reply")
    else:
        scenario.client.send_text.assert_not_called()
    assert scenario.queries.finish_activity.call_args.args[3] == (
        "submitted" if change is None else "catalog_changed"
    )
    scenario.approved.assert_not_called()


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        (None, None),
        ("invalid", None),
        ("12025550102", None),
        ("+12025550100", "12025550100"),
    ],
)
def test_only_explicit_matching_test_number_enables_automation(configured, expected):
    settings = WhatsAppSettings(
        _env_file=None,
        waba_id="1",
        phone_number_id="2",
        authorized_recipient="12025550100",
        auto_send_test_recipient=configured,
        display_number="12025550101",
        api_version="v99.0",
        access_token="fake",
        app_secret="fake",
        verify_token="fake",
    )

    assert settings.automatic_recipient == expected
