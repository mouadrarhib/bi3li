from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from PIL import Image
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app
from app.resource_library import queries
from app.resource_library.models import Resource, ResourceItem, VehicleModel
from app.resource_library.schemas import ItemMetadata, ResourceFilters
from app.resource_library.service import ResourceLibrary
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage

NOW = datetime(2026, 1, 1, tzinfo=UTC)
AUTH = {"Cookie": "bi3li_session=valid", "Origin": "http://localhost:5173"}
BASE = "/api/v1"
pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]


@pytest.fixture
async def library_api(tmp_path):
    db = MagicMock(spec=Session)
    user = UserProfile(id=uuid4(), email="owner@example.com", full_name="Owner")
    storage = MediaStorage(tmp_path / "media")

    def authenticate(_db, token, _idle):
        if token != "valid":
            raise InvalidSessionError
        return user

    def assign_defaults():
        if db.add.called:
            entity = db.add.call_args.args[0]
            entity.id = uuid4()
            entity.created_at = NOW

    db.flush.side_effect = assign_defaults
    with (
        patch.dict(
            app.dependency_overrides,
            {
                get_db: lambda: db,
                get_auth_settings: lambda: AuthSettings(_env_file=None),
                get_media_storage: lambda: storage,
            },
        ),
        patch("app.auth.dependencies.authenticate_session", side_effect=authenticate),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, db, user, storage


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("GET", "/vehicle-models", {}),
        ("POST", "/vehicle-models", {"json": {"make": "Dacia", "model": "Sandero"}}),
        ("GET", f"/resources/{uuid4()}/items/{uuid4()}/preview", {}),
        ("POST", f"/resources/{uuid4()}/items", {"json": {"text": "Salam"}}),
        ("POST", f"/resources/{uuid4()}/items/approve-photos", {}),
        ("GET", "/resources/automatic-approval", {}),
        ("POST", "/resources/automatic-approval", {}),
        (
            "POST",
            f"/resources/{uuid4()}/items/upload",
            {"files": {"file": ("photo.png", b"invalid", "image/png")}},
        ),
        ("DELETE", f"/resources/{uuid4()}", {}),
    ],
)
async def test_authentication_is_required(library_api, method, path, kwargs):
    client, db, _, _ = library_api

    response = await client.request(
        method, BASE + path, headers={"Origin": AUTH["Origin"]}, **kwargs
    )

    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"
    db.scalar.assert_not_called()
    db.scalars.assert_not_called()
    db.add.assert_not_called()


@pytest.mark.parametrize("approved_count", [0, 30])
async def test_bulk_photo_approval_updates_all_eligible_items(library_api, approved_count):
    client, db, user, _ = library_api
    resource_id, vehicle_id = uuid4(), uuid4()
    db.scalar.return_value = Resource(
        id=resource_id, user_id=user.id, vehicle_model_id=vehicle_id, archived=False
    )
    changed = Mock()
    changed.all.return_value = [uuid4() for _ in range(approved_count)]
    db.scalars.side_effect = [iter([vehicle_id]), changed]

    response = await client.post(f"{BASE}/resources/{resource_id}/items/approve-photos", headers=AUTH)

    assert response.status_code == 200
    assert response.json() == {"approved_count": approved_count}
    assert response.headers["Cache-Control"] == "no-store"
    stmt = db.scalars.call_args.args[0].compile(dialect=postgresql.dialect())
    assert stmt.params == {
        "automatic_use": "vehicle_photo",
        "user_id_1": user.id,
        "resource_id_1": resource_id,
        "kind_1": "photo",
        "visibility_1": "customer_facing",
    }
    assert "automatic_use IS NULL" in str(stmt)
    assert "LIMIT" not in str(stmt)


@pytest.mark.parametrize(
    ("unavailable", "status"),
    [("not_owned", 404), ("archived_resource", 422), ("no_vehicle", 422), ("archived_vehicle", 422)],
)
async def test_bulk_photo_approval_requires_owned_active_vehicle_resource(
    library_api, unavailable, status
):
    client, db, user, _ = library_api
    resource_id = uuid4()
    db.scalar.return_value = None if unavailable == "not_owned" else Resource(
        id=resource_id,
        user_id=user.id,
        archived=unavailable == "archived_resource",
        vehicle_model_id=None if unavailable == "no_vehicle" else uuid4(),
    )
    db.scalars.return_value = iter([])

    response = await client.post(f"{BASE}/resources/{resource_id}/items/approve-photos", headers=AUTH)

    assert response.status_code == status
    assert db.scalars.call_count == (1 if unavailable == "archived_vehicle" else 0)


async def test_library_bulk_approval_lists_uses_and_updates_selected_groups(library_api):
    client, db, user, _ = library_api
    photo_resource, text_resource, vehicle_id = uuid4(), uuid4(), uuid4()
    db.execute.return_value = [(photo_resource, "Photos", "photo", 30), (text_resource, "Intro", "text", 2)]
    groups = await client.get(f"{BASE}/resources/automatic-approval", headers=AUTH)
    assert groups.status_code == 200
    assert groups.json() == [
        {"resource_id": str(photo_resource), "title": "Photos", "kind": "photo",
         "item_count": 30, "uses": ["vehicle_photo"]},
        {"resource_id": str(text_resource), "title": "Intro", "kind": "text",
         "item_count": 2, "uses": ["greeting", "information"]},
    ]
    resources = {
        photo_resource: Resource(
            id=photo_resource, user_id=user.id, archived=False, vehicle_model_id=vehicle_id
        ),
        text_resource: Resource(id=text_resource, user_id=user.id, archived=False),
    }
    db.scalar.side_effect = [resources[resource_id] for resource_id in sorted(resources)]
    db.scalars.side_effect = [
        iter([vehicle_id]),
        Mock(all=Mock(return_value=[uuid4() for _ in range(30)])),
        Mock(all=Mock(return_value=[uuid4(), uuid4()])),
    ]
    response = await client.post(f"{BASE}/resources/automatic-approval", headers=AUTH, json={
        "choices": [
            {"resource_id": str(photo_resource), "kind": "photo", "use": "vehicle_photo"},
            {"resource_id": str(text_resource), "kind": "text", "use": "greeting"},
        ]
    })
    assert response.status_code == 200
    assert response.json() == {"approved_count": 32}
    stmt = db.scalars.call_args.args[0].compile(dialect=postgresql.dialect())
    assert stmt.params["automatic_use"] == "greeting"
    assert stmt.params["resource_id_1"] == text_resource
    assert "resource_items.language IS NOT NULL" in str(stmt)


@pytest.mark.parametrize("uses", [("greeting", "information"), ("vehicle_photo",)])
async def test_library_bulk_approval_rejects_duplicate_groups_and_invalid_use(library_api, uses):
    client, db, _, _ = library_api
    resource_id = str(uuid4())
    response = await client.post(f"{BASE}/resources/automatic-approval", headers=AUTH, json={
        "choices": [{"resource_id": resource_id, "kind": "text", "use": use} for use in uses],
    })
    assert response.status_code == 422
    db.scalar.assert_not_called()
    db.scalars.assert_not_called()


async def test_library_bulk_approval_rejects_mixed_ownership_before_updating(library_api):
    client, db, user, _ = library_api
    owned, foreign = sorted([uuid4(), uuid4()])
    db.scalar.side_effect = [Resource(id=owned, user_id=user.id, archived=False), None]

    response = await client.post(f"{BASE}/resources/automatic-approval", headers=AUTH, json={
        "choices": [
            {"resource_id": str(resource_id), "kind": "text", "use": "greeting"}
            for resource_id in (owned, foreign)
        ],
    })

    assert response.status_code == 404
    db.scalars.assert_not_called()


async def test_writes_require_trusted_origin(library_api):
    client, db, _, _ = library_api

    response = await client.post(
        BASE + "/resources",
        headers={**AUTH, "Origin": "https://untrusted.example"},
        json={"title": "Prices", "category": "Sales"},
    )

    assert response.status_code == 403
    db.add.assert_not_called()


async def test_resource_rejects_another_users_vehicle(library_api):
    client, db, user, _ = library_api
    vehicle_id = uuid4()
    db.scalar.return_value = None

    response = await client.post(
        BASE + "/resources",
        headers=AUTH,
        json={"title": "Prices", "category": "Sales", "vehicle_model_id": str(vehicle_id)},
    )

    assert response.status_code == 404
    stmt = db.scalar.call_args.args[0].compile()
    assert stmt.params == {"user_id_1": user.id, "id_1": vehicle_id}
    db.add.assert_not_called()


async def test_vehicle_update_is_scoped_and_referenced_vehicle_cannot_be_deleted(library_api):
    client, db, user, _ = library_api
    vehicle = VehicleModel(
        id=uuid4(), user_id=user.id, make="Renault", model="Clio", archived=False
    )
    db.scalar.return_value = vehicle
    url = f"{BASE}/vehicle-models/{vehicle.id}"

    response = await client.patch(url, headers=AUTH, json={"model": "Clio 5"})

    assert response.status_code == 200
    assert response.json() == {
        "id": str(vehicle.id),
        "make": "Renault",
        "model": "Clio 5",
        "archived": False,
        "cover_id": None,
    }
    assert db.scalar.call_args.args[0].compile().params == {
        "user_id_1": user.id,
        "id_1": vehicle.id,
    }

    constraint = SimpleNamespace(
        diag=SimpleNamespace(constraint_name="fk_resources_owned_vehicle_model")
    )
    db.begin.return_value.__exit__.side_effect = IntegrityError(None, None, constraint)
    response = await client.delete(url, headers=AUTH)

    assert response.status_code == 409
    db.delete.assert_called_once_with(vehicle)


async def test_archiving_preserves_vehicle_cover_and_allows_restore(library_api):
    client, db, user, _ = library_api
    cover_id = uuid4()
    vehicle = VehicleModel(
        id=uuid4(),
        user_id=user.id,
        make="Dacia",
        model="Duster",
        archived=False,
        cover_id=cover_id,
        cover_mime_type="image/png",
    )
    db.scalar.return_value = vehicle
    url = f"{BASE}/vehicle-models/{vehicle.id}"

    archived = await client.patch(url, headers=AUTH, json={"archived": True})
    restored = await client.patch(url, headers=AUTH, json={"archived": False})

    assert archived.status_code == restored.status_code == 200
    assert archived.json()["archived"] is True
    assert restored.json()["archived"] is False
    assert restored.json()["cover_id"] == str(cover_id)
    db.delete.assert_not_called()


async def test_vehicle_cover_replacement_preview_and_removal(library_api):
    client, db, user, storage = library_api
    old_id = uuid4()
    vehicle = VehicleModel(
        id=uuid4(),
        user_id=user.id,
        make="Dacia",
        model="Duster",
        archived=False,
        cover_id=old_id,
        cover_mime_type="image/png",
    )
    with storage.temporary() as path:
        path.replace(storage.path(old_id))
    db.scalar.return_value = vehicle
    url = f"{BASE}/vehicle-models/{vehicle.id}/cover"
    photo = BytesIO()
    Image.new("RGB", (2, 2)).save(photo, format="PNG")

    uploaded = await client.post(
        url, headers=AUTH, files={"file": ("cover.png", photo.getvalue(), "image/png")}
    )
    preview = await client.get(url, headers=AUTH)

    assert uploaded.status_code == 200
    assert uploaded.json()["cover_id"] != str(old_id)
    assert not storage.path(old_id).exists()
    assert preview.headers["Cache-Control"] == "no-store"
    assert preview.headers["Content-Type"] == "image/png"
    assert preview.content == photo.getvalue()
    assert vehicle.cover_id is not None
    new_path = storage.path(vehicle.cover_id)
    assert new_path.stat().st_mode & 0o077 == 0

    removed = await client.delete(url, headers=AUTH)

    assert removed.status_code == 200
    assert removed.json()["cover_id"] is None
    assert not new_path.exists()


async def test_vehicle_cover_is_owner_scoped_and_only_accepts_images(library_api):
    client, db, user, storage = library_api
    vehicle_id = uuid4()
    url = f"{BASE}/vehicle-models/{vehicle_id}/cover"
    db.scalar.return_value = None

    preview = await client.get(url, headers=AUTH)
    assert preview.status_code == 404
    assert db.scalar.call_args.args[0].compile().params == {
        "user_id_1": user.id,
        "id_1": vehicle_id,
    }

    db.scalar.return_value = VehicleModel(id=vehicle_id, user_id=user.id)
    response = await client.post(
        url, headers=AUTH, files={"file": ("spec.pdf", b"pdf", "application/pdf")}
    )
    assert response.status_code == 415
    assert not storage.root.exists()


async def test_resource_can_be_general_or_reassigned_to_general(library_api):
    client, db, user, _ = library_api
    title = "Offres et تجهيزات"
    response = await client.post(
        BASE + "/resources", headers=AUTH, json={"title": title, "category": "Ventes"}
    )

    assert response.status_code == 201
    assert response.json()["vehicle_model_id"] is None
    assert response.json()["title"] == title
    assert db.add.call_args.args[0].user_id == user.id
    db.scalar.assert_not_called()

    resource = db.add.call_args.args[0]
    resource.vehicle_model_id = uuid4()
    db.scalar.return_value = resource
    response = await client.patch(
        f"{BASE}/resources/{resource.id}", headers=AUTH, json={"vehicle_model_id": None}
    )

    assert response.status_code == 200
    assert response.json()["vehicle_model_id"] is None
    assert resource.title == title


@pytest.mark.parametrize(
    ("text", "language"),
    [("واش كاين؟", "darija"), ("wach kayn?", "arabizi"), ("Disponible ?", "fr")],
)
async def test_create_localized_text_and_preview_as_plain_text(library_api, text, language):
    client, db, user, _ = library_api
    resource_id = uuid4()
    db.scalar.return_value = Resource(id=resource_id, user_id=user.id)
    url = f"{BASE}/resources/{resource_id}/items"

    response = await client.post(
        url,
        headers=AUTH,
        json={"text": text, "language": language, "visibility": "customer_facing", "position": 3},
    )

    assert response.status_code == 201
    assert response.json()["language"] == language
    assert response.json()["visibility"] == "customer_facing"
    assert response.json()["position"] == 3

    db.scalar.return_value = db.add.call_args.args[0]
    response = await client.get(f"{url}/{response.json()['id']}/preview", headers=AUTH)
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "text/plain; charset=utf-8"
    assert response.text == text


async def test_picker_forces_customer_visibility_and_filters_the_same_item(library_api):
    client, db, user, _ = library_api
    vehicle_id, resource_id = uuid4(), uuid4()
    resource = Resource(
        id=resource_id,
        user_id=user.id,
        created_at=NOW,
        title="Pricing",
        category="Ventes",
        archived=False,
        favorite=False,
        vehicle_model_id=vehicle_id,
    )
    item = ResourceItem(
        id=uuid4(),
        user_id=user.id,
        resource_id=resource_id,
        created_at=NOW,
        kind="text",
        text="عرض %_",
        language="darija",
        visibility="customer_facing",
        position=0,
    )
    db.execute.return_value.tuples.return_value = [(resource, item)]

    response = await client.get(
        f"{BASE}/resources/picker",
        headers=AUTH,
        params={
            "q": "عرض %_",
            "visibility": "internal",
            "kind": "text",
            "language": "darija",
            "category": "Ventes",
            "vehicle_model_id": str(vehicle_id),
        },
    )

    assert response.status_code == 200
    assert response.json()[0]["resource"]["id"] == str(resource_id)
    assert response.json()[0]["item"]["text"] == item.text
    stmt = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "resource_items.user_id = resources.user_id" in str(stmt)
    assert "resource_items.resource_id = resources.id" in str(stmt)
    assert "resource_items.text" in str(stmt)
    assert list(stmt.params.values()).count(user.id) == 3
    assert {"customer_facing", "text", "darija", "Ventes", "عرض /%/_", vehicle_id} <= set(
        stmt.params.values()
    )
    assert "internal" not in stmt.params.values()


async def test_picker_paginates_resources_instead_of_individual_photos(library_api):
    client, db, user, _ = library_api
    photos = Resource(
        id=uuid4(),
        user_id=user.id,
        created_at=NOW,
        title="Photos",
        category="Media",
        archived=False,
        favorite=False,
    )
    notes = Resource(
        id=uuid4(),
        user_id=user.id,
        created_at=NOW,
        title="Notes",
        category="Text",
        archived=False,
        favorite=False,
    )
    db.scalar.return_value = uuid4()
    db.execute.return_value.tuples.return_value = [(photos, 31, 31), (notes, 1, 0)]

    response = await client.get(
        BASE + "/resources/picker/groups",
        headers=AUTH,
        params={
            "conversation_id": str(uuid4()),
            "limit": 2,
            "recent_only": "true",
            "q": "test",
        },
    )

    assert response.status_code == 200
    assert [
        (row["resource"]["title"], row["item_count"], row["photo_count"]) for row in response.json()
    ] == [("Photos", 31, 31), ("Notes", 1, 0)]
    statement = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "GROUP BY resources.id" in str(statement)
    assert "ORDER BY max(" in str(statement)
    assert "resource_items.user_id = resources.user_id" in str(statement)
    assert "customer_facing" in statement.params.values()


async def test_picker_groups_does_not_expose_another_conversations_resources(library_api):
    client, db, _, _ = library_api
    db.scalar.return_value = None

    response = await client.get(
        BASE + "/resources/picker/groups", headers=AUTH, params={"conversation_id": str(uuid4())}
    )

    assert response.status_code == 404
    db.execute.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {"text": " "},
        {"text": "bonjour\0"},
        {"text": "hello", "language": "en"},
        {"text": "bonjour", "user_id": str(uuid4())},
        {"text": "bonjour", "position": -1},
    ],
)
async def test_invalid_item_metadata_is_rejected(library_api, payload):
    client, db, _, _ = library_api

    response = await client.post(f"{BASE}/resources/{uuid4()}/items", headers=AUTH, json=payload)

    assert response.status_code == 422
    db.add.assert_not_called()


async def test_item_patch_updates_order_and_visibility_without_replacing_media(library_api):
    client, db, user, _ = library_api
    resource_id = uuid4()
    resource = Resource(id=resource_id, user_id=user.id)
    item = ResourceItem(
        id=uuid4(),
        user_id=user.id,
        resource_id=resource_id,
        kind="document",
        mime_type="application/pdf",
        filename="specs.pdf",
        size_bytes=1024,
        position=0,
        visibility="internal",
        created_at=NOW,
    )
    db.scalar.side_effect = [resource, item, resource, item]
    url = f"{BASE}/resources/{resource_id}/items/{item.id}"

    response = await client.patch(
        url, headers=AUTH, json={"position": 2, "visibility": "customer_facing"}
    )

    assert response.status_code == 200
    assert response.json()["position"] == 2
    assert response.json()["visibility"] == "customer_facing"
    assert response.json()["filename"] == "specs.pdf"

    response = await client.patch(url, headers=AUTH, json={"text": "invalid for media"})

    assert response.status_code == 422
    assert item.text is None


async def test_resource_search_scopes_every_match_and_escapes_wildcards():
    db = Mock(spec=Session)
    db.scalars.return_value = []
    user_id = uuid4()
    filters = ResourceFilters(
        q="عرض %_", category="Ventes", scope="vehicle", language="darija", visibility="internal"
    )

    queries.list_resources(db, user_id, filters)

    stmt = db.scalars.call_args.args[0].compile(dialect=postgresql.dialect())
    sql = str(stmt)
    assert "resources.user_id =" in sql
    assert "vehicle_models.user_id =" in sql
    assert "resources.vehicle_model_id IS NOT NULL" in sql
    assert "lower(resources.category)" in sql
    assert "resource_items.user_id =" in sql and "resource_items.resource_id = resources.id" in sql
    assert sql.count("resource_items.language =") == sql.count("resource_items.visibility =") == 2
    assert list(stmt.params.values()).count(user_id) == 3
    assert "عرض /%/_" in stmt.params.values()


async def test_list_items_uses_stable_position_order():
    db = Mock(spec=Session)
    db.scalars.return_value = []
    user_id, resource_id = uuid4(), uuid4()
    filters = ResourceFilters(visibility="customer_facing")

    queries.list_items(db, user_id, resource_id, filters)

    stmt = db.scalars.call_args.args[0].compile()
    assert "ORDER BY resource_items.position, resource_items.created_at, resource_items.id" in str(
        stmt
    )
    assert stmt.params["user_id_1"] == user_id
    assert stmt.params["resource_id_1"] == resource_id
    assert stmt.params["visibility_1"] == "customer_facing"


@pytest.mark.parametrize("access", ["owner", "other_user", "other_resource"])
async def test_media_preview_checks_owner_and_parent_even_when_file_exists(library_api, access):
    client, db, user, storage = library_api
    resource_id, item_id = uuid4(), uuid4()
    item = ResourceItem(
        id=item_id,
        user_id=user.id if access != "other_user" else uuid4(),
        resource_id=resource_id if access != "other_resource" else uuid4(),
        kind="audio",
        visibility="customer_facing",
        position=1,
        mime_type="audio/ogg",
        filename="voice.ogg",
        size_bytes=5,
        created_at=NOW,
    )
    with storage.temporary() as path:
        path.write_bytes(b"abcde")
        path.replace(storage.path(item_id))

    def owned_row(statement):
        params = statement.compile().params
        assert params == {"user_id_1": user.id, "resource_id_1": resource_id, "id_1": item_id}
        if (params["user_id_1"], params["resource_id_1"]) == (item.user_id, item.resource_id):
            return item
        return None

    db.scalar.side_effect = owned_row
    response = await client.get(
        f"{BASE}/resources/{resource_id}/items/{item_id}/preview",
        headers={**AUTH, "Range": "bytes=1-3"},
    )

    assert response.headers["Cache-Control"] == "no-store"
    if access == "owner":
        assert response.status_code == 206
        assert response.content == b"bcd"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
    else:
        assert response.status_code == 404


async def test_upload_validates_and_publishes_private_photo(library_api):
    client, db, user, storage = library_api
    resource_id = uuid4()
    db.scalar.return_value = Resource(id=resource_id, user_id=user.id)
    photo = BytesIO()
    Image.new("RGB", (2, 2)).save(photo, format="PNG")

    response = await client.post(
        f"{BASE}/resources/{resource_id}/items/upload",
        headers=AUTH,
        data={"language": "darija", "position": "2"},
        files={"file": ("../photo.png", photo.getvalue(), "image/png")},
    )

    assert response.status_code == 201
    assert response.json()["kind"] == "photo"
    assert response.json()["position"] == 2
    assert response.json()["filename"] == "photo.png"
    assert "storage_path" not in response.json()
    item = db.add.call_args.args[0]
    assert storage.path(item.id).read_bytes() == photo.getvalue()
    assert storage.path(item.id).stat().st_mode & 0o077 == 0
    assert db.scalar.call_count == 2
    assert "FOR UPDATE" in str(db.scalar.call_args.args[0])


async def test_audio_reuses_voice_validation_and_discards_invalid_upload(library_api):
    client, db, user, storage = library_api
    resource_id = uuid4()
    db.scalar.return_value = Resource(id=resource_id, user_id=user.id)

    response = await client.post(
        f"{BASE}/resources/{resource_id}/items/upload",
        headers=AUTH,
        files={"file": ("voice.ogg", b"bad header", "audio/ogg")},
    )

    assert response.status_code == 422
    assert list(storage.root.iterdir()) == []
    db.add.assert_not_called()


async def test_upload_body_limit_runs_before_media_processing(library_api):
    client, db, _, storage = library_api
    with (
        patch("app.resource_library.router.MAX_MULTIPART_BYTES", 256),
        patch.object(storage, "stage_upload") as stage,
    ):
        response = await client.post(
            f"{BASE}/resources/{uuid4()}/items/upload",
            headers=AUTH,
            files={"file": ("too-big.pdf", b"x" * 512, "application/pdf")},
        )

    assert response.status_code == 413
    stage.assert_not_called()
    db.add.assert_not_called()


async def test_upload_flush_failure_never_publishes_file(library_api):
    _, db, user, storage = library_api
    resource_id = uuid4()
    db.scalar.return_value = Resource(id=resource_id, user_id=user.id)
    db.flush.side_effect = SQLAlchemyError
    photo = BytesIO()
    Image.new("RGB", (2, 2)).save(photo, format="PNG")
    photo.seek(0)

    with pytest.raises(SQLAlchemyError):
        ResourceLibrary(db, user.id).upload(
            resource_id, ItemMetadata(), storage, photo, mime="image/png", name="photo.png"
        )

    assert list(storage.root.iterdir()) == []


@pytest.mark.parametrize("commit_fails", [True, False])
async def test_media_delete_only_unlinks_after_database_commit(library_api, commit_fails):
    _, db, user, storage = library_api
    resource_id, item_id = uuid4(), uuid4()
    db.scalar.side_effect = [
        Resource(id=resource_id, user_id=user.id),
        ResourceItem(id=item_id, user_id=user.id, resource_id=resource_id, kind="audio"),
    ]
    with storage.temporary() as path:
        path.replace(storage.path(item_id))

    def finish_transaction(*_args):
        assert storage.path(item_id).is_file()
        if commit_fails:
            raise SQLAlchemyError

    db.begin.return_value.__exit__.side_effect = finish_transaction
    library = ResourceLibrary(db, user.id)
    if commit_fails:
        with pytest.raises(SQLAlchemyError):
            library.delete_item(resource_id, item_id, storage)
    else:
        library.delete_item(resource_id, item_id, storage)

    assert storage.path(item_id).exists() == commit_fails
