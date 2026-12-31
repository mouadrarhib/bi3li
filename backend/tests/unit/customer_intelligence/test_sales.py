from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.customer_intelligence.fiche_schemas import (
    ClientFiche,
    FicheContact,
    FicheField,
    FicheOpportunity,
    FicheOwner,
)
from app.customer_intelligence.manual import InvalidFieldEdit
from app.customer_intelligence.sales import build_assistance, validate_sales_change
from app.customer_intelligence.sales_schemas import Document, Task


def test_callback_permission_is_required_to_keep_an_action_open():
    scheduled = Task(
        kind="task",
        action="callback",
        title="Rappel",
        status="scheduled",
        due_at=datetime(2031, 1, 23, 10, tzinfo=UTC),
    )
    cancelled = scheduled.model_copy(update={"status": "cancelled"})

    validate_sales_change(scheduled, None, callback_permission=True)
    for permission in (None, False):
        with pytest.raises(InvalidFieldEdit, match="permission"):
            validate_sales_change(scheduled, None, callback_permission=permission)
        validate_sales_change(cancelled, scheduled, callback_permission=permission)


def test_scheduled_follow_up_requires_an_offset_aware_date():
    details = {
        "kind": "task",
        "action": "follow_up",
        "title": "Faire le point",
        "status": "scheduled",
    }
    for invalid in (None, "2031-01-23T10:00:00"):
        with pytest.raises(ValidationError):
            Task.model_validate({**details, "due_at": invalid})


def test_document_requires_receipt_before_seller_verification_and_cannot_switch_project():
    requested = Document(
        kind="document", title="Justificatif", status="requested", opportunity_id="project"
    )
    received = requested.model_copy(update={"status": "received"})
    verified = requested.model_copy(update={"status": "verified"})

    with pytest.raises(InvalidFieldEdit, match="before verification"):
        validate_sales_change(verified, requested, callback_permission=None)
    with pytest.raises(InvalidFieldEdit, match="project"):
        validate_sales_change(
            received.model_copy(update={"opportunity_id": "other"}),
            requested,
            callback_permission=None,
        )
    validate_sales_change(received, requested, callback_permission=None)
    validate_sales_change(verified, received, callback_permission=None)


def test_sales_summary_uses_manual_payment_and_excludes_disputed_city_and_historical_project():
    profile = FicheOwner(kind="conversation", id="conversation")
    owner = FicheOwner(kind="opportunity", id="project")
    city = FicheField(id="city", field="city", owner=profile, value="Rabat", status="disputed")
    reported = FicheField(
        id="payment_method",
        field="payment_method",
        owner=owner,
        value="financing",
        status="explicit",
    )
    override = reported.model_copy(
        update={
            "status": "manual_override",
            "value": "cash",
            "locked": True,
            "intelligence": reported,
        }
    )
    project = FicheOpportunity.model_construct(
        id="project", fields=[], financing=[override], follow_up_fields=[], vehicles=[]
    )
    fiche = ClientFiche.model_construct(
        profile=[city],
        contact=FicheContact.model_construct(fields=[]),
        opportunities=[project],
        qualification=[],
        sales_progress=[],
        follow_up=[],
        quotations=[],
        unanswered_questions=[],
    )

    active = build_assistance(
        fiche, [], inactive_projects=set(), inactive_vehicles=set(), callback_permission=None
    )
    historical = build_assistance(
        fiche,
        [],
        inactive_projects={"project"},
        inactive_vehicles={"old"},
        callback_permission=None,
    )

    assert active.summary.identity == [] and active.summary.disputed_count == 1
    assert active.summary.projects[0].fields == ["payment_method"]
    assert all(gap.field != "eligibility_support" for gap in active.missing)
    assert historical.summary.historical_vehicle_count == 1
    assert historical.summary.projects == historical.missing == []
    assert historical.recommendation is None
