"""Verify the label API and ownership constraints with isolated PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Barrier
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.dependencies import get_auth_settings
from app.auth.models import UserSession
from app.auth.security import generate_session_token, hash_session_token
from app.contacts.models import Contact
from app.conversations.history_service import get_conversation, get_conversation_history
from app.conversations.models import Conversation
from app.conversations.schemas import ConversationFilters
from app.core.config import AuthSettings
from app.db.session import get_db
from app.labels.models import ContactLabel, CustomerLabel
from app.labels.service import CustomerLabels
from app.main import app

ORIGIN = "http://testserver"
LABELS = "/api/v1/labels"
SYSTEM_ID = "system:human_assistance"
SYSTEM = {
    "id": SYSTEM_ID,
    "name": "Assistance humaine",
    "color": "amber",
    "kind": "system",
    "customer_count": 0,
}
CONVERSATIONS = "/api/v1/conversations"


def seed_owner(sessions):
    now = datetime.now(UTC)
    token = generate_session_token()
    owner_id = uuid4()
    account_ids = [uuid4(), uuid4()]
    with sessions.begin() as db:
        # Migration tests also seed pre-GoWA revisions. The current ORM would
        # include provider columns that those revisions do not have yet.
        db.execute(
            text("""
                INSERT INTO users (id, email, full_name, hashed_password)
                VALUES (:id, :email, 'Label fixture', '!')
            """),
            {"id": owner_id, "email": f"{owner_id.hex}@example.test"},
        )
        db.add(
            UserSession(
                user_id=owner_id,
                token_hash=hash_session_token(token),
                last_activity_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
        db.execute(
            text("""
                INSERT INTO whatsapp_accounts (id, user_id, phone_number_id, phone_number, waba_id)
                VALUES (:id, :owner, :phone_number_id, '0', '123')
            """),
            [
                {"id": account_id, "owner": owner_id, "phone_number_id": account_id.hex}
                for account_id in account_ids
            ],
        )
        contact = Contact(user_id=owner_id, phone_number="12025550100", whatsapp_id="12025550100")
        db.add(contact)
        db.flush()
        threads = [
            Conversation(user_id=owner_id, contact_id=contact.id, whatsapp_account_id=account_id)
            for account_id in account_ids
        ]
        db.add_all(threads)
        db.flush()
        return SimpleNamespace(
            id=owner_id,
            contact=contact.id,
            threads={thread.id for thread in threads},
            accounts=account_ids,
            headers={"Origin": ORIGIN, "Cookie": f"bi3li_session={token}"},
        )


@pytest.fixture
def api(sessions):
    def get_sql_session():
        with sessions() as db:
            yield db

    owner, other = seed_owner(sessions), seed_owner(sessions)
    with patch.dict(
        app.dependency_overrides,
        {
            get_db: get_sql_session,
            get_auth_settings: lambda: AuthSettings(_env_file=None, csrf_trusted_origins=[ORIGIN]),
        },
    ):
        # No lifespan or workers: only the HTTP routes run.
        client = TestClient(app)
        try:
            yield SimpleNamespace(client=client, owner=owner, other=other, sessions=sessions)
        finally:
            client.close()


def create(api, name, *, principal=None):
    response = api.client.post(
        LABELS, headers=(principal or api.owner).headers, json={"name": name, "color": "blue"}
    )
    assert response.status_code == 201, response.text
    return response.json()


def assignment(contact_id, label_id):
    return f"/api/v1/contacts/{contact_id}/labels/{label_id}"


def test_custom_labels_persist_for_both_account_threads_and_delete_cascades(api):
    client, owner = api.client, api.owner
    credit = create(api, "  Cre\u0301dit  ")
    reminder = create(api, "À rappeler")
    assert credit["name"] == "Crédit"
    credit_path = assignment(owner.contact, credit["id"])
    reminder_path = assignment(owner.contact, reminder["id"])
    for path in (credit_path, credit_path, reminder_path):
        assert client.put(path, headers=owner.headers).status_code == 204

    response = client.patch(
        f"{LABELS}/{credit['id']}", headers=owner.headers, json={"name": "Professionnel"}
    )
    assert response.json() == credit | {"name": "Professionnel"}
    response = client.patch(
        f"{LABELS}/{credit['id']}", headers=owner.headers, json={"color": "teal"}
    )
    updated = credit | {"name": "Professionnel", "color": "teal"}
    assert response.status_code == 200 and response.json() == updated
    assert client.get(LABELS, headers=owner.headers).json() == [
        SYSTEM,
        updated | {"customer_count": 1},
        reminder | {"customer_count": 1},
    ]

    with api.sessions() as db:
        rows = db.execute(
            select(Conversation.id, CustomerLabel.name)
            .join(ContactLabel, ContactLabel.contact_id == Conversation.contact_id)
            .join(CustomerLabel, CustomerLabel.id == ContactLabel.label_id)
            .where(Conversation.user_id == owner.id)
        ).all()
        assert set(rows) == {
            (thread, name) for thread in owner.threads for name in ("Professionnel", "À rappeler")
        }
        assert len(rows) == 4

    for _ in range(2):
        assert client.delete(reminder_path, headers=owner.headers).status_code == 204
    with api.sessions() as db:
        assert db.scalars(
            select(ContactLabel.label_id).where(ContactLabel.user_id == owner.id)
        ).all() == [UUID(credit["id"])]

    assert client.delete(f"{LABELS}/{credit['id']}", headers=owner.headers).status_code == 204
    assert client.get(LABELS, headers=owner.headers).json() == [
        SYSTEM,
        reminder | {"customer_count": 0},
    ]
    with api.sessions() as db:
        assert db.get(Contact, owner.contact) is not None
        assert set(db.scalars(select(Conversation.id).where(Conversation.user_id == owner.id))) == (
            owner.threads
        )
        assert db.scalar(select(ContactLabel).where(ContactLabel.user_id == owner.id)) is None


def test_duplicates_owner_boundaries_and_database_foreign_keys(api):
    owner, other, client = api.owner, api.other, api.client
    credit = create(api, "Crédit")
    different = create(api, "Credit")
    foreign = create(api, "CRÉDIT", principal=other)
    assert client.get(LABELS, headers=other.headers).json() == [
        SYSTEM,
        foreign | {"customer_count": 0},
    ]
    response = client.post(
        LABELS, headers=owner.headers, json={"name": " CRE\u0301DIT ", "color": "blue"}
    )
    assert response.status_code == 409
    response = client.patch(
        f"{LABELS}/{different['id']}", headers=owner.headers, json={"name": "crédit"}
    )
    assert response.status_code == 409
    response = client.patch(
        f"{LABELS}/{foreign['id']}", headers=owner.headers, json={"color": "blue"}
    )
    assert response.status_code == 404
    assert client.delete(f"{LABELS}/{foreign['id']}", headers=owner.headers).status_code == 404
    for method in (client.put, client.delete):
        response = method(assignment(other.contact, credit["id"]), headers=owner.headers)
        assert response.status_code == 404
        response = method(assignment(owner.contact, foreign["id"]), headers=owner.headers)
        assert response.status_code == 404
    for contact_id, label_id, constraint in (
        (other.contact, credit["id"], "fk_contact_labels_owner_contact"),
        (owner.contact, foreign["id"], "fk_contact_labels_owner_label"),
    ):
        with pytest.raises(IntegrityError) as error, api.sessions.begin() as db:
            db.add(ContactLabel(user_id=owner.id, contact_id=contact_id, label_id=UUID(label_id)))
        assert error.value.orig.diag.constraint_name == constraint


def test_system_label_validation_authentication_and_origin(api):
    client, owner = api.client, api.owner
    assert client.get(LABELS).status_code == 401
    assert client.get(LABELS, headers=owner.headers).json() == [SYSTEM]
    response = client.post(
        LABELS,
        headers=owner.headers | {"Origin": "https://untrusted.test"},
        json={"name": "Cash", "color": "green"},
    )
    assert response.status_code == 403
    response = client.post(LABELS, headers=owner.headers, json={"name": "Cash", "color": "invalid"})
    assert response.status_code == 422
    response = client.post(
        LABELS, headers=owner.headers, json={"name": "x" * 4096, "color": "blue"}
    )
    assert response.status_code == 413

    response = client.post(
        LABELS,
        headers=owner.headers,
        json={"name": " ASSISTANCE\u00a0 HUMAINE ", "color": "blue"},
    )
    assert response.status_code == 409
    custom = create(api, "Cash")
    response = client.patch(
        f"{LABELS}/{custom['id']}", headers=owner.headers, json={"name": "Assistance humaine"}
    )
    assert response.status_code == 409
    system_path = f"{LABELS}/{SYSTEM_ID}"
    for body in ({"name": "Other"}, {"color": "blue"}):
        assert client.patch(system_path, headers=owner.headers, json=body).status_code == 409
    response = client.patch(system_path, headers=owner.headers, json={"disabled": True})
    assert response.status_code == 422
    assert client.delete(system_path, headers=owner.headers).status_code == 409
    for method in (client.put, client.delete):
        response = method(assignment(owner.contact, SYSTEM_ID), headers=owner.headers)
        assert response.status_code == 409
    with api.sessions() as db:
        assert db.scalars(
            select(CustomerLabel.name).where(CustomerLabel.user_id == owner.id)
        ).all() == ["Cash"]
    assert client.get(LABELS, headers=owner.headers).json() == [
        SYSTEM,
        custom | {"customer_count": 0},
    ]


def concurrently(*operations):
    start = Barrier(len(operations), timeout=10)

    def run(operation):
        start.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        return list(pool.map(run, operations))


def test_concurrent_duplicate_create_disjoint_updates_and_assignments(api):
    client, owner = api.client, api.owner
    responses = concurrently(
        lambda: client.post(LABELS, headers=owner.headers, json={"name": "Cash", "color": "blue"}),
        lambda: client.post(LABELS, headers=owner.headers, json={"name": "CASH", "color": "teal"}),
    )
    assert sorted(response.status_code for response in responses) == [201, 409]
    label_id = next(response.json()["id"] for response in responses if response.status_code == 201)
    path = f"{LABELS}/{label_id}"
    responses = concurrently(
        lambda: client.patch(path, headers=owner.headers, json={"name": "Paiement comptant"}),
        lambda: client.patch(path, headers=owner.headers, json={"color": "green"}),
    )
    assert [response.status_code for response in responses] == [200, 200]
    assert client.get(LABELS, headers=owner.headers).json() == [
        SYSTEM,
        {
            "id": label_id,
            "name": "Paiement comptant",
            "color": "green",
            "kind": "custom",
            "customer_count": 0,
        },
    ]

    contact_path = assignment(owner.contact, label_id)
    responses = concurrently(
        *(lambda: client.put(contact_path, headers=owner.headers) for _ in range(4))
    )
    assert [response.status_code for response in responses] == [204] * 4
    with api.sessions() as db:
        assert db.scalars(
            select(ContactLabel.label_id).where(ContactLabel.user_id == owner.id)
        ).all() == [UUID(label_id)]

    responses = concurrently(
        lambda: client.delete(contact_path, headers=owner.headers),
        lambda: client.delete(contact_path, headers=owner.headers),
    )
    assert [response.status_code for response in responses] == [204, 204]
    with api.sessions() as db:
        assert db.scalar(select(ContactLabel).where(ContactLabel.user_id == owner.id)) is None

    responses = concurrently(
        lambda: client.put(contact_path, headers=owner.headers),
        lambda: client.delete(path, headers=owner.headers),
    )
    assert responses[0].status_code in (204, 404)
    assert responses[1].status_code == 204
    with api.sessions() as db:
        assert db.scalar(select(ContactLabel).where(ContactLabel.user_id == owner.id)) is None


def test_label_filter_composes_before_pagination_and_counts_distinct_customers(api):
    client, owner = api.client, api.owner
    account, other_account = owner.accounts
    credit = create(api, "Crédit")
    cash = create(api, "Cash")
    foreign = create(api, "Crédit", principal=api.other)
    label_id = UUID(credit["id"])
    api.client.put(assignment(owner.contact, label_id), headers=owner.headers).raise_for_status()
    api.client.put(assignment(owner.contact, cash["id"]), headers=owner.headers).raise_for_status()
    with api.sessions.begin() as db:
        db.get(Contact, owner.contact).profile_name = "Agence Centrale"
        for thread in owner.threads:
            db.get(Conversation, thread).unread_count = 1
        extra_threads = []
        for index, (name, unread, labeled) in enumerate(
            [
                ("Agence Nord", 2, True),
                ("Agence Sud", 3, True),
                ("Agence Est", 0, True),
                ("Agence Ouest", 4, False),
                ("Dépôt", 1, True),
            ],
            start=1,
        ):
            contact = Contact(
                id=uuid4(),
                user_id=owner.id,
                whatsapp_id=str(index),
                phone_number=str(index),
                profile_name=name,
            )
            thread = Conversation(
                id=uuid4(),
                user_id=owner.id,
                whatsapp_account_id=account,
                contact_id=contact.id,
                unread_count=unread,
                last_message_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
            extra_threads.append((thread.id, name, unread, labeled))
            db.add(contact)
            db.flush()
            db.add(thread)
            if labeled:
                db.add(ContactLabel(user_id=owner.id, contact_id=contact.id, label_id=label_id))
        contact_without_thread = Contact(
            user_id=owner.id, whatsapp_id="no-thread", phone_number="no-thread"
        )
        db.add(contact_without_thread)
        db.flush()
        db.add(
            ContactLabel(user_id=owner.id, contact_id=contact_without_thread.id, label_id=label_id)
        )

    filters = {
        "account_id": str(account),
        "label_id": str(label_id),
        "unread": "true",
        "search": "agence",
        "limit": 2,
    }
    first = client.get(CONVERSATIONS, params=filters, headers=owner.headers).json()
    expected = sorted(
        (
            str(thread)
            for thread, name, unread, labeled in extra_threads
            if name.startswith("Agence") and unread and labeled
        ),
        reverse=True,
    )
    assert [item["id"] for item in first["items"]] == expected
    assert all(item["labels"] == [credit] for item in first["items"])
    assert first["has_more"] and first["next_cursor"]
    second = client.get(
        CONVERSATIONS, params=filters | {"cursor": first["next_cursor"]}, headers=owner.headers
    ).json()
    assert not second["has_more"] and second["next_cursor"] is None
    assert [item["contact"]["id"] for item in second["items"]] == [str(owner.contact)]
    assert second["items"][0]["labels"] == [cash, credit]

    for field, value in (
        ("label_id", cash["id"]),
        ("account_id", str(other_account)),
        ("search", "dépôt"),
        ("unread", "false"),
    ):
        response = client.get(
            CONVERSATIONS,
            params=filters | {"cursor": first["next_cursor"], field: value},
            headers=owner.headers,
        )
        assert response.status_code == 422
    for thread in owner.threads:
        assert client.get(f"{CONVERSATIONS}/{thread}", headers=owner.headers).json()["labels"] == [
            cash,
            credit,
        ]
    response = client.get(f"{CONVERSATIONS}/{next(iter(api.other.threads))}", headers=owner.headers)
    assert response.status_code == 404

    for account_id, expected_count in (
        (None, 5),
        (account, 5),
        (other_account, 1),
        (api.other.accounts[0], 0),
    ):
        params = {"account_id": str(account_id)} if account_id else {}
        catalog = client.get(LABELS, params=params, headers=owner.headers).json()
        assert catalog[0] == SYSTEM
        assert {label["id"]: label["customer_count"] for label in catalog[1:]} == {
            credit["id"]: expected_count,
            cash["id"]: int(expected_count > 0),
        }
    assert client.get(f"{LABELS}?account_id=invalid", headers=owner.headers).status_code == 422

    assert client.delete(f"{LABELS}/{label_id}", headers=owner.headers).status_code == 204
    for missing in (label_id, foreign["id"], SYSTEM_ID):
        assert client.get(
            CONVERSATIONS, params={"label_id": str(missing)}, headers=owner.headers
        ).json() == {"items": [], "has_more": False, "next_cursor": None}
    response = client.get(
        CONVERSATIONS, params=filters | {"cursor": first["next_cursor"]}, headers=owner.headers
    )
    assert response.json()["items"] == []
    for thread in owner.threads:
        assert client.get(f"{CONVERSATIONS}/{thread}", headers=owner.headers).json()["labels"] == [
            cash
        ]


@contextmanager
def label_socket(client, headers):
    with client.websocket_connect("/api/v1/ws", headers=headers) as socket:
        yield socket
        # Finish the app's socket task before the test client cancels its portal.
        socket.send_text("close test session")
        assert socket.receive()["code"] == 1008


def test_owner_websockets_invalidate_after_mutation_and_reconnect_reads_current_state(api):
    client, owner, other = api.client, api.owner, api.other
    with (
        patch("app.realtime.router.get_session_factory", return_value=api.sessions),
        label_socket(client, owner.headers) as first,
        label_socket(client, other.headers) as isolated,
    ):
        with label_socket(client, owner.headers) as second:
            label = create(api, "Professionnel")
            path = f"{LABELS}/{label['id']}"
            assert first.receive_json()["type"] == second.receive_json()["type"] == "label.created"
            contact_path = assignment(owner.contact, label["id"])
            assert client.put(contact_path, headers=owner.headers).status_code == 204
            assigned = first.receive_json()
            assert assigned == second.receive_json()
            assert assigned["type"] == "contact.labels_updated"
            assert assigned["data"] == {"label_id": label["id"], "contact_id": str(owner.contact)}
            assert client.get(LABELS, headers=owner.headers).json()[1]["customer_count"] == 1

            # The duplicate PUT has no invalidation, and failed creates publish nothing.
            assert client.put(contact_path, headers=owner.headers).status_code == 204
            response = client.post(
                LABELS, headers=owner.headers, json={"name": "Professionnel", "color": "green"}
            )
            assert response.status_code == 409
            response = client.patch(path, headers=owner.headers, json={"color": "green"})
            assert response.status_code == 200
            assert first.receive_json()["type"] == second.receive_json()["type"] == "label.updated"

        assert client.delete(contact_path, headers=owner.headers).status_code == 204
        assert first.receive_json()["type"] == "contact.labels_updated"
        other_label = create(api, "Only the other owner", principal=other)
        assert isolated.receive_json()["data"] == {"label_id": other_label["id"]}

        with label_socket(client, owner.headers) as reconnected:
            assert client.get(LABELS, headers=owner.headers).json()[1]["customer_count"] == 0
            thread = next(iter(owner.threads))
            response = client.get(f"{CONVERSATIONS}/{thread}", headers=owner.headers)
            assert response.json()["labels"] == []
            assert client.delete(path, headers=owner.headers).status_code == 204
            assert first.receive_json()["type"] == "label.deleted"
            assert reconnected.receive_json()["type"] == "label.deleted"


def test_upgrade_preserves_existing_customer_and_conversations(postgres_at):
    with postgres_at("e920749d541c") as (engine, config):
        sessions = sessionmaker(bind=engine)
        owner = seed_owner(sessions)

        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            command.check(config)

        with sessions() as db:
            assert db.get(Contact, owner.contact) is not None
            assert set(db.scalars(select(Conversation.id))) == owner.threads
            assert db.scalar(select(CustomerLabel)) is None
            assert db.scalar(select(ContactLabel)) is None


def test_label_reads_use_one_statement_on_a_large_synthetic_inbox(api):
    owner = api.owner
    main_account, second_account = owner.accounts
    even, fifth, tenth = (
        UUID(create(api, name)["id"]) for name in ("Crédit", "Cash", "À rappeler")
    )
    with api.sessions.begin() as db:
        db.execute(
            text("""
                INSERT INTO contacts (id, user_id, whatsapp_id, phone_number, profile_name)
                SELECT gen_random_uuid(), :owner, n::text, n::text, 'Agence ' || n
                FROM generate_series(1, 10000) AS n
            """),
            {"owner": owner.id},
        )
        db.execute(
            text("""
                INSERT INTO conversations
                    (id, user_id, whatsapp_account_id, contact_id, unread_count, last_message_at)
                SELECT gen_random_uuid(), c.user_id, account.id, c.id, n % 7,
                    now() - n * interval '1 minute'
                FROM contacts AS c
                JOIN generate_series(1, 10000) AS n ON c.whatsapp_id = n::text
                CROSS JOIN (VALUES (CAST(:main_account AS uuid), 1),
                                   (CAST(:second_account AS uuid), 3)) AS account(id, divisor)
                WHERE c.user_id = :owner AND n % account.divisor = 0
            """),
            {"owner": owner.id, "main_account": main_account, "second_account": second_account},
        )
        db.execute(
            text("""
                INSERT INTO messages
                    (id, user_id, conversation_id, direction, message_type, status,
                     content, message_timestamp)
                SELECT gen_random_uuid(), user_id, id, 'inbound', 'text', 'received',
                    'Synthetic customer message ' || n, last_message_at - n * interval '1 minute'
                FROM conversations CROSS JOIN generate_series(0, 2) AS n
                WHERE user_id = :owner AND last_message_at IS NOT NULL
            """),
            {"owner": owner.id},
        )
        db.execute(
            text("""
                INSERT INTO contact_labels (user_id, contact_id, label_id)
                SELECT c.user_id, c.id, label.id
                FROM contacts AS c
                JOIN generate_series(1, 10000) AS n ON c.whatsapp_id = n::text
                CROSS JOIN (VALUES (CAST(:even AS uuid), 2), (CAST(:fifth AS uuid), 5),
                                   (CAST(:tenth AS uuid), 10)) AS label(id, divisor)
                WHERE c.user_id = :owner AND n % label.divisor = 0
            """),
            {"owner": owner.id, "even": even, "fifth": fifth, "tenth": tenth},
        )
        db.execute(
            text("ANALYZE contacts, conversations, messages, customer_labels, contact_labels")
        )

    with api.sessions.kw["bind"].connect() as connection, Session(bind=connection) as db:
        catalog = CustomerLabels(db, owner.id)
        filters = ConversationFilters(
            account_id=second_account, label_id=even, unread=True, search="agence", limit=100
        )
        all_counts = {label.id: label.customer_count for label in catalog.list(account_id=None)}
        account_counts = {
            label.id: label.customer_count for label in catalog.list(account_id=second_account)
        }
        assert all_counts == {SYSTEM_ID: 0, even: 5000, fifth: 2000, tenth: 1000}
        assert account_counts == {SYSTEM_ID: 0, even: 1666, fifth: 666, tenth: 333}
        first_page = get_conversation_history(db, user_id=owner.id, filters=filters)
        second_page = get_conversation_history(
            db,
            user_id=owner.id,
            filters=filters.model_copy(update={"cursor": first_page.next_cursor}),
        )
        items = [*first_page.items, *second_page.items]
        assert len({item.id for item in items}) == 200
        assert all(
            item.unread_count and any(label.id == even for label in item.labels) for item in items
        )
        assert any(len(item.labels) == 3 and item.last_message for item in items)

        statements = []
        event.listen(connection, "before_cursor_execute", lambda *args: statements.append(args[2]))
        reads = {
            "Unfiltered list (30)": lambda: get_conversation_history(
                db, user_id=owner.id, filters=ConversationFilters()
            ),
            "Combined filters (100)": lambda: get_conversation_history(
                db, user_id=owner.id, filters=filters
            ),
            "Conversation detail": lambda: get_conversation(
                db, user_id=owner.id, conversation_id=first_page.items[0].id
            ),
            "All-account counts": lambda: catalog.list(account_id=None),
            "Selected-account counts": lambda: catalog.list(account_id=second_account),
        }
        for name, read in reads.items():
            read()  # Warm up the SQL compilation cache.
            timings = []
            for _ in range(25):
                statements.clear()
                started = perf_counter()
                read()
                timings.append((perf_counter() - started) * 1000)
                assert len(statements) == 1, name
            timings.sort()
            print(f"{name}: p50 {timings[12]:.2f} ms; p95 {timings[23]:.2f} ms; 1 statement")
