from datetime import UTC, datetime, timedelta

import pytest

from app.commercial.projection import payment_bucket
from app.commercial.reporting import reporting_window
from app.commercial.schemas import PeriodScope
from app.customer_intelligence.fiche import QueueProject
from app.customer_intelligence.fiche_schemas import FicheField, FicheOwner


@pytest.mark.parametrize(
    ("month", "day", "hours"),
    [(2, 15, 25), (3, 22, 23)],
)
def test_casablanca_calendar_days_use_both_midnight_offsets(month, day, hours):
    now = datetime(2026, month, day, 21, tzinfo=UTC)
    window = reporting_window(PeriodScope(
        period="custom", start_date=now.date(), end_date=now.date(),
    ), now + timedelta(days=1))
    assert window.until - window.from_at == timedelta(hours=hours)


def test_today_rolls_at_casablanca_midnight_and_caps_at_snapshot():
    now = datetime(2026, 1, 1, 23, 5, tzinfo=UTC)
    window = reporting_window(PeriodScope(period="today"), now)
    assert window.start_date.isoformat() == "2026-01-02"
    assert window.from_at == datetime(2026, 1, 1, 23, tzinfo=UTC)
    assert window.until == now
    rolling = reporting_window(PeriodScope(period="last_7_days"), now)
    assert (rolling.end_date - rolling.start_date).days == 6


@pytest.mark.parametrize(
    ("vehicle_values", "expected"),
    [
        ([], "cash"),
        ([(None, "unknown", False)], "cash"),
        ([(None, "manual_override", True), ("cash", "disputed", False)], "unspecified"),
        ([("leasing", "explicit", False), (None, "unknown", False)], "mixed"),
        ([("leasing", "manual_override", True), ("leasing", "explicit", False)], "leasing"),
    ],
)
def test_payment_counts_one_effective_method_per_project(vehicle_values, expected):
    owner = FicheOwner(kind="opportunity", id="project")
    plan = FicheField(id="payment", owner=owner, field="payment_method", value="cash", status="explicit")
    stage = FicheField(id="stage", owner=owner, field="sales_stage", status="unknown")
    vehicles = [plan.model_copy(update={"value": value, "status": status, "locked": locked})
                for value, status, locked in vehicle_values]
    assert payment_bucket(QueueProject(stage, {}, True, plan, vehicles)) == expected
