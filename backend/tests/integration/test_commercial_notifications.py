from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.orm import sessionmaker

from app.assistance.models import ConversationAssistance
from app.commercial.refresh import refresh_batch
from app.notifications.queries import NOTIFICATIONS_CHANNEL
from app.notifications.service import process_reminders
from tests.integration.test_commercial_actions import (
    api,
    document,
    fiche,
    label_api,
    publish,
    queue,
    sales,
    task,
)
from tests.integration.test_conversation_assistance import account_threads, resolve, stage
from tests.unit.customer_intelligence.wire import event

__all__ = ["api", "label_api"]
ROOT = "/api/v1/notifications"


def inbox(api, **filters):
    return api.client.get(ROOT, headers=api.owner.headers, params=filters).raise_for_status().json()


def item(api, record_id):
    return next(row for row in inbox(api)["items"] if row["record_id"] == str(record_id))


def mark(api, notification_id, read, *, principal=None):
    return api.client.patch(
        f"{ROOT}/{notification_id}", headers=(principal or api.owner).headers, json={"read": read},
    )


def test_assistance_episodes_are_commit_visible_and_reads_are_owner_and_account_scoped(api):
    threads = account_threads(api)
    account, other_account = threads
    first, second = threads.values()
    stage(api, first, "Ordinary message")
    assert inbox(api)["unread"] == 0
    publish(api, first, "Rappelez-moi.", event("call_requested"))
    publish(api, first, "Si possible, rappelez-moi aussi demain.", event("call_requested"))
    publish(api, second, "Je souhaite un rappel.", event("call_requested"))
    all_items = inbox(api, limit=1)
    assert all_items["unread"] == 2
    assert all_items["items"][0]["kind"] == "assistance"
    next_page = inbox(api, cursor=all_items["next_cursor"])
    assert next_page["unread"] == 2 and next_page["next_cursor"] is None
    assert next_page["items"][0]["id"] != all_items["items"][0]["id"]
    assert api.client.get(ROOT, params={"cursor": all_items["next_cursor"], "account_id": account},
                          headers=api.owner.headers).status_code == 422
    first_row = inbox(api, account_id=account)["items"][0]
    assert first_row["conversation_id"] == str(first)
    assert first_row["control"] == "assistance" and first_row["record_id"] == "1"
    assert mark(api, first_row["id"], True, principal=api.other).status_code == 404
    assert api.client.patch(f"{ROOT}/{first_row['id']}", headers={
        **api.owner.headers, "Origin": "https://untrusted.example",
    }, json={"read": True}).status_code == 403
    assert mark(api, first_row["id"], True).status_code == 204
    assert mark(api, first_row["id"], True).status_code == 204
    assert inbox(api, unread_only=True)["unread"] == 1
    assert queue(api, action_type="assistance")["counts"]["total"] == 2
    assert mark(api, first_row["id"], False).status_code == 204
    assert api.client.post(f"{ROOT}/read-all", params={"account_id": other_account},
                           headers=api.owner.headers).status_code == 204
    assert inbox(api)["unread"] == 1
    assert api.client.get(f"{ROOT}/unread", headers=api.other.headers).json() == {"unread": 0}
    assert api.client.get(ROOT).status_code == 401

    selected = queue(api, action_type="assistance", account_id=account)["items"][0]
    assert resolve(api, first, selected["navigation"]["revision"]).status_code == 200
    assert inbox(api, account_id=account)["items"][0]["state"] == "inactive"
    publish(api, first, "J’ai besoin d’un nouveau rappel.", event("call_requested"))
    reopened = inbox(api, account_id=account)
    assert reopened["unread"] == 2
    assert reopened["items"][0]["record_id"] != first_row["record_id"]


def test_due_callback_waits_for_fresh_permission_and_changes_in_place(api):
    thread = next(iter(account_threads(api).values()))
    publish(api, thread, "Appelez-moi.", event("call_requested"))
    # Date is saved with Casablanca's offset, and compared by its actual instant.
    zone = ZoneInfo("Africa/Casablanca")
    due = (datetime.now(UTC) - timedelta(hours=1)).astimezone(zone)
    saved = sales(api, thread, task("callback", "scheduled", due_at=due.isoformat()))
    assert refresh_batch(api.sessions, owner=api.owner.id) == 2
    publish(api, thread, "Ne m’appelez plus.", event("call_refused"))

    assert process_reminders(api.sessions) == 0
    assert refresh_batch(api.sessions, owner=api.owner.id) == 1
    assert process_reminders(api.sessions) == 1
    notice = item(api, saved["id"])
    assert notice["kind"] == "callback_due" and notice["call_status"] == "refused"
    assert notice["control"] == "fiche_sales_record"
    assert datetime.fromisoformat(notice["due_at"]) == due
    assert mark(api, notice["id"], True).status_code == 204
    publish(api, thread, "Vous pouvez finalement m’appeler.", event("call_requested"))
    checking = item(api, saved["id"])
    assert checking["state"] == "checking" and checking["call_status"] is None
    assert refresh_batch(api.sessions, owner=api.owner.id) == 1
    assert process_reminders(api.sessions) == 0
    refreshed = item(api, saved["id"])
    assert refreshed["id"] == notice["id"] and refreshed["call_status"] == "allowed"
    assert refreshed["read_at"] is not None
    assert fiche(api, thread)["sales"]["records"][0]["entry"]["status"] == "scheduled"


def test_due_processing_skips_completed_and_future_work_and_recovers_with_concurrent_workers(api):
    thread = next(iter(account_threads(api).values()))
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    past = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    to_complete = sales(api, thread, task("follow_up", "scheduled", due_at=past))
    to_move = sales(api, thread, task("follow_up", "scheduled", due_at=future))
    still_future = sales(api, thread, task("follow_up", "scheduled", due_at=future))
    assert refresh_batch(api.sessions, owner=api.owner.id) == 2

    sales(api, thread, task("follow_up", "completed", due_at=past), to_complete["id"])
    assert process_reminders(api.sessions) == 0
    sales(api, thread, task("follow_up", "scheduled", due_at=past), to_move["id"])
    overdue = sales(api, thread, task("quotation", due_at=past))
    assert refresh_batch(api.sessions, owner=api.owner.id) == 1
    independent = sessionmaker(bind=api.sessions.kw["bind"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        batches = [pool.submit(process_reminders, independent, limit=1) for _ in range(2)]
        assert sum(batch.result() for batch in batches) == 2
    assert process_reminders(independent) == 0
    visible = inbox(api)["items"]
    assert {row["record_id"] for row in visible} == {to_move["id"], overdue["id"]}
    assert {row["kind"] for row in visible} == {"follow_up_due", "overdue_action"}
    assert to_complete["id"] not in {row["record_id"] for row in visible}
    assert still_future["id"] not in {row["record_id"] for row in visible}

    sales(api, thread, {**task("follow_up", "scheduled", due_at=past), "title": "Titre modifié"}, to_move["id"])
    assert refresh_batch(api.sessions, owner=api.owner.id) == 1
    assert process_reminders(independent) == 0
    assert item(api, to_move["id"])["title"] == "Titre modifié"


def test_document_notification_is_per_received_occurrence_and_read_does_not_verify(api):
    thread = next(iter(account_threads(api).values()))
    saved = sales(api, thread, document("requested"))
    assert refresh_batch(api.sessions, owner=api.owner.id) == 2
    assert process_reminders(api.sessions) == 0
    sales(api, thread, document("received"), saved["id"])
    assert refresh_batch(api.sessions, owner=api.owner.id) == 1
    assert process_reminders(api.sessions) == 1
    notice = item(api, saved["id"])
    assert notice["kind"] == "document_verification" and notice["due_at"] is None
    assert mark(api, UUID(notice["id"]), True).status_code == 204
    assert queue(api, action_type="document_verification")["counts"]["total"] == 1
    sales(api, thread, document("verified"), saved["id"])
    assert refresh_batch(api.sessions, owner=api.owner.id) == 1
    assert process_reminders(api.sessions) == 0
    assert item(api, saved["id"])["state"] == "inactive"
    sales(api, thread, document("received"), saved["id"])
    assert refresh_batch(api.sessions, owner=api.owner.id) == 1
    assert process_reminders(api.sessions) == 1
    assert inbox(api)["unread"] == 1
    assert inbox(api)["items"][0]["id"] != notice["id"]


def test_postgresql_notifies_the_owner_only_after_commit(api):
    thread = next(iter(account_threads(api).values()))
    engine = api.sessions.kw["bind"]
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql(f"LISTEN {NOTIFICATIONS_CHANNEL}")
        listener = connection.connection.driver_connection
        with api.sessions() as db:
            db.add(ConversationAssistance(
                user_id=api.owner.id, conversation_id=thread, revision=1, opened_revision=1,
                opened_at=datetime.now(UTC),
            ))
            db.flush()
            assert not list(listener.notifies(timeout=0.05, stop_after=1))
            db.rollback()
        assert inbox(api)["items"] == []
        assert not list(listener.notifies(timeout=0.05, stop_after=1))
        publish(api, thread, "Rappelez-moi.", event("call_requested"))
        committed = list(listener.notifies(timeout=1, stop_after=1))
        assert [notice.payload for notice in committed] == [str(api.owner.id)]
        assert inbox(api)["unread"] == 1
