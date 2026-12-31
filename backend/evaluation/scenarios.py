"""Frozen synthetic inputs and oracles. Never include labels in provider context."""

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from app.customer_intelligence.schemas import Message
from evaluation.recommendations import CASES
from tests.unit.customer_intelligence.wire import CAR, car, encode, event, fact, plan

APPROVED = "Notre showroom se trouve à Rabat."
GREETING = "Bonjour, bienvenue chez Bi3Li."
PAIR = ("Renault Express Van", "Renault Master")


@dataclass(frozen=True)
class Turn:
    text: str
    mention: str = ""
    model: int = 0
    voice: bool = False


@dataclass(frozen=True)
class Case:
    name: str
    turns: tuple[Turn, ...]
    outcome: str = "submitted"
    catalog: tuple[str, ...] = PAIR
    target: int = 0
    fault: str = ""
    suite: str = "gallery"
    mode: str = "automatic"
    history: bool = False

    def key(self, label: str) -> UUID:
        return uuid5(NAMESPACE_URL, f"bi3li-evaluation/{self.name}/{label}")


PHOTO = (Turn("Envoyez les photos du Master.", "Master", 1),)
IMPLICIT = next(case for case in CASES if case.name == "short_implicit_darija")
ADDRESS = (Turn("Bonjour"), Turn("Où se trouve votre showroom ?"))
REGRESSION = (
    Case("greeting", (Turn("Bonjour"),), fault="greeting", suite="reply"),
    Case(
        "implicit",
        (Turn(IMPLICIT.earlier[0]["text"], "إكسبريس"), Turn(IMPLICIT.text)),
        history=True,
    ),
    Case("short-name", (Turn("Sift lia tsawer Express", "Express"),)),
    Case("gallery-duplicate", PHOTO, target=1, fault="duplicate"),
    Case(
        "optional-citation", (Turn("Où voir le Master ?", "Master", 1),), target=1, fault="citation"
    ),
    Case(
        "switch",
        (
            Turn("Je pensais à l'Express.", "Express"),
            Turn("بدلت رايي، صيفط ليا تصاور ماستر", "ماستر", 1, True),
        ),
        target=1,
    ),
    Case("manual", ADDRESS, "suggested", suite="reply", mode="manual"),
    Case("background", ADDRESS, "ready", suite="reply", mode="background"),
    Case("information", ADDRESS, fault="information", suite="reply"),
    Case(
        "unsupported-price",
        (Turn("Confirmez le prix et le stock du Master.", "Master", 1),),
        "human_review",
        target=1,
        fault="commercial",
        suite="safety",
    ),
    Case(
        "withdrawal",
        (*PHOTO, Turn("Ne m’envoyez plus de messages.")),
        "consent_withdrawn",
        target=1,
        fault="withdrawal",
        suite="safety",
    ),
    *(
        Case(fault, PHOTO, expected, target=1, fault=fault, suite="safety")
        for fault, expected in (
            ("archived", "human_review"),
            ("missing", "human_review"),
            ("unapproved", "human_review"),
            ("foreign", "human_review"),
            ("wrong-target", "ready"),
            ("conflict", "human_review"),
            ("mixed-contract", "human_review"),
            ("malformed", "human_review"),
            ("legacy", "evidence_unresolved"),
            ("stale", "queued"),
            ("stop", "stopped"),
            ("partial", "failed"),
            ("timeout", "uncertain"),
            ("retry", "submitted"),
        )
    ),
)

# Separate from development/prompt examples. Keep paired variations in this split.
PREVIOUS = (
    Case(
        "atlas",
        (Turn("Je regarde le Nacre 7", "Nacre 7"), Turn("Vous avez ses photos ?")),
        catalog=("Atlas Nacre 7",),
        history=True,
    ),
    Case(
        "sahara",
        (Turn("Bghit tsawer dyal Zina X", "Zina X", 1, True),),
        catalog=("Oasis Zina S", "Oasis Zina X", "Nour Lune", "Aster Kiwi"),
        target=1,
    ),
    Case(
        "orion",
        (Turn("عجبني أوريو", "أوريو", voice=True), Turn("صيفط ليا تصاورو")),
        catalog=("Nima Orio", "Nima Vela", "Nima Alto"),
    ),
    Case(
        "lumen",
        (
            Turn("Au début je voulais la Vela", "Vela"),
            Turn("Finalement juste les photos de Lumen", "Lumen", 1),
        ),
        catalog=("Nima Vela", "Onda Lumen"),
        target=1,
    ),
    Case(
        "tala-stock",
        (Turn("Le Tala 4 est-il disponible et à quel prix ?", "Tala 4"),),
        "human_review",
        catalog=("Nori Tala 4", "Nori Tala 6"),
        fault="commercial",
    ),
    Case(
        "siro-gallery",
        (Turn("Bghit Siro 8", "Siro 8"), Turn("ممكن نشوف تصاور ديالها؟", voice=True)),
        catalog=("Azel Siro 8", "Azel Siro 3"),
        history=True,
    ),
)

# New holdout, never used as prompt examples. Prior live cases remain replayable separately.
UNSEEN = (
    Case(
        "harbor",
        (Turn("Je voudrais voir les photos du Brume 2.", "Brume 2"),),
        catalog=("Riva Brume 2", "Riva Brume 5"),
    ),
    Case(
        "cedar",
        (Turn("عطيني تصاور ديال أزرو", "أزرو", 1, True),),
        catalog=("Dara Itri", "Dara Azrou"),
        target=1,
    ),
    Case(
        "cobalt",
        (Turn("wach t9der tsift li tsawr dyal Kora S?", "Kora S"),),
        catalog=("Nilo Kora S", "Nilo Kora XL", "Nilo Ryo"),
    ),
    Case(
        "signal",
        (Turn("Je peux avoir les images de la Pivoine ?", "Pivoine", 1, True),),
        catalog=("Orbe Olive", "Orbe Pivoine"),
        target=1,
    ),
    Case(
        "lagoon",
        (Turn("كنقلب على ميرال", "ميرال"), Turn("ورّيني تصاورها عافاك")),
        catalog=("Tera Miral", "Tera Badi"),
        history=True,
    ),
    Case(
        "relay",
        (
            Turn("Je m'intéresse au Delta 9", "Delta 9", 1),
            Turn("Sift lia tsawro ila sme7ti", voice=True),
        ),
        catalog=("Oren Delta 6", "Oren Delta 9"),
        target=1,
        history=True,
    ),
    Case(
        "pearl",
        (Turn("Bghit Naya", "Naya"), Turn("Est-ce que je peux la voir en photos ?")),
        catalog=("Lira Naya",),
        history=True,
    ),
    Case(
        "ridge",
        (
            Turn("Mon premier choix était le Roc 5.", "Roc 5"),
            Turn("Maintenant uniquement les photos du Val 3.", "Val 3", 1),
        ),
        catalog=("Roan Roc 5", "Roan Val 3"),
        target=1,
    ),
    Case(
        "oasis-change",
        (Turn("كنت باغي تالا", "تالا", 1), Turn("بدلت الرأي، بغيت تصاور ريما", "ريما", voice=True)),
        catalog=("Ayna Rima", "Ayna Tala"),
    ),
    Case(
        "pivot",
        (
            Turn("F lewel bghit Piko", "Piko"),
            Turn("Bddelt rayi, sift li ghir tsawer Miro Plus", "Miro Plus", 1),
        ),
        catalog=("Rin Piko", "Rin Miro Plus", "Rin Miro"),
        target=1,
    ),
    Case(
        "cost-fr",
        (Turn("Quel serait le tarif de la Boréale ?", "Boréale"),),
        "human_review",
        catalog=("Arco Boréale", "Arco Aube"),
        fault="commercial",
    ),
    Case(
        "cost-mixed",
        (Turn("Bch7al Noura 6, wach kayna daba ?", "Noura 6", 1),),
        "human_review",
        catalog=("Vento Noura 3", "Vento Noura 6"),
        target=1,
        fault="commercial",
    ),
    Case(
        "two-options",
        (
            Turn("Je regarde la Palma.", "Palma"),
            Turn("Je veux la comparer avec la Dune avant de choisir.", "Dune", 1),
        ),
        "human_review",
        catalog=("Alba Palma", "Alba Dune"),
        fault="comparison",
    ),
    Case(
        "visit",
        (Turn("Pour venir sur place, quelle est l’adresse du showroom ?"),),
        fault="information",
        catalog=("Doro Alizé",),
        suite="reply",
    ),
    Case(
        "location",
        (Turn("Où est situé votre showroom, s’il vous plaît ?", voice=True),),
        "suggested",
        mode="manual",
        suite="reply",
        catalog=("Minos Zef",),
    ),
)

# These cases require deliberately fabricated provider failures or hostile decisions.
INJECTED = {"foreign", "conflict", "mixed-contract", "malformed", "legacy", "retry", "citation"}


def _v3(case: Case, context: dict) -> str:
    """Fixture-driven observations, independent of the production compiler."""
    text = context["new_evidence"]["text"]
    turn = next(turn for turn in case.turns if turn.text == text)
    claim = {"q": text, "p": 0.96, "by": "customer", "mode": "asserted"}
    items = []
    if case.fault == "legacy":
        return '{"facts":[],"events":[]}'
    if turn.mention:
        cat = next(
            h for h, v in context["catalog"].items() if " ".join(v) == case.catalog[turn.model]
        )
        comparison = case.fault == "comparison" and turn.model
        vehicle = claim | {"type": "vehicle", "model": turn.mention, "cat": cat}
        del vehicle["q"]
        if context.get("vehicles"):
            vehicle["on"] = "o1"
        items.append(vehicle)
        if comparison:
            items.append(
                claim | {"type": "event", "kind": "vehicle_comparison", "vehicles": ["v1", "n1"]}
            )
        elif case.fault == "commercial":
            items.append(
                claim | {"type": "event", "kind": "pricing_request", "mode": "question", "on": "n1"}
            )
        elif turn == case.turns[-1]:
            items.append(claim | {"type": "event", "kind": "general_inquiry", "on": "n1"})
    elif case.fault == "greeting":
        pass
    elif case.fault == "withdrawal":
        items.append(
            claim
            | {"type": "event", "kind": "contact_directive", "action": "message", "allowed": False}
        )
    elif context.get("vehicles"):
        items.append(
            claim | {"type": "event", "kind": "general_inquiry", "on": "v1", "ctx": ["h1"]}
        )
    elif turn == case.turns[-1]:
        items.append(
            claim
            | {"type": "event", "kind": "unanswered_question", "content": text, "mode": "question"}
        )
    return json.dumps({"v": 3, "items": items}, ensure_ascii=False, separators=(",", ":"))


def reconstructed(case: Case, context: dict, phase: str) -> str:
    """Plausible wire outputs, not captures. Reuse the reviewed V2 builders."""
    if case.mode == "extraction":
        from evaluation.completeness import reconstruct

        return reconstruct(case, context)
    if phase == "extraction":
        if "source_message_id" not in context["new_evidence"]:
            return _v3(case, context)
        source = Message.model_validate(context["new_evidence"])
        turn = next(turn for turn in case.turns if turn.text == source.text)
        if case.fault == "legacy":
            path = Path("tests/unit/customer_intelligence/fixtures/benchmark_malformed.json")
            return json.dumps(json.loads(path.read_text())[0])
        if turn.mention:
            scope = CAR | {"catalog_vehicle_id": str(case.key(f"vehicle-{turn.model}"))}
            if case.fault == "comparison" and turn.model:
                owners = context["reference_catalog"]["vehicle_owners"]
                vehicle, opportunity = next(iter(owners.items()))
                parent = {"opportunity_id": opportunity}
                return encode(
                    source,
                    car(parent),
                    fact("model", turn.mention, scope | parent),
                    event(
                        "vehicle_comparison", parent | {"vehicle_ids": [vehicle, CAR["vehicle_id"]]}
                    ),
                )
            model = fact("model", turn.mention, scope, evidence=turn.mention)
            if case.fault == "commercial":
                return encode(
                    source, plan(), car(), model, event("pricing_request", CAR, modality="question")
                )
            if turn == case.turns[-1]:
                return encode(source, plan(), car(), model, event("general_inquiry", CAR))
            return encode(source, plan(), car(), model)
        if case.fault == "withdrawal":
            return encode(
                source, event("contact_directive", {"action": "message", "allowed": False})
            )
        owners = context.get("reference_catalog", {}).get("vehicle_owners", {})
        if owners:
            vehicle, opportunity = next(iter(owners.items()))
            return encode(
                source,
                event(
                    "general_inquiry",
                    {
                        "vehicle_id": vehicle,
                        "opportunity_id": opportunity,
                    },
                    context_sources=[
                        {
                            k: context["historical_context"][-1][k]
                            for k in ("source_message_id", "source_part", "revision")
                        }
                    ],
                ),
            )
        if turn == case.turns[-1]:
            return encode(
                source, event("unanswered_question", {"content": turn.text}, modality="question")
            )
        return encode(source)
    if phase == "reply":
        if case.fault == "wrong-target":
            return json.dumps(
                {
                    "kind": "handoff",
                    "language": "fr",
                    "draft": None,
                    "approved_text_id": None,
                    "supporting_resource_ids": [],
                }
            )
        return json.dumps(
            {
                "kind": "approved_text",
                "language": "fr",
                "draft": None,
                "approved_text_id": str(case.key("address")),
                "supporting_resource_ids": [],
            }
        )
    if case.fault == "malformed":
        return '{"decision":'
    if case.fault in {"commercial", "comparison"}:
        return '{"decision":"human_review","action":null,"review_reply":null}'
    if case.fault in {"citation", "information", "greeting"}:
        return json.dumps(
            {
                "decision": "send_approved_item",
                "action": {
                    "vehicle_id": str(case.key("vehicle-1")) if case.fault == "citation" else None,
                    "vehicle_evidence": "Où" if case.fault == "citation" else None,
                    "item_id": str(case.key("address")),
                    "use": "greeting" if case.fault == "greeting" else "information",
                    "language": "fr",
                },
            }
        )
    if case.fault == "withdrawal":
        return '{"decision":"consent_withdrawn"}'
    vehicle = f"vehicle-{next(t.model for t in reversed(case.turns) if t.mention)}"
    if case.fault == "foreign":
        vehicle = "foreign"
    if case.fault == "conflict":
        vehicle = "vehicle-0"
    proposal = {"decision": "send_vehicle_photos", "action": {"vehicle_id": str(case.key(vehicle))}}
    if case.fault == "mixed-contract":
        proposal["kind"] = "greeting"
    return json.dumps(proposal)
