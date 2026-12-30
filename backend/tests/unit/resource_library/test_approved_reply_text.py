from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.resource_library.queries import approved_text_items


def test_approved_text_query_is_owner_scoped_customer_facing_and_bounded():
    db = Mock()
    db.scalars.return_value = []
    owner, resource = uuid4(), uuid4()

    approved_text_items(db, owner, {resource}, limit=36, max_chars=800)

    query = db.scalars.call_args.args[0].compile(dialect=postgresql.dialect())
    sql = str(query)
    assert "resource_items.user_id = resources.user_id" in sql
    assert "resources.archived = false" in sql
    assert "vehicle_models.archived IS false" in sql
    assert "resource_items.language IS NOT NULL" in sql
    assert query.params["kind_1"] == "text"
    assert query.params["visibility_1"] == "customer_facing"
    assert query.params["user_id_1"] == query.params["user_id_2"] == owner
    assert query.params["id_1"] == [resource]
    assert query.params["param_1"] == 36 and query.params["length_1"] == 800
