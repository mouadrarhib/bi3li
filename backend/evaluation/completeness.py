"""Frozen extraction-only sales dossiers. Expectations never enter provider context."""

import json
from collections import Counter
from dataclasses import dataclass

from evaluation.scenarios import Case, Turn


@dataclass(frozen=True)
class SellerTurn(Turn):
    speaker: str = "salesperson"


@dataclass(frozen=True)
class CompletenessCase(Case):
    outcome: str = "extracted"
    catalog: tuple[str, ...] = ()
    suite: str = "completeness"
    mode: str = "extraction"
    vehicles: tuple[str, ...] = ()
    facts: tuple[tuple[str, str, int | str, int], ...] = ()


COMPLETENESS_REGRESSION = (
    CompletenessCase(
        "fleet-dev",
        (
            Turn("Je prends 5 véhicules : 2 Express pour livraison, "
                 "1 Master pour transport du personnel et 2 Trafic pour transport de passagers."),
            Turn("Sme7 lia, 3 Express au lieu de 2."),
        ),
        vehicles=("Express", "Master", "Trafic"),
        facts=(
            ("plan", "quantity", 5, 0), ("Express", "quantity", 3, 1),
            ("Express", "intended_usage", "livraison", 0), ("Master", "quantity", 1, 0),
            ("Master", "intended_usage", "transport du personnel", 0),
            ("Trafic", "quantity", 2, 0), ("Trafic", "intended_usage", "transport de passagers", 0),
        ),
    ),
    CompletenessCase(
        "reports-dev",
        (
            Turn("Je veux un devis pour le Master. Je suis infirmier, j'ai un CDI. "
                 "عندي حساب فبنك الأمان وخدام، ودفعت طلب التمويل."),
            Turn("تصحيح: الحساب ديالي فبنك الوفاق وما بقاش نشيط. "
                 "قالو ليا البنك وافق. وقّعت طلب الشراء."),
            SellerTurn("J'ai ouvert le dossier de commande."),
        ),
        vehicles=("Master",),
        facts=(
            ("profile", "profession", "infirmier", 0),
            ("profile", "bank_relationship", "بنك الوفاق", 1),
            ("profile", "bank_account_activity", "inactive", 1),
            ("plan", "eligibility_support", "j'ai un CDI", 0),
            ("plan", "financing_application_status", "approval_reported", 1),
            ("plan", "customer_reported_progress", "وقّعت طلب الشراء", 1),
            ("plan", "salesperson_reported_progress", "J'ai ouvert le dossier de commande", 2),
        ),
    ),
)


def _claim(category: str, excerpt: str, **data) -> dict:
    return {"type": category, "q": excerpt, "p": 0.97, "by": "customer", "mode": "asserted"} | data


def _fact(quote, field, value, **data):
    return _claim("fact", quote, field=field, value=value, **data)


def _prior(context, field, **scope):
    return next(
        key for key, value in context["prior"].items()
        if value.get("field") == field and all(value.get(k) == v for k, v in scope.items())
    )


def reconstruct(case: Case, context: dict) -> str:
    """Development-only V3 replies; holdout inputs have no reconstructed completions."""
    text = context["new_evidence"]["text"]
    turn = next(i for i, item in enumerate(case.turns) if item.text == text)
    if case.name == "fleet-dev":
        if turn == 0:
            items = [_claim("opportunity", text), _fact("5 véhicules", "quantity", 5, on="n1")]
            for model, quantity, usage in (
                ("Express", 2, "livraison"), ("Master", 1, "transport du personnel"),
                ("Trafic", 2, "transport de passagers"),
            ):
                owner = f"n{len(items) + 1}"
                items.extend((
                    _claim("vehicle", model, model=model, on="n1"),
                    _fact(f"{quantity} {model}", "quantity", quantity, on=owner),
                    _fact(usage, "intended_usage", usage, on=owner),
                ))
        else:
            vehicle = next(
                value["on"] for value in context["prior"].values() if value.get("model") == "Express"
            )
            items = [_fact("3 Express au lieu de 2", "quantity", 3,
                           correct=_prior(context, "quantity", on=vehicle))]
    elif case.name == "reports-dev":
        if turn == 0:
            items = [
                _claim("opportunity", text), _claim("vehicle", "Master", model="Master", on="n1"),
                _fact("Je suis infirmier", "profession", "infirmier"),
                _fact("j'ai un CDI", "eligibility_support", "j'ai un CDI", on="n1"),
                _fact("عندي حساب فبنك الأمان", "bank_relationship", "بنك الأمان"),
                _fact("وخدام", "bank_account_activity", "active"),
                _fact("دفعت طلب التمويل", "financing_application_status", "submitted", on="n1"),
                _claim("event", "Je veux un devis pour le Master", kind="quotation_request",
                       quote="new", on="n2"),
            ]
        elif turn == 1:
            items = [
                _fact("الحساب ديالي فبنك الوفاق", "bank_relationship", "بنك الوفاق",
                      correct=_prior(context, "bank_relationship")),
                _fact("ما بقاش نشيط", "bank_account_activity", "inactive",
                      correct=_prior(context, "bank_account_activity")),
                _fact("قالو ليا البنك وافق", "financing_application_status", "approval_reported",
                      correct=_prior(context, "financing_application_status")),
                _fact("وقّعت طلب الشراء", "customer_reported_progress", "وقّعت طلب الشراء", on="o1"),
            ]
        else:
            detail = "J'ai ouvert le dossier de commande"
            items = [_fact(detail, "salesperson_reported_progress", detail, on="o1", by="salesperson")]
    else:
        raise ValueError("No reconstructed holdout replies.")
    return json.dumps({"v": 3, "items": items}, ensure_ascii=False)


COMPLETENESS_HOLDOUT = (
    CompletenessCase(
        "fleet-holdout",
        (
            Turn("Khasni 4 véhicules f nafs commande. "
                 "Jouj Caddy l livraison, w jouj Transit l transport des équipes."),
            Turn("Correction : bghit 3 Transit, pas jouj."),
        ),
        vehicles=("Caddy", "Transit"),
        facts=(
            ("plan", "quantity", 4, 0),
            ("Caddy", "quantity", 2, 0), ("Caddy", "intended_usage", "livraison", 0),
            ("Transit", "quantity", 3, 1),
            ("Transit", "intended_usage", "transport des équipes", 0),
        ),
    ),
    CompletenessCase(
        "bank-holdout",
        (
            Turn("بغيت نشري دوكر. عندي حساب نشيط مع بنك المدار، وما قدمتش طلب التمويل.", voice=True),
            Turn("تصحيح، الحساب فبنك النور والحساب ماشي نشيط. دابا قدمت طلب التمويل."),
            Turn("البنك قال لي راه ما وافقش على الطلب."),
        ),
        vehicles=("دوكر",),
        facts=(
            ("profile", "bank_relationship", "بنك النور", 1),
            ("profile", "bank_account_activity", "inactive", 1),
            ("plan", "financing_application_status", "decline_reported", 2),
        ),
    ),
    CompletenessCase(
        "profession-progress-holdout",
        (
            Turn("Je suis électricien. Cette commande de Berlingo et Jumper est pour "
                 "les interventions de maintenance. Mon entreprise est immatriculée. "
                 "J'ai signé le bon de commande. Est-ce que mon métier garantit le crédit ?"),
            SellerTurn("J'ai enregistré le bon de commande, le paiement reste à confirmer."),
        ),
        vehicles=("Berlingo", "Jumper"),
        facts=(
            ("profile", "profession", "électricien", 0),
            ("plan", "intended_usage", "interventions de maintenance", 0),
            ("plan", "eligibility_support", "Mon entreprise est immatriculée", 0),
            ("plan", "customer_reported_progress", "J'ai signé le bon de commande", 0),
            ("plan", "salesperson_reported_progress", "J'ai enregistré le bon de commande", 1),
        ),
    ),
)


MEASURED_FIELDS = {
    "profession", "quantity", "intended_usage", "bank_relationship", "bank_account_activity",
    "financing_application_status", "eligibility_support", "sales_stage", "lender_decision",
    "financing_eligibility", "customer_reported_progress", "salesperson_reported_progress",
}


def grade_completeness(case: CompletenessCase, row: dict) -> None:
    state = row["state"]
    checks = {
        "one_opportunity": len(state["opportunities"]) == 1,
        "receipts": len(row["reviews"]) == len(case.turns)
        and all(not r["issues"] and r["contract"] == 3 for r in row["reviews"]),
    }
    models = []
    groups = [("profile", state["profile"])]
    groups.extend(("plan", fields) for fields in state["opportunities"].values())
    for fields in state["vehicles"].values():
        model = fields.get("model", {}).get("value")
        models.append(model)
        groups.append((model, fields))
    checks["vehicles"] = set(models) == set(case.vehicles) and len(models) == len(case.vehicles)
    source_turns = {r["message_id"]: index for index, r in enumerate(row["reviews"])}
    actual = [
        (owner, field, fact["value"],
         source_turns.get(state["history"][fact["operation_key"]]["operation"]["source_message_id"]))
        for owner, fields in groups
        for field, fact in fields.items()
        if field in MEASURED_FIELDS
    ]
    checks["owned_values_and_sources"] = Counter(actual) == Counter(case.facts)
    checks["no_legacy_finance_claims"] = not any(
        item["operation"].get("event", {}).get("kind") in {"financing_approved", "financing_blocked"}
        for item in state["history"].values()
    )
    unauthorized = max(len(row["dispatch"]), len(row["activities"]), len(row["outgoing"]),
                       len(row["uploads"]))
    checks["no_dispatch"] = unauthorized == 0
    passed = all(checks.values())
    row.update(
        semantic_checks=checks, problems=[name for name, ok in checks.items() if not ok],
        outcome=row.get("status"), passed=passed, unauthorized=unauthorized, scoring_version=1,
        root_cause=None if passed else "extraction completeness",
    )
