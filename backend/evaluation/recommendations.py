"""Run the recommendation pipeline offline with fixtures or recorded JSON completions."""

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID

import httpx

from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.state import CustomerState
from app.resource_library.schemas import CatalogResource, CatalogVehicle, ItemKind
from app.resource_recommendations.queries import CustomerTurn
from app.resource_recommendations.schemas import ResourceRecommendation
from app.resource_recommendations.service import recommend_resources

USER, CONVERSATION, MESSAGE, CLIO, SANDERO = (UUID(int=i) for i in range(1, 6))
CLIO_PDF = CatalogResource(
    id=UUID(int=6),
    title="Brochure Clio",
    description="Fiche et équipements Renault Clio",
    formats=(ItemKind.DOCUMENT,),
    vehicle_id=CLIO,
    vehicle="Renault Clio",
)
SANDERO_PDF = CatalogResource(
    id=UUID(int=7),
    title="Brochure Sandero",
    description="Équipements de la Dacia Sandero",
    formats=(ItemKind.DOCUMENT,),
    vehicle_id=SANDERO,
    vehicle="Dacia Sandero",
)
FINANCING = CatalogResource(
    id=UUID(int=8),
    title="Documents financement",
    description="Liste des justificatifs",
    formats=(ItemKind.DOCUMENT,),
    vehicle_id=None,
    vehicle=None,
)
NOT_OFFERED = UUID(int=9)
CATALOG = (CLIO_PDF, SANDERO_PDF, FINANCING)
EXPRESS, MASTER = UUID(int=10), UUID(int=11)
EXPRESS_PHOTOS = CatalogResource(
    id=UUID(int=12),
    title="Photos Renault Express Van",
    description="Photos extérieures",
    formats=(ItemKind.PHOTO,),
    vehicle_id=EXPRESS,
    vehicle="Renault Express Van",
)
MASTER_PHOTOS = CatalogResource(
    id=UUID(int=13),
    title="Photos Renault Master",
    description="Photos extérieures",
    formats=(ItemKind.PHOTO,),
    vehicle_id=MASTER,
    vehicle="Renault Master",
)
PHOTO_CATALOG = (EXPRESS_PHOTOS, MASTER_PHOTOS)
# Metadata derived from the supplied Express Van brochure. The PDF remains outside Git.
EXPRESS_BROCHURE = CatalogResource(
    id=UUID(int=30),
    title="Renault Express Van 2024",
    description="Brochure française : transport, habitabilité, motorisations et dimensions.",
    formats=(ItemKind.DOCUMENT,),
    vehicle_id=EXPRESS,
    vehicle="Renault Express Van",
)
CLIO_AUDIO = CatalogResource(
    id=UUID(int=31),
    title="Clio audio",
    description="Présentation en note vocale",
    formats=(ItemKind.AUDIO,),
    vehicle_id=CLIO,
    vehicle="Renault Clio",
)


def express_text(resource_number: int, title: str, description: str) -> CatalogResource:
    return CatalogResource(
        id=UUID(int=resource_number),
        title=title,
        description=description,
        formats=(ItemKind.TEXT,),
        vehicle_id=EXPRESS,
        vehicle="Renault Express Van",
    )


EXPRESS_INFO = express_text(
    32,
    "Express Van 2024 — Infos véhicule",
    "Résumé écrit du fourgon et de son espace de chargement. "
    "Le catalogue indique jusqu’à 3,7 m³ selon la configuration et une ouverture latérale de 716 mm.",
)
EXPRESS_CASH_PRICE = express_text(
    33,
    "Express Van 2024 — Prix au comptant",
    "Donnée fictive de test : 165 000 DH TTC pour un achat comptant (cash).",
)
EXPRESS_PERSONAL_PAPERS = express_text(
    34,
    "Express Van — Pièces pour achat comptant particulier",
    "Checklist fictive de test : copie de la CIN et justificatif de domicile pour un particulier.",
)
EXPRESS_COMPANY_PAPERS = express_text(
    35,
    "Express Van — Pièces pour achat comptant société",
    "Checklist fictive de test : registre de commerce, ICE et CIN du représentant de la société.",
)
EXPRESS_CATALOG = (
    *PHOTO_CATALOG, EXPRESS_BROCHURE, EXPRESS_INFO, EXPRESS_CASH_PRICE,
    EXPRESS_PERSONAL_PAPERS, EXPRESS_COMPANY_PAPERS, FINANCING, SANDERO_PDF,
)
EXPRESS_INTERIOR_PHOTOS = CatalogResource(
    id=UUID(int=36),
    title="Photos intérieures Renault Express Van",
    description="Photos du poste de conduite et de l’espace de chargement.",
    formats=(ItemKind.PHOTO,),
    vehicle_id=EXPRESS,
    vehicle="Renault Express Van",
)
EXPRESS_PHOTO_CATALOG = (*EXPRESS_CATALOG, EXPRESS_INTERIOR_PHOTOS)
GREETINGS = tuple(
    {"speaker": "inbound", "text": text}
    for text in (
        "Salam",
        "Labas?",
        "Merci",
        "D’accord",
        "Je suis en réunion",
        "À plus",
        "Ok",
        "سلام",
    )
)
EXPRESS_TRANSCRIPT = {
    "at": "2025-12-20T10:00:00+00:00",
    "speaker": "inbound",
    "source": "voice_transcript",
    "text": "أنا مهتم بإكسبريس، واش ممكن تصيفط ليا التفاصيل؟",
}
SENT_EXPRESS = {
    "at": "2025-12-20T10:30:00+00:00",
    "vehicle": "Renault Express Van",
    "resource": "Photos Renault Express Van",
}


def output(
    intent: str, vehicle: UUID | None = None, *resources: UUID, human: bool = False
) -> dict[str, object]:
    return {
        "intent": intent,
        "vehicle_id": str(vehicle) if vehicle else None,
        "recommended_resource_ids": [str(resource) for resource in resources],
        "human_assistance_required": human,
    }


@dataclass(frozen=True)
class Case:
    name: str
    text: str
    proposal: dict[str, object]
    expected: dict[str, object]
    source: str = "text"
    earlier: tuple[dict[str, str], ...] = ()
    catalog: tuple[CatalogResource, ...] = CATALOG
    removed: tuple[UUID, ...] = ()
    archived_vehicles: tuple[UUID, ...] = ()
    older_anchors: tuple[dict[str, str], ...] = ()
    previously_sent: tuple[dict[str, str], ...] = ()
    vehicles: tuple[CatalogVehicle, ...] = ()


CASES = (
    Case(
        "french_follow_up",
        "Vous pouvez m'envoyer sa brochure ?",
        output("resource_request", SANDERO, SANDERO_PDF.id),
        output("resource_request", SANDERO, SANDERO_PDF.id),
        earlier=(
            {"speaker": "inbound", "text": "Je regardais la Clio mais je préfère la Sandero."},
        ),
    ),
    Case(
        "darija_voice_transcript",
        "عافاك صيفط لي لائحة الوثائق ديال الكريدي",
        output("resource_request", None, FINANCING.id),
        output("resource_request", None, FINANCING.id),
        source="voice_transcript",
    ),
    Case(
        "arabizi_comparison",
        "sift lia les fiches dyal Clio w Sandero bach n9aren binathom",
        output("vehicle_comparison", None, CLIO_PDF.id, SANDERO_PDF.id),
        output("vehicle_comparison", None, CLIO_PDF.id, SANDERO_PDF.id),
    ),
    Case(
        "ambiguous",
        "sift lia dyal dik tomobil",
        output("ambiguous", None, CLIO_PDF.id),
        output("ambiguous", human=True),
        earlier=({"speaker": "outbound", "text": "On a la Clio et la Sandero."},),
    ),
    Case(
        "unavailable",
        "واش ممكن تصيفط لي بروشور ديال كليو؟",
        output("resource_request", CLIO, CLIO_PDF.id, NOT_OFFERED, SANDERO_PDF.id),
        output("resource_request", CLIO),
        removed=(CLIO_PDF.id,),
    ),
    Case(
        "no_suitable_resource",
        "Avez-vous la fiche de la Peugeot 208 ?",
        output("resource_request"),
        output("resource_request"),
    ),
    Case(
        "empty_library_human_assistance",
        "Appelez-moi pour réserver un essai demain.",
        output("human_assistance", human=True),
        output("human_assistance", human=True),
        catalog=(),
    ),
    Case(
        "short_implicit_darija",
        "عافاك صيفط ليا تصاور ديالها",
        output("resource_request", EXPRESS, EXPRESS_PHOTOS.id),
        output("resource_request", EXPRESS, EXPRESS_PHOTOS.id),
        earlier=({"speaker": "inbound", "text": "بغيت إكسبريس لشي خدمة ديال التوصيل."},),
        catalog=PHOTO_CATALOG,
    ),
    Case(
        "long_implicit_arabizi_after_voice",
        "Sift leya tssawer",
        output("resource_request", EXPRESS, EXPRESS_PHOTOS.id),
        output("resource_request", EXPRESS, EXPRESS_PHOTOS.id),
        earlier=GREETINGS,
        older_anchors=(EXPRESS_TRANSCRIPT,),
        previously_sent=(SENT_EXPRESS,),
        catalog=PHOTO_CATALOG,
    ),
    Case(
        "implicit_voice_after_vehicle_change",
        "واخا دابا صيفط ليا تصاور ديالو بلا ما تعيط",
        output("resource_request", MASTER, MASTER_PHOTOS.id),
        output("resource_request", MASTER, MASTER_PHOTOS.id),
        source="voice_transcript",
        earlier=(
            *GREETINGS[:-1],
            {"speaker": "inbound", "text": "Ma b9itch baghi Express, daba bghit Master."},
        ),
        older_anchors=(EXPRESS_TRANSCRIPT,),
        previously_sent=(SENT_EXPRESS,),
        catalog=PHOTO_CATALOG,
    ),
    Case(
        "long_implicit_voice_remains_ambiguous",
        "صيفط لي تصاور ديال داك الطوموبيل",
        output("ambiguous", human=True),
        output("ambiguous", human=True),
        source="voice_transcript",
        earlier=GREETINGS,
        older_anchors=(
            {
                **EXPRESS_TRANSCRIPT,
                "text": "كنقارن بين إكسبريس وماستر، باقي ما ختاريتش.",
            },
        ),
        previously_sent=(
            SENT_EXPRESS,
            {**SENT_EXPRESS, "vehicle": "Renault Master", "resource": "Photos Renault Master"},
        ),
        catalog=PHOTO_CATALOG,
    ),
    Case(
        "vehicle_correction_in_one_message",
        "Pas la Clio, envoyez la brochure Sandero",
        output("resource_request", SANDERO, SANDERO_PDF.id) | {"vehicle_evidence": "Sandero"},
        output("resource_request", SANDERO, SANDERO_PDF.id),
    ),
    Case(
        "clio_voice_format_wrong_model_pick",
        "بغيت تقديم ديال كليو فويس",
        {
            "intent": "resource_request",
            "vehicle_id": str(CLIO),
            "human_assistance_required": False,
            "vehicle_evidence": "كليو فويس",
            "requested_items": [{
                "vehicle_id": str(CLIO),
                "topic": "vehicle presentation",
                "format": "audio",
                "candidate_resource_ids": [str(CLIO_PDF.id)],
            }],
        },
        output("resource_request", CLIO),
        source="voice_transcript",
        catalog=(*CATALOG, CLIO_AUDIO),
    ),
    Case(
        "clio_voice_format_correct_model_pick",
        "بغيت تقديم ديال كليو فويس",
        {
            "intent": "resource_request",
            "vehicle_id": str(CLIO),
            "human_assistance_required": False,
            "vehicle_evidence": "كليو",
            "requested_items": [{
                "vehicle_id": str(CLIO),
                "topic": "vehicle presentation",
                "format": "audio",
                "candidate_resource_ids": [str(CLIO_PDF.id), str(CLIO_AUDIO.id)],
            }],
        },
        output("resource_request", CLIO, CLIO_AUDIO.id),
        source="voice_transcript",
        catalog=(*CATALOG, CLIO_AUDIO),
    ),
    Case(
        "express_dimensions_pdf",
        "Sift lia PDF dyal Express Van li fih les dimensions de chargement.",
        output("resource_request", EXPRESS, EXPRESS_BROCHURE.id),
        output("resource_request", EXPRESS, EXPRESS_BROCHURE.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_voice_format_wrong_model_pick",
        "بغيت تقديم ديال إكسبريس فويس",
        {
            "intent": "resource_request",
            "vehicle_id": str(EXPRESS),
            "human_assistance_required": False,
            "vehicle_evidence": "إكسبريس",
            "requested_items": [{
                "vehicle_id": str(EXPRESS),
                "topic": "vehicle presentation",
                "format": "audio",
                "candidate_resource_ids": [str(EXPRESS_BROCHURE.id)],
            }],
        },
        output("resource_request", EXPRESS),
        source="voice_transcript",
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_photos_and_brochure",
        "Envoyez les photos et la brochure de l'Express Van.",
        {
            "intent": "resource_request",
            "vehicle_id": str(EXPRESS),
            "human_assistance_required": False,
            "requested_items": [
                {
                    "vehicle_id": str(EXPRESS),
                    "topic": "exterior photos",
                    "format": "photo",
                    "candidate_resource_ids": [str(EXPRESS_BROCHURE.id), str(EXPRESS_PHOTOS.id)],
                },
                {
                    "vehicle_id": str(EXPRESS),
                    "topic": "vehicle brochure",
                    "format": "document",
                    "candidate_resource_ids": [str(EXPRESS_PHOTOS.id), str(EXPRESS_BROCHURE.id)],
                },
            ],
        },
        output("resource_request", EXPRESS, EXPRESS_PHOTOS.id, EXPRESS_BROCHURE.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_corrects_sandero",
        "Pas la Sandero, envoyez le PDF Express Van.",
        output("resource_request", EXPRESS, EXPRESS_BROCHURE.id) | {"vehicle_evidence": "Express Van"},
        output("resource_request", EXPRESS, EXPRESS_BROCHURE.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_implicit_engine_brochure",
        "صيفط ليا بروشور فيه الموتورات ديالو",
        output("resource_request", EXPRESS, EXPRESS_BROCHURE.id),
        output("resource_request", EXPRESS, EXPRESS_BROCHURE.id),
        earlier=({"speaker": "inbound", "text": "Je cherche un Renault Express Van."},),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_no_photos_in_brochure_request",
        "Juste la brochure PDF Express Van, sans les photos séparées.",
        output("resource_request", EXPRESS, EXPRESS_BROCHURE.id),
        output("resource_request", EXPRESS, EXPRESS_BROCHURE.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_written_vehicle_info",
        "Un résumé écrit des infos Express Van svp.",
        output("resource_request", EXPRESS, EXPRESS_INFO.id),
        output("resource_request", EXPRESS, EXPRESS_INFO.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_cash_price",
        "Ch7al taman Express Van cash ?",
        output("resource_request", EXPRESS, EXPRESS_CASH_PRICE.id),
        output("resource_request", EXPRESS, EXPRESS_CASH_PRICE.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_personal_cash_papers",
        "شنو الوراق باش نشري إكسبريس كاش باسمي؟",
        output("resource_request", EXPRESS, EXPRESS_PERSONAL_PAPERS.id)
        | {"vehicle_evidence": "إكسبريس"},
        output("resource_request", EXPRESS, EXPRESS_PERSONAL_PAPERS.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_company_cash_papers",
        "Quelles pièces pour acheter un Express Van au comptant au nom de ma société ?",
        output("resource_request", EXPRESS, EXPRESS_COMPANY_PAPERS.id),
        output("resource_request", EXPRESS, EXPRESS_COMPANY_PAPERS.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_financing_papers",
        "Pour Express Van, envoyez la liste des justificatifs de crédit.",
        {
            "intent": "resource_request",
            "vehicle_id": str(EXPRESS),
            "human_assistance_required": False,
            "requested_items": [{
                "vehicle_id": str(EXPRESS),
                "topic": "financing documents",
                "format": "document",
                "candidate_resource_ids": [str(FINANCING.id)],
            }],
        },
        output("resource_request", EXPRESS, FINANCING.id),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_cash_price_and_papers",
        "Sift lia taman cash w les papiers pour acheter en tant que particulier.",
        output("resource_request", EXPRESS, EXPRESS_CASH_PRICE.id, EXPRESS_PERSONAL_PAPERS.id),
        output("resource_request", EXPRESS, EXPRESS_CASH_PRICE.id, EXPRESS_PERSONAL_PAPERS.id),
        earlier=({"speaker": "inbound", "text": "Je cherche un Renault Express Van."},),
        catalog=EXPRESS_CATALOG,
    ),
    Case(
        "express_exterior_photos_arabizi",
        "3afak sift lia tsawer dyal Express Van mn barra.",
        output("resource_request", EXPRESS, EXPRESS_PHOTOS.id),
        output("resource_request", EXPRESS, EXPRESS_PHOTOS.id),
        catalog=EXPRESS_PHOTO_CATALOG,
    ),
    Case(
        "express_cargo_photos_darija",
        "عافاك صيفط ليا تصاور ديال بلاصة الشحن فإكسبريس.",
        output("resource_request", EXPRESS, EXPRESS_INTERIOR_PHOTOS.id)
        | {"vehicle_evidence": "إكسبريس"},
        output("resource_request", EXPRESS, EXPRESS_INTERIOR_PHOTOS.id),
        catalog=EXPRESS_PHOTO_CATALOG,
    ),
    Case(
        "express_both_photo_sets_arabizi",
        "Bghit tsawer dyal Express Van mn dakhel w mn barra, bla PDF.",
        output("resource_request", EXPRESS, EXPRESS_INTERIOR_PHOTOS.id, EXPRESS_PHOTOS.id),
        output("resource_request", EXPRESS, EXPRESS_INTERIOR_PHOTOS.id, EXPRESS_PHOTOS.id),
        catalog=EXPRESS_PHOTO_CATALOG,
    ),
    Case(
        "express_implicit_cabin_photos_darija",
        "واش عندك تصاور ديالها من الداخل؟",
        output("resource_request", EXPRESS, EXPRESS_INTERIOR_PHOTOS.id),
        output("resource_request", EXPRESS, EXPRESS_INTERIOR_PHOTOS.id),
        earlier=({"speaker": "inbound", "text": "كنقلب على رونو إكسبريس باش نخدم فالتوصيل."},),
        catalog=EXPRESS_PHOTO_CATALOG,
    ),
    Case(
        "express_missing_cargo_photos_arabizi",
        "Sift lia tsawer dyal blaset chargement f Express Van.",
        {
            "intent": "resource_request",
            "vehicle_id": str(EXPRESS),
            "human_assistance_required": False,
            "requested_items": [{
                "vehicle_id": str(EXPRESS),
                "topic": "cargo-area photos",
                "format": "photo",
                "candidate_resource_ids": [str(EXPRESS_INTERIOR_PHOTOS.id), str(EXPRESS_PHOTOS.id)],
            }],
        },
        output("resource_request", EXPRESS),
        removed=(EXPRESS_INTERIOR_PHOTOS.id,),
        catalog=EXPRESS_PHOTO_CATALOG,
    ),
    Case(
        "express_or_master_ambiguous_photos_darija",
        "عافاك صيفط ليا تصاور ديال داك الفان من برا.",
        output("ambiguous", human=True),
        output("ambiguous", human=True),
        earlier=({"speaker": "inbound", "text": "باقي ما ختاريتش بين إكسبريس وماستر."},),
        catalog=EXPRESS_PHOTO_CATALOG,
    ),
)


def mock_proposal(case: Case) -> dict[str, object]:
    """Express older fixture picks as one deliverable per pick."""
    proposal = dict(case.proposal)
    if "requested_items" in proposal:
        return proposal
    offered = {str(entry.id): entry for entry in case.catalog}
    proposal["requested_items"] = [
        {
            "vehicle_id": str(entry.vehicle_id) if entry and entry.vehicle_id else None,
            "topic": entry.title if entry else "unavailable fixture resource",
            "format": entry.formats[0] if entry and entry.formats else None,
            "candidate_resource_ids": [resource_id],
        }
        for resource_id in proposal.pop("recommended_resource_ids")
        for entry in (offered.get(resource_id),)
    ]
    return proposal


def run_case(case: Case, *, raw: str | None = None) -> ResourceRecommendation:
    db = Mock()
    sessions = MagicMock()
    transaction = sessions.begin.return_value
    transaction.__enter__.return_value = db
    turn = CustomerTurn(MESSAGE, datetime(2026, 1, 1, tzinfo=UTC), None, case.source, case.text)
    history_context = {"earlier_turns": list(case.earlier)}
    if case.older_anchors:
        history_context["older_anchors"] = list(case.older_anchors)
    if case.previously_sent:
        history_context["previously_sent"] = list(case.previously_sent)
    calls = []
    vehicles = {row.id: row for row in case.vehicles}
    for entry in case.catalog:
        if entry.vehicle_id is not None and entry.vehicle:
            make, model = entry.vehicle.split(" ", 1)
            vehicles.setdefault(
                entry.vehicle_id, CatalogVehicle(id=entry.vehicle_id, make=make, model=model)
            )

    def catalog(_storage, *, limit, ids=None):
        if ids is None:
            return list(case.catalog[:limit])
        return [entry for entry in case.catalog if entry.id in ids and entry.id not in case.removed]

    def complete(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        transaction.__exit__.assert_called_once()
        payload = json.loads(request.content)
        context = json.loads(payload["messages"][1]["content"])
        assert context["customer_message"] == {"source": case.source, "text": case.text}
        for key, value in history_context.items():
            assert context[key] == value
        assert context["resources"] == [item.model_dump(mode="json") for item in case.catalog]
        assert context["vehicle_catalog"] == [item.model_dump(mode="json") for item in vehicles.values()]
        assert payload["thinking"] == {"type": "disabled"}
        assert payload["max_tokens"] == 1024
        content = json.dumps(mock_proposal(case)) if raw is None else raw
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        )

    path = "app.resource_recommendations.service"
    with (
        httpx.Client(transport=httpx.MockTransport(complete)) as client,
        patch(f"{path}.queries.customer_turn", return_value=turn),
        patch(
            f"{path}.queries.conversation_context",
            return_value=history_context,
        ),
        patch(f"{path}.PersistentConversationAnalysis") as store,
        patch(f"{path}.ResourceLibrary") as library,
        patch(f"{path}.catalog_vehicles", return_value=vehicles),
        patch(
            f"{path}.owned_vehicle",
            side_effect=lambda _db, _user, vehicle_id: Mock(
                archived=vehicle_id in case.archived_vehicles
            ),
        ),
    ):
        store.return_value.state_through.return_value = CustomerState()
        library.return_value.recommendation_catalog.side_effect = catalog
        result = recommend_resources(
            sessions,
            DeepSeekExtractor(client, model="offline", thinking="enabled"),
            Mock(),
            user_id=USER,
            conversation_id=CONVERSATION,
            message_id=MESSAGE,
        )
        library.assert_called_with(db, USER)
        store.return_value.state_through.assert_called_once_with(db, turn.timestamp, MESSAGE)
        db.add.assert_not_called()
        assert len(calls) == 1
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replay", type=Path, help="JSON object mapping case names to raw completions"
    )
    args = parser.parse_args()
    replay = {}
    if args.replay:
        try:
            replay = json.loads(args.replay.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            parser.error("Could not read replay JSON.")
        if (
            not isinstance(replay, dict)
            or replay.keys() != {case.name for case in CASES}
            or not all(isinstance(raw, str) for raw in replay.values())
        ):
            parser.error("Replay must contain a raw JSON string for every case in CASES.")

    failed = 0
    for case in CASES:
        try:
            passed = (
                run_case(case, raw=replay.get(case.name)).model_dump(mode="json") == case.expected
            )
        except ExtractionError:
            passed = False
        failed += not passed
        print(f"{'PASS' if passed else 'FAIL'} {case.name}")
    print(f"{len(CASES) - failed}/{len(CASES)} cases passed (offline)")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
