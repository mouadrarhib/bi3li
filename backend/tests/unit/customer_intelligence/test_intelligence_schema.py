"""Independent V2 wire examples. No provider, evidence interpreter, state or storage."""

import json

import pytest
from pydantic import ValidationError

from app.customer_intelligence.schemas import CustomerIntelligenceV2, Message, ReferenceCatalog

SOURCE = {
    "source_message_id": "m8",
    "source_part": "text",
    "revision": 1,
    "evidence": "Ne me téléphonez plus.",
    "subject": "customer",
    "modality": "asserted",
    "basis": "confirmed",
    "confidence_score": 0.95,
}
MAD = {"currency": "MAD", "currency_source_message_id": "m8"}
CAR = {"opportunity_id": "o1", "vehicle_id": "v1"}
QUOTE = {**CAR, "quotation_id": "q1"}
CITY = {"field": "city", "value": "Salé"}
CONSENT = {"kind": "call_refused"}


def operation(kind: str, **fields: object) -> dict:
    return {**SOURCE, "operation": kind, "operation_id": "op8", **fields}


def check_wire(*items: dict) -> None:
    payload = {"schema_version": "2", "operations": list(items)}
    result = CustomerIntelligenceV2.model_validate_json(json.dumps(payload))
    assert json.loads(result.model_dump_json(exclude_none=True)) == payload


@pytest.mark.parametrize(
    ("fact", "excerpt"),
    [
        (CITY, "Mon domicile est à Salé."),
        ({**CAR, "field": "brand", "value": "Renault"}, "Une Renault Clio."),
        ({**CAR, "field": "model", "value": "Clio"}, "Une Renault Clio."),
        ({**CAR, "field": "transmission", "value": "automatic"}, "Clio automatique"),
        ({**CAR, "field": "fuel_type", "value": "diesel"}, "Clio diesel"),
        (
            {**MAD, "opportunity_id": "o1", "field": "budget_max", "value": 155000},
            "155000 MAD maximum.",
        ),
        (
            {**MAD, **CAR, "field": "monthly_payment", "value": 3100},
            "3100 DH par mois pour la Clio.",
        ),
        ({**CAR, "field": "financing_duration", "value": 36}, "Sur 36 mois pour la Clio."),
        ({**CAR, "field": "payment_method", "value": "financing"}, "Crédit pour la Clio."),
        ({"opportunity_id": "o2", "field": "has_trade_in", "value": False}, "Sans reprise."),
    ],
)
def test_every_fact_has_an_explicit_type_and_scope(fact, excerpt):
    check_wire(operation("set_fact", fact=fact, evidence=excerpt))


@pytest.mark.parametrize(
    ("kind", "scope", "subject", "excerpt"),
    [
        ("general_inquiry", {"opportunity_id": "o1"}, "customer", "Plus de détails ?"),
        ("pricing_request", CAR, "customer", "Ch7al taman?"),
        ("financing_inquiry", CAR, "customer", "واش كاين الكريدي؟"),
        ("financing_approved", CAR, "customer", "Mon prêt vient d'être accepté."),
        ("financing_blocked", CAR, "customer", "Mon prêt a été rejeté."),
        ("deferred", {"opportunity_id": "o2"}, "customer", "Je remets cet achat à plus tard."),
        ("ready_to_purchase", CAR, "customer", "Je suis prêt à acheter."),
        ("quotation_request", QUOTE, "customer", "Un devis pour la Clio."),
        ("quotation_withdrawn", QUOTE, "customer", "Laissez tomber le devis."),
        ("quotation_delivered", QUOTE, "salesperson", "Le devis est en pièce jointe."),
        ("call_requested", {}, "customer", "اتصل بي من فضلك"),
        ("call_refused", {}, "customer", "Mat3ayetch liya."),
    ],
)
def test_every_commercial_event_round_trips_without_language_rules(kind, scope, subject, excerpt):
    check_wire(
        operation("record_event", subject=subject, evidence=excerpt, event={"kind": kind, **scope})
    )


def test_distinct_requests_survive_one_message_even_for_two_cars_of_the_same_model():
    items = []
    for n in (1, 2):
        car = {"opportunity_id": "o1", "vehicle_id": f"v{n}"}
        excerpt = f"Un devis pour la Clio numéro {n}."
        items.append(
            operation(
                "set_fact",
                operation_id=f"model{n}",
                evidence=excerpt,
                fact={**car, "field": "model", "value": "Clio"},
            )
        )
        items.append(
            operation(
                "record_event",
                operation_id=f"request{n}",
                evidence=excerpt,
                event={**car, "kind": "quotation_request", "quotation_id": f"q{n}"},
            )
        )
    check_wire(*items)


def test_quotation_can_be_resolved_without_guessing_a_vehicle():
    check_wire(
        operation(
            "record_event",
            subject="salesperson",
            evidence="Le devis est en pièce jointe.",
            event={"kind": "quotation_delivered", "quotation_id": "q3", "opportunity_id": "o1"},
        )
    )


def test_corrections_and_retractions_reference_prior_operations_not_source_messages():
    check_wire(
        operation(
            "correct_fact",
            target_operation_id="old_city",
            fact=CITY,
            evidence="Je me suis trompé de ville. J'habite à Salé.",
        ),
        operation(
            "correct_fact",
            operation_id="op9",
            target_operation_id="old_budget",
            fact={**MAD, "field": "budget_max", "value": 155000, "opportunity_id": "o1"},
            evidence="155000 MAD au lieu de 170000 MAD.",
        ),
        operation(
            "correct_event",
            operation_id="op10",
            target_operation_id="wrong_quote",
            event={**QUOTE, "kind": "quotation_request"},
            evidence="La première voiture.",
        ),
        operation(
            "retract",
            operation_id="op11",
            target_operation_id="wrong_withdrawal",
            evidence="N'annulez pas le devis.",
        ),
    )


def test_revised_transcript_and_consent_do_not_depend_on_a_phrase_match():
    check_wire(
        operation(
            "record_event",
            event=CONSENT,
            source_part="voice_transcript",
            revision=3,
            evidence="Je retire mon autorisation de m’appeler.",
        )
    )


def test_non_customer_and_non_asserted_claims_keep_their_attribution():
    check_wire(
        operation(
            "set_fact",
            subject="third_party",
            evidence="Mon frère a payé cash.",
            fact={"field": "payment_method", "value": "cash", "opportunity_id": "o1"},
        ),
        operation(
            "record_event",
            operation_id="op9",
            modality="hypothetical",
            event={"kind": "financing_approved", **CAR},
            evidence="Si ma banque approuve…",
        ),
        operation(
            "record_event",
            operation_id="op10",
            modality="negated",
            event={"kind": "ready_to_purchase", **CAR},
            evidence="Je ne suis pas prêt.",
        ),
        operation(
            "record_event",
            operation_id="op11",
            subject="unknown",
            modality="uncertain",
            event={"kind": "financing_blocked", **CAR},
            evidence="Refusé, peut-être.",
        ),
    )


@pytest.mark.parametrize(
    "missing",
    [
        "operation",
        "operation_id",
        "subject",
        "modality",
        "basis",
        "confidence_score",
        "source_message_id",
        "source_part",
        "revision",
        "evidence",
        "event",
    ],
)
def test_no_implicit_operation_attribution_or_evidence(missing):
    item = operation("record_event", event=CONSENT)
    del item[missing]
    with pytest.raises(ValidationError):
        check_wire(item)


@pytest.mark.parametrize(
    "changes",
    [
        {"source_message_id": ""},
        {"source_part": "history"},
        {"revision": 0},
        {"revision": True},
        {"evidence": " \n\t"},
        {"evidence": "a\x00b"},
        {"subject": "anyone"},
        {"modality": "maybe"},
        {"operation_id": "not an ID"},
        {"operation": "update_score"},
        {"target_operation_id": "old"},
        {"event": {"kind": "unknown"}},
        {"event": {**CONSENT, "vehicle_id": "v1"}},
        {"event": {"kind": "quotation_request", **CAR}},
        {"event": {"kind": "quotation_withdrawn", "quotation_id": "q1"}},
        {"event": {"kind": "quotation_delivered", **CAR, "quotation_id": ""}},
        {"event": {"kind": "pricing_request", "vehicle_id": "v1"}},
        {"event": {"kind": "pricing_request", **QUOTE}},
        {"fact": CITY},
        {"lead_score": 100},
    ],
)
def test_invalid_claims_and_mixed_payloads_are_rejected(changes):
    with pytest.raises(ValidationError):
        check_wire({**operation("record_event", event=CONSENT), **changes})


@pytest.mark.parametrize(
    "fact",
    [
        {**CITY, **CAR},
        {"field": "model", "value": "Clio", "opportunity_id": "o1"},
        {"field": "brand", "value": "Renault", "vehicle_id": "v1"},
        {"field": "fuel_type", "value": "diesel", **CAR, "vehicle_id": ""},
        {"field": "fuel_type", "value": "unknown", **CAR},
        {"field": "transmission", "value": "diesel", **CAR},
        {"field": "payment_method", "value": "cash"},
        {"field": "payment_method", "value": "unknown", **CAR},
        {"field": "budget_max", "value": True, **CAR, **MAD},
        {"field": "monthly_payment", "value": -100, **CAR, **MAD},
        {"field": "financing_duration", "value": "36", **CAR},
        {"field": "has_trade_in", "value": 1, **CAR},
        {"field": "summary", "value": "untrusted"},
    ],
)
def test_bad_types_and_incompatible_fact_targets_are_rejected(fact):
    with pytest.raises(ValidationError):
        check_wire(operation("set_fact", fact=fact))


@pytest.mark.parametrize(
    "item",
    [
        operation("correct_fact", fact=CITY),
        operation("correct_event", event=CONSENT),
        operation("retract"),
        operation("retract", target_operation_id="op8"),
        operation("retract", target_operation_id="old", fact=CITY),
        operation("correct_fact", target_operation_id="old", event=CONSENT),
        operation("correct_event", target_operation_id="old", fact=CITY),
    ],
)
def test_correction_and_retraction_shapes_are_unambiguous(item):
    with pytest.raises(ValidationError):
        check_wire(item)


def test_local_operation_ids_are_unique_and_cannot_be_used_as_prior_references():
    item = operation("set_fact", fact=CITY)
    with pytest.raises(ValidationError):
        check_wire(item, operation("record_event", event=CONSENT))
    with pytest.raises(ValidationError):
        check_wire(item, operation("retract", operation_id="op9", target_operation_id="op8"))


def test_empty_output_is_explicit_and_whole_state_is_not_permitted():
    check_wire()
    for invalid in (
        {"operations": []},
        {"schema_version": "2", "operations": [], "summary": "Forged"},
        {"schema_version": "2", "facts": [], "events": []},
        {"schema_version": "1", "operations": []},
    ):
        with pytest.raises(ValidationError):
            CustomerIntelligenceV2.model_validate_json(json.dumps(invalid))


# Independent inventory from the original profile, purchasing, vehicle and signal rubrics.
PROFILE = {
    "first_name": "Sara",
    "last_name": "El Amrani",
    "email": "[email_1]",
    "city": "Fès",
    "neighborhood": "Agdal",
    "profession": "Architecte",
    "company_name": "A & B",
    "customer_type": "business",
    "preferred_language": "darija",
    "preferred_contact_time": "après 18h",
    "current_vehicle": "Clio 2018",
    "notes": "PMR",
}
FINANCE = {
    "budget_min": "130000.50",
    "budget_max": 160000,
    "down_payment": 0,
    "monthly_payment": 3100,
    "financing_duration": 48,
    "payment_method": "leasing",
}
PLAN = {
    "purchase_timeline": "juillet",
    "purchase_motivation": "remplacement",
    "intended_usage": "trajets scolaires",
    "decision_maker": "associée",
    "sales_stage": "proposal",
    "has_trade_in": True,
}
VEHICLE = {
    "brand": "Renault",
    "model": "Clio",
    "trim": "Esprit Alpine",
    "color": "rouge",
    "desired_options": ["GPS", "Toit ouvrant"],
    "is_competitor": True,
    "interest_level": "high",
    "fuel_type": "plug_in_hybrid",
    "transmission": "other",
}
SIGNALS = {
    "general_inquiry",
    "vehicle_comparison",
    "pricing_request",
    "financing_inquiry",
    "quotation_request",
    "test_drive_request",
    "negotiation",
    "ready_to_purchase",
    "no_longer_interested",
    "within_7_days",
    "within_30_days",
    "within_90_days",
    "over_90_days",
    "deferred",
    "funds_available",
    "financing_approved",
    "financing_blocked",
    "engaged",
}
DETAILS = {
    "requirement",
    "vehicle_preference",
    "budget",
    "financing",
    "objection",
    "buying_signal",
    "unanswered_question",
    "missing_information",
}


def test_exported_schema_covers_the_original_rubric_and_excludes_backend_decisions():
    schema = CustomerIntelligenceV2.model_json_schema()
    assert set(schema["properties"]["operations"]["items"]["discriminator"]["mapping"]) == {
        "create_opportunity",
        "create_vehicle",
        "set_fact",
        "correct_fact",
        "clear_fact",
        "record_event",
        "correct_event",
        "resolve_event",
        "retract",
    }
    definitions = schema["$defs"]
    for name in ("SetFact", "CorrectFact"):
        fields = definitions[name]["properties"]["fact"]["discriminator"]["mapping"]
        assert fields.keys() == (PROFILE | FINANCE | PLAN | VEHICLE).keys() | {
            "bank_relationship", "bank_account_activity", "financing_application_status",
            "eligibility_support", "quantity", "customer_reported_progress",
            "salesperson_reported_progress",
        }
    for name in ("RecordEvent", "CorrectEvent"):
        events = definitions[name]["properties"]["event"]["discriminator"]["mapping"]
        assert events.keys() == SIGNALS | DETAILS | {
            "call_requested",
            "call_refused",
            "contact_directive",
            "quotation_delivered",
            "quotation_withdrawn",
            "showroom_visit_request",
            "financing_discussion_request",
            "action_requested",
            "salesperson_commitment",
            "agreed_appointment",
            "appointment_proposed",
            "insight",
        }
    for definition in definitions.values():
        assert not definition["properties"].keys() & {
            "summary",
            "lead_score",
            "lead_temperature",
            "purchase_intent",
            "recommended_follow_ups",
        }


@pytest.mark.parametrize("field,value", (PROFILE | PLAN | VEHICLE | FINANCE).items())
def test_all_original_fields_and_both_financing_scopes(field, value):
    target = {} if field in PROFILE else CAR if field in VEHICLE else {"opportunity_id": "o1"}
    if field in ("budget_min", "budget_max", "down_payment", "monthly_payment"):
        target = {**target, **MAD}
    fact = {**target, "field": field, "value": value}
    check_wire(operation("set_fact", fact=fact, evidence=str(value)))
    if field in FINANCE:
        check_wire(operation("set_fact", fact={**fact, **CAR}, evidence=str(value)))


@pytest.mark.parametrize("kind", sorted(SIGNALS | DETAILS))
def test_each_qualification_signal_and_detail_is_an_atomic_observation(kind):
    event = {"kind": kind, "opportunity_id": "o1"}
    if kind == "vehicle_comparison":
        event["vehicle_ids"] = ["v1", "v2"]
    if kind == "quotation_request":
        event["quotation_id"] = {"create": "quotation"}
    if kind in DETAILS:
        event["content"] = "Livraison à domicile"
    check_wire(operation("record_event", event=event))


@pytest.mark.parametrize(
    "action",
    [
        "all",
        "call",
        "message",
        "email",
        "meeting",
        "test_drive",
        "quotation",
        "showroom_visit",
        "financing_discussion",
        "other",
    ],
)
def test_action_permission_is_separate_from_requesting_or_scheduling(action):
    check_wire(
        operation(
            "record_event",
            event={
                "kind": "contact_directive",
                "action": action,
                "allowed": False,
            },
        )
    )
    if action != "all":
        check_wire(
            operation(
                "record_event",
                event={
                    "kind": "action_requested",
                    "action": action,
                    "content": "Demain matin",
                    "suggested_at": "2027-01-02T09:30:00+01:00",
                },
            )
        )


def test_appointment_proposal_agreement_and_resolution_have_distinct_meanings():
    appointment = {
        "appointment_action": "test_drive",
        "appointment_at": "2027-02-01T10:00:00+01:00",
    }
    check_wire(
        operation(
            "record_event",
            subject="salesperson",
            modality="planned",
            event={"kind": "appointment_proposed", **appointment},
        ),
        operation(
            "record_event",
            operation_id="promise",
            subject="salesperson",
            event={
                "kind": "salesperson_commitment",
                "action": "quotation",
                "content": "Je vous envoie le devis demain.",
            },
        ),
    )
    check_wire(operation("record_event", event={"kind": "agreed_appointment", **appointment}))
    check_wire(
        operation("resolve_event", target_operation_id="appointment7", resolution="cancelled")
    )
    check_wire(operation("clear_fact", target_operation_id="city7"))


@pytest.mark.parametrize("category", ["need", "preference", "objection", "buying_signal", "other"])
def test_insights_can_be_inferred_at_contact_or_opportunity_scope(category):
    for target in ({}, {"opportunity_id": "p1"}):
        check_wire(
            operation(
                "record_event",
                basis="inferred",
                confidence_score=0.6,
                event={
                    "kind": "insight",
                    "category": category,
                    "content": "Transport familial",
                    **target,
                },
            )
        )


@pytest.mark.parametrize(
    "modality",
    [
        "asserted",
        "negated",
        "uncertain",
        "hypothetical",
        "conditional",
        "question",
        "planned",
        "quoted",
        "reported",
        "historical",
    ],
)
def test_classification_does_not_depend_on_extracting_keywords(modality):
    check_wire(
        operation(
            "record_event",
            modality=modality,
            evidence="…",
            event={"kind": "financing_approved", **CAR},
        )
    )


@pytest.mark.parametrize(
    "item",
    [
        operation("set_fact", fact={"field": "email", "value": "name@example.org"}),
        operation("set_fact", basis="inferred", fact={"field": "email", "value": "[email_1]"}),
        operation("set_fact", fact={**CAR, "field": "sales_stage", "value": "won"}),
        operation("set_fact", fact={**CAR, "field": "desired_options", "value": ["   "]}),
        operation("set_fact", fact={**CAR, "field": "budget_min", "value": 120000}),
        operation("set_fact", fact={**CAR, **MAD, "field": "down_payment", "value": "20.123"}),
        operation(
            "set_fact",
            fact={**CAR, **MAD, "field": "down_payment", "value": "20", "currency": "EUR"},
        ),
        operation(
            "set_fact",
            fact={
                **CAR,
                **MAD,
                "field": "budget_min",
                "value": 1,
                "currency_source_message_id": "old",
            },
        ),
        operation("record_event", basis="inferred", event=CONSENT),
        operation("record_event", basis="guessed", event=CONSENT),
        operation("record_event", confidence_score=True, event=CONSENT),
        operation("record_event", confidence_score=1.01, event=CONSENT),
        operation("record_event", confidence_score=-0.1, event=CONSENT),
        operation(
            "record_event", event={"kind": "contact_directive", "allowed": 1, "action": "all"}
        ),
        operation(
            "record_event",
            event={
                "kind": "agreed_appointment",
                "appointment_action": "meeting",
                "appointment_at": "2027-02-01T09:00:00",
            },
        ),
        operation(
            "record_event",
            event={"kind": "agreed_appointment", "appointment_action": "call"},
            modality="planned",
        ),
        operation(
            "record_event",
            event={
                "kind": "vehicle_comparison",
                "opportunity_id": "o1",
                "vehicle_ids": ["v1", "v1"],
            },
        ),
        operation("resolve_event", target_operation_id="old"),
        operation("clear_fact", target_operation_id="old", fact=CITY),
        operation("create_vehicle", evidence_start=0),
        operation("create_opportunity", evidence_start=-1),
    ],
)
def test_invalid_extended_shapes(item):
    with pytest.raises(ValidationError):
        check_wire(item)


def catalog(text="Ne me téléphonez plus.", **overrides):
    return ReferenceCatalog(
        **{
            "conversation_id": "thread1",
            "new_sources": [
                Message(
                    source_message_id="m8",
                    source_part="text",
                    revision=1,
                    speaker="customer",
                    text=text,
                )
            ],
            "opportunity_ids": frozenset({"o1", "o2"}),
            "vehicle_owners": {"v1": "o1", "v2": "o2"},
            "quotation_owners": {"q1": CAR},
            "prior_operations": {"old_city": "fact", "old_request": "event"},
            **overrides,
        }
    )


def keys(items, references):
    wire = json.dumps({"schema_version": "2", "operations": items})
    return CustomerIntelligenceV2.model_validate_json(wire).operation_keys(references)


def declarations(prefix):
    plan = {"local": prefix + "plan"}
    car = {"opportunity_id": plan, "vehicle_id": {"local": prefix + "car"}}
    return [
        operation(
            "create_opportunity", operation_id=prefix + "plan", evidence="Clio", evidence_start=0
        ),
        operation(
            "create_vehicle",
            operation_id=prefix + "car",
            opportunity_id=plan,
            evidence="Clio",
            evidence_start=0,
        ),
        operation(
            "set_fact",
            operation_id=prefix + "model",
            evidence="Clio",
            fact={**car, "field": "model", "value": "Clio"},
        ),
        operation(
            "record_event",
            operation_id=prefix + "quote",
            evidence="devis",
            event={**car, "kind": "quotation_request", "quotation_id": {"create": "quotation"}},
        ),
        operation(
            "record_event",
            operation_id=prefix + "cancel",
            evidence="annulé",
            event={
                **car,
                "kind": "quotation_withdrawn",
                "quotation_id": {"local": prefix + "quote"},
            },
        ),
    ]


def test_retry_keys_ignore_order_aliases_confidence_and_excerpt_variants():
    refs = catalog("Clio : devis annulé")
    first = keys(declarations(""), refs)
    replay = declarations("retry_")
    replay[2].update(evidence="Clio : devis", confidence_score=0.81)
    second = keys(replay[::-1], refs)
    assert len(set(first.values())) == 5
    assert first == {alias.removeprefix("retry_"): key for alias, key in second.items()}
    # After acceptance a stable handle can replace the local reference, even with the same source.
    existing = catalog(
        "Clio : devis annulé",
        opportunity_ids=frozenset({first["plan"]}),
        vehicle_owners={first["car"]: first["plan"]},
    )
    model = operation(
        "set_fact",
        evidence="Clio",
        fact={
            "field": "model",
            "value": "Clio",
            "opportunity_id": first["plan"],
            "vehicle_id": first["car"],
        },
    )
    assert keys([model], existing)["op8"] == first["model"]


def test_identical_vehicle_names_use_distinct_source_offsets_not_text_matching():
    items = [
        operation(
            "create_vehicle",
            operation_id=label,
            opportunity_id="o1",
            evidence="Clio",
            evidence_start=start,
        )
        for label, start in (("a", 0), ("b", 5))
    ]
    refs = catalog("Clio Clio")
    assert len(set(keys(items, refs).values())) == 2
    with pytest.raises(ValueError):
        keys([{**items[0], "evidence_start": 1}], refs)
    with pytest.raises(ValueError):
        keys([items[0], {**items[0], "operation_id": "other"}], refs)


def test_stable_ids_separate_conversations_parts_and_revisions_and_normalize_money():
    item = operation("set_fact", fact={**CAR, **MAD, "field": "budget_max", "value": 180000})
    original = keys([item], catalog())["op8"]
    decimal = {**item, "fact": {**item["fact"], "value": "180000.00"}}
    assert keys([decimal], catalog())["op8"] == original
    assert keys([item], catalog(conversation_id="other"))["op8"] != original
    ids = {original}
    for revision in (1, 2):
        message = Message(
            source_message_id="m8",
            source_part="voice_transcript",
            revision=revision,
            speaker="customer",
            text=item["evidence"],
        )
        ids.add(
            keys(
                [{**item, "revision": revision, "source_part": "voice_transcript"}],
                catalog(new_sources=[message]),
            )["op8"]
        )
    assert len(ids) == 3


def test_prior_fact_and_event_references_are_typed_and_background_is_not_evidence():
    old = {"source_message_id": "m1", "source_part": "text", "revision": 1}
    refs = catalog(background_sources=[old])
    correction = operation(
        "correct_fact", target_operation_id="old_city", fact=CITY, context_sources=[old]
    )
    resolution = operation(
        "resolve_event",
        operation_id="resolved",
        target_operation_id="old_request",
        resolution="answered",
    )
    assert len(keys([correction, resolution], refs)) == 2
    for change in (
        {"target_operation_id": "old_request"},
        {"target_operation_id": "unknown"},
        {"source_message_id": "m1", "context_sources": None},
        {"revision": 2},
        {"context_sources": [{**old, "source_message_id": "unknown"}]},
        {"evidence": "not in the source"},
    ):
        with pytest.raises(ValueError):
            keys([{**correction, **change}], refs)


@pytest.mark.parametrize(
    "change",
    [
        {"vehicle_id": {"local": "missing"}},
        {"opportunity_id": {"local": "car"}},
        {"opportunity_id": "o1"},
        {"vehicle_id": {"local": "quote"}},
    ],
)
def test_dangling_wrong_kind_and_cross_parent_local_references_are_rejected(change):
    items = declarations("")
    items[2]["fact"].update(change)
    with pytest.raises(ValidationError):
        check_wire(*items)


@pytest.mark.parametrize(
    "change",
    [
        {"opportunity_id": "unknown"},
        {"opportunity_id": "o2"},
        {"vehicle_id": "v2"},
        {"vehicle_id": "unknown"},
        {"quotation_id": "unknown"},
        {"vehicle_id": None},
    ],
)
def test_unknown_or_mismatched_external_handles_never_create_entities(change):
    event = {"kind": "quotation_withdrawn", **QUOTE}
    assert keys([operation("record_event", event=event)], catalog())
    with pytest.raises(ValueError):
        keys([operation("record_event", event={**event, **change})], catalog())


def test_existing_and_new_vehicles_can_be_compared_only_under_the_same_parent():
    refs = catalog("Clio ou Yaris ?")
    new_car = operation(
        "create_vehicle",
        opportunity_id="o1",
        operation_id="yaris",
        evidence_start=8,
        evidence="Yaris",
    )
    comparison = {
        "kind": "vehicle_comparison",
        "opportunity_id": "o1",
        "vehicle_ids": ["v1", {"local": "yaris"}],
    }
    item = operation("record_event", event=comparison, evidence="Clio ou Yaris ?")
    original = keys([new_car, item], refs)
    comparison["vehicle_ids"].reverse()
    assert keys([item, new_car], refs) == original
    with pytest.raises(ValueError):
        keys([item, {**new_car, "opportunity_id": "o2"}], refs)


def test_reference_binding_uses_the_caller_speaker_and_never_a_provider_speaker():
    caller = catalog("Voici le devis.")
    message = caller.new_sources[0].model_copy(update={"speaker": "salesperson"})
    seller = catalog(new_sources=[message])
    delivery = operation(
        "record_event",
        subject="salesperson",
        evidence=message.text,
        event={**QUOTE, "kind": "quotation_delivered"},
    )
    assert keys([delivery], seller)
    with pytest.raises(ValueError):
        keys([delivery], caller)
    for item in (
        operation("record_event", event=CONSENT),
        operation("record_event", event={**CAR, "kind": "ready_to_purchase"}),
        operation("set_fact", fact=CITY),
    ):
        with pytest.raises(ValueError):
            keys([{**item, "evidence": message.text}], seller)
    with pytest.raises(ValidationError):
        check_wire({**delivery, "speaker": "salesperson"})


def test_masked_email_must_be_the_one_in_the_current_customer_excerpt():
    text = "Mon adresse : [email_2]."
    fact = {"field": "email", "value": "[email_2]"}
    item = operation("set_fact", fact=fact, evidence=text)
    assert keys([item], catalog(text))
    with pytest.raises(ValueError):
        keys([{**item, "fact": {**fact, "value": "[email_1]"}}], catalog(text))


def test_same_appointment_in_two_time_zones_has_one_identity():
    text = "D'accord pour demain à 10h."

    def appointment(at):
        return operation(
            "record_event",
            evidence=text,
            event={
                "kind": "agreed_appointment",
                "appointment_action": "showroom_visit",
                "appointment_at": at,
            },
        )

    local = appointment("2027-01-12T10:00:00+01:00")
    utc = appointment("2027-01-12T09:00:00Z")
    assert keys([local], catalog(text)) == keys([utc], catalog(text))
    with pytest.raises(ValidationError):
        check_wire(local, {**utc, "operation_id": "duplicate"})


def test_current_source_cannot_also_be_background_or_have_competing_revisions():
    current = catalog().new_sources[0]
    item = operation("record_event", event=CONSENT)
    background = {"source_message_id": "m8", "source_part": "text", "revision": 1}
    with pytest.raises(ValueError):
        keys([item], catalog(background_sources=[background]))
    with pytest.raises(ValueError):
        keys([item], catalog(new_sources=[current, current.model_copy(update={"revision": 2})]))
