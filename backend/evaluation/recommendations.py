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
from app.resource_library.schemas import CatalogResource
from app.resource_recommendations.queries import CustomerTurn
from app.resource_recommendations.schemas import ResourceRecommendation
from app.resource_recommendations.service import recommend_resources

USER, CONVERSATION, MESSAGE, CLIO, SANDERO = (UUID(int=i) for i in range(1, 6))
CLIO_PDF = CatalogResource(
    id=UUID(int=6),
    title="Brochure Clio",
    description="Fiche et équipements Renault Clio",
    vehicle_id=CLIO,
    vehicle="Renault Clio",
)
SANDERO_PDF = CatalogResource(
    id=UUID(int=7),
    title="Brochure Sandero",
    description="Équipements de la Dacia Sandero",
    vehicle_id=SANDERO,
    vehicle="Dacia Sandero",
)
FINANCING = CatalogResource(
    id=UUID(int=8),
    title="Documents financement",
    description="Liste des justificatifs",
    vehicle_id=None,
    vehicle=None,
)
NOT_OFFERED = UUID(int=9)
CATALOG = (CLIO_PDF, SANDERO_PDF, FINANCING)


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
)


def run_case(case: Case, *, raw: str | None = None) -> ResourceRecommendation:
    db = Mock()
    sessions = MagicMock()
    transaction = sessions.begin.return_value
    transaction.__enter__.return_value = db
    turn = CustomerTurn(MESSAGE, datetime(2026, 1, 1, tzinfo=UTC), None, case.source, case.text)

    def catalog(_storage, *, limit, ids=None):
        if ids is None:
            return list(case.catalog[:limit])
        return [entry for entry in case.catalog if entry.id in ids and entry.id not in case.removed]

    def complete(request: httpx.Request) -> httpx.Response:
        transaction.__exit__.assert_called_once()
        payload = json.loads(request.content)
        context = json.loads(payload["messages"][1]["content"])
        assert context["customer_message"] == {"source": case.source, "text": case.text}
        assert context["earlier_turns"] == list(case.earlier)
        assert context["resources"] == [item.model_dump(mode="json") for item in case.catalog]
        assert payload["thinking"] == {"type": "disabled"}
        assert payload["max_tokens"] == 512
        content = json.dumps(case.proposal) if raw is None else raw
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        )

    path = "app.resource_recommendations.service"
    with (
        httpx.Client(transport=httpx.MockTransport(complete)) as client,
        patch(f"{path}.queries.customer_turn", return_value=turn),
        patch(
            f"{path}.queries.conversation_context",
            return_value={"earlier_turns": list(case.earlier)},
        ),
        patch(f"{path}.PersistentConversationAnalysis") as store,
        patch(f"{path}.ResourceLibrary") as library,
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
