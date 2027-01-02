from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.resource_library.models import Resource
from app.resource_library.queries import recommendation_items
from app.resource_library.service import ResourceLibrary
from app.whatsapp.media import MediaStorage


def test_catalog_queries_require_ownership_active_parents_and_customer_facing_items():
    db = Mock()
    user_id, resource_id = uuid4(), uuid4()
    db.execute.return_value.tuples.return_value = []

    assert list(recommendation_items(db, user_id, limit=5, ids=[resource_id])) == []

    compiled = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "resource_items.user_id = resources.user_id" in sql
    assert "resources.user_id = " in sql
    assert "resources.archived = false" in sql
    assert "vehicle_models.archived IS false" in sql
    assert "vehicle_models.user_id = " in sql
    assert "resource_items.visibility = " in sql
    assert "resource_items.text" not in sql
    assert compiled.params["visibility_1"] == "customer_facing"
    assert compiled.params["user_id_1"] == compiled.params["user_id_2"] == user_id
    assert compiled.params["id_2"] == [resource_id]


def test_catalog_requires_an_available_item_and_falls_back_to_category(tmp_path):
    db = Mock()
    user_id, vehicle_id = uuid4(), uuid4()
    old = Resource(id=uuid4(), title="Older group", category="Existing category")
    photo = Resource(
        id=uuid4(),
        title="Photos",
        category="Photos",
        description="Interior photos",
        vehicle_model_id=vehicle_id,
    )
    missing = Resource(id=uuid4(), title="Missing", category="Photos")
    changed_size = Resource(id=uuid4(), title="Truncated", category="Photos")
    storage = MediaStorage(tmp_path / "private")
    storage.root.mkdir(mode=0o700)
    media_id = uuid4()
    storage.path(media_id).write_bytes(b"image")
    db.execute.return_value.tuples.return_value = [
        (old, uuid4(), "text", None, None, None, None),
        (old, uuid4(), "text", None, None, None, None),
        (photo, media_id, "photo", "image/jpeg", 5, "Dacia", "Sandero"),
        (photo, uuid4(), "text", None, None, "Dacia", "Sandero"),
        (photo, uuid4(), "audio", "audio/ogg", 5, "Dacia", "Sandero"),
        (missing, uuid4(), "photo", "image/jpeg", 5, None, None),
        (changed_size, media_id, "photo", "image/jpeg", 99, None, None),
    ]

    catalog = ResourceLibrary(db, user_id).recommendation_catalog(storage, limit=60)

    assert [entry.id for entry in catalog] == [old.id, photo.id]
    assert [entry.description for entry in catalog] == ["Existing category", "Interior photos"]
    assert [entry.formats for entry in catalog] == [("text",), ("photo", "text")]
    assert catalog[1].vehicle == "Dacia Sandero" and catalog[1].vehicle_id == vehicle_id
