"""Hand-authored provider responses for development cases only."""

import json

from evaluation.completeness import _claim, _fact, _prior
from evaluation.fiche_cases import FicheCase


def fleet(turn: int, context: dict) -> list[dict]:
    if turn == 1:
        return [
            _fact("smiti Yassine Amrani", "first_name", "Yassine"),
            _fact("smiti Yassine Amrani", "last_name", "Amrani"),
            _fact("sakn f Kénitra", "city", "Kénitra"),
        ]
    if turn == 2:
        return [
            _claim("opportunity", "Pour mon entreprise, je veux 2 Express"),
            _claim("vehicle", "Express", model="Express", on="n1"),
            _fact("2 Express", "quantity", 2, on="n2"),
            _fact("version Confort", "trim", "Confort", on="n2"),
            _fact("pour la livraison", "intended_usage", "livraison", on="n2"),
            _claim("vehicle", "Master", model="Master", on="n1"),
            _fact("1 Master", "quantity", 1, on="n6"),
            _fact(
                "pour le transport du personnel",
                "intended_usage",
                "transport du personnel",
                on="n6",
            ),
        ]
    if turn == 3:
        return [
            _fact(
                "Budget maximum de la commande : 480 000 DH",
                "budget_max",
                480000,
                currency="MAD",
                on="o1",
            ),
            _fact("je veux un crédit", "payment_method", "financing", on="v1", owner_level="vehicle"),
            _fact("48 mois", "financing_duration", 48, on="v1"),
            _fact("35 000 DH d'apport", "down_payment", 35000, currency="MAD", on="v1"),
        ]
    if turn == 4:
        return [
            _fact(
                "3 Express au lieu de 2",
                "quantity",
                3,
                correct=_prior(context, "quantity", on="v1"),
            )
        ]
    return [
        _claim("opportunity", "Pour un autre achat, rien à voir avec la flotte"),
        _claim("vehicle", "Duster", model="Duster", on="n1"),
        _fact("pour ma famille", "intended_usage", "ma famille", on="n2", owner_level="vehicle"),
        _fact("je paie comptant", "payment_method", "cash", on="n2", owner_level="purchase"),
    ]


def finance(turn: int, context: dict) -> list[dict]:
    if turn == 1:
        return [
            _fact("اسمي ليلى", "first_name", "ليلى"),
            _fact("أعمل ممرضة", "profession", "ممرضة"),
            _fact("في بنك المدار", "bank_relationship", "بنك المدار"),
            _fact("عندي حساب نشيط", "bank_account_activity", "active"),
        ]
    if turn == 2:
        return [
            _claim("opportunity", "بغيت نشري دوكر"),
            _claim("vehicle", "دوكر", model="دوكر", on="n1"),
            _fact(
                "عندي عقد دائم", "eligibility_support", "عندي عقد دائم", on="n2",
                owner_level="purchase", document_type="employment_contract",
                document_status="reported_available",
            ),
            _fact("بغيت ناخدو بالكريدي", "payment_method", "financing", on="n2", owner_level="purchase"),
        ]
    if turn == 3:
        return [
            _fact("قدمت طلب التمويل", "financing_application_status", "submitted", on="o1"),
            _claim("event", "أنا جاهزة للشراء", kind="ready_to_purchase", on="o1"),
            _claim("event", "خصني الطوموبيل فهاذ السيمانة", kind="within_7_days", on="v1", owner_level="purchase"),
        ]
    if turn == 4:
        detail = "J'ai signé le bon de commande"
        return [
            _fact(
                "Le prêteur m'a dit que ma demande a été acceptée",
                "financing_application_status",
                "approval_reported",
                correct=_prior(context, "financing_application_status"),
            ),
            _fact(detail, "customer_reported_progress", detail, on="o1"),
        ]
    detail = "J'ai enregistré le bon de commande"
    return [_fact(detail, "salesperson_reported_progress", detail, on="o1", by="salesperson")]


def conflict(turn: int, context: dict) -> list[dict]:
    if turn == 1:
        return [_fact("Smiti Nabil", "first_name", "Nabil"), _fact("sakn f Salé", "city", "Salé")]
    if turn == 2:
        return [_fact("J'habite à Rabat", "city", "Rabat", revision_basis="assertion")]
    if turn == 3:
        return [
            _fact(
                "Correction : j'habite à Témara, pas à Salé",
                "city",
                "Témara",
                revision_basis="correction",
                correct=_prior(context, "city", value="Salé"),
            )
        ]
    if turn == 4:
        return [
            _fact(
                "العنوان ديال السكن تبدل: دابا ساكن فالمحمدية",
                "city",
                "المحمدية",
                correct=_prior(context, "city", value="Témara"),
            )
        ]
    return []


def residence_change(turn: int, context: dict) -> list[dict]:
    if turn == 1:
        return [_fact("Je vis à Sefrou.", "city", "Sefrou")]
    if turn == 2:
        return [_fact("أنا ساكن فمكناس.", "city", "مكناس")]
    if turn == 3:
        return [
            _fact(
                "Sefrou était une erreur : je vis à Fès.",
                "city",
                "Fès",
                revision_basis="correction",
                correct=_prior(context, "city", value="Sefrou"),
            )
        ]
    return [
        _fact(
            "انتقلت من Fès ووليت ساكن فإفران.",
            "city",
            "إفران",
            revision_basis="move",
            correct=_prior(context, "city", value="Fès"),
        )
    ]


def scoped_terms_change(turn: int, context: dict) -> list[dict]:
    if turn == 1:
        return [
            _claim("opportunity", "J'hésite entre le Caddy et le Transit pour le même achat."),
            _claim("vehicle", "le Caddy et le Transit", model="Caddy", on="n1"),
            _claim("vehicle", "le Caddy et le Transit", model="Transit", on="n1"),
            _fact("Budget maximum 230 000 DH", "budget_max", 230000, currency="MAD", on="n1"),
            _fact("Apport Caddy 20 000 DH", "down_payment", 20000, currency="MAD", on="n2"),
            _fact("apport Transit 30 000 DH", "down_payment", 30000, currency="MAD", on="n3"),
        ]
    if turn in (2, 3):
        caddy = next(
            entry["on"] for entry in context["prior"].values() if entry.get("model") == "Caddy"
        )
    if turn == 2:
        return [
            _fact(
                "Pour le Caddy, mon apport est de 25 000 DH.",
                "down_payment",
                25000,
                currency="MAD",
                on=caddy,
            )
        ]
    if turn == 3:
        return [
            _fact(
                "Correction : apport Caddy 28 000 DH, pas 20 000 DH.",
                "down_payment",
                28000,
                currency="MAD",
                correct=_prior(context, "down_payment", on=caddy, value=20000),
            )
        ]
    return [
        _fact(
            "J'ai augmenté le budget maximum de tout le projet à 250 000 DH.",
            "budget_max",
            250000,
            currency="MAD",
            correct=_prior(context, "budget_max", on="o1"),
        )
    ]


def sales_workflow(turn: int, context: dict) -> list[dict]:
    if turn == 1:
        return [
            _fact("Je m'appelle Lina", "first_name", "Lina"),
            _claim("opportunity", "Je veux une Clio"),
            _claim("vehicle", "Clio", model="Clio", on="n2"),
            _fact("je paie comptant", "payment_method", "cash", on="n2"),
            _claim(
                "event",
                "Quel est le délai de livraison ?",
                kind="unanswered_question",
                on="n3",
                mode="question",
                content="Quel est le délai de livraison ?",
            ),
        ]
    if turn == 2:
        return [_claim("event", "Appelez-moi.", kind="call_requested")]
    return [_claim("event", "ne m'appelez plus", kind="call_refused")]


def reconstruct(case: FicheCase, context: dict) -> str:
    fixtures = {
        "fiche-fleet-dev": fleet,
        "fiche-finance-dev": finance,
        "fiche-conflict-dev": conflict,
        "fiche-residence-change-dev": residence_change,
        "fiche-scoped-terms-change-dev": scoped_terms_change,
        "fiche-sales-workflow-dev": sales_workflow,
    }
    turn = next(
        i for i, item in enumerate(case.turns, 1) if item.text == context["new_evidence"]["text"]
    )
    return json.dumps({"v": 3, "items": fixtures[case.name](turn, context)}, ensure_ascii=False)
