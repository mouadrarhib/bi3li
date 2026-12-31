from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.labels import queries
from app.labels.schemas import LabelCreate, LabelUpdate
from app.labels.service import ContactNotFound, CustomerLabels, LabelNotFound, SystemLabelImmutable


@pytest.fixture
def labels():
    return CustomerLabels(MagicMock(), uuid4())


def test_create_preserves_accents_and_normalizes_key(labels, monkeypatch):
    label_id = uuid4()
    save = Mock(return_value=SimpleNamespace(id=label_id, name="À rappeler", color="blue"))
    monkeypatch.setattr(queries, "create_label", save)

    with patch("app.realtime.service.connection_manager.publish") as publish:
        label = labels.create(LabelCreate(name="  A\u0300 rappeler  ", color="blue"))

    save.assert_called_once_with(
        labels.db,
        user_id=labels.user_id,
        name="À rappeler",
        normalized_name="à rappeler",
        color="blue",
    )
    assert label.id == label_id
    assert label.kind == "custom"
    owner, notification = publish.call_args.args
    assert owner == labels.user_id
    assert notification.type == "label.created" and notification.data.label_id == label.id


def test_no_label_event_when_commit_fails(labels, monkeypatch):
    monkeypatch.setattr(queries, "delete_label", Mock(return_value=True))
    labels.db.begin.return_value.__exit__.side_effect = RuntimeError("Commit failed")

    with (
        patch("app.realtime.service.connection_manager.publish") as publish,
        pytest.raises(RuntimeError, match="Commit failed"),
    ):
        labels.delete(uuid4())

    publish.assert_not_called()


@pytest.mark.parametrize("payload", [{}, {"name": None}, {"color": None}, {"disabled": True}])
def test_invalid_updates_are_rejected(payload):
    with pytest.raises(ValidationError):
        LabelUpdate.model_validate(payload)


@pytest.mark.parametrize("name", ["  ", "a\x00b", "a\nb", "a\ud800b", "a" * 81, "\u0344" * 80])
def test_invalid_names_are_rejected(name):
    with pytest.raises(ValidationError):
        LabelCreate(name=name, color="blue")


def test_system_label_cannot_be_written(labels):
    system_id = "system:human_assistance"
    with pytest.raises(SystemLabelImmutable):
        labels.update(system_id, LabelUpdate(color="green"))
    with pytest.raises(SystemLabelImmutable):
        labels.delete(system_id)
    for assigned in (True, False):
        with pytest.raises(SystemLabelImmutable):
            labels.set_assignment(uuid4(), system_id, assigned=assigned)

    labels.db.begin.assert_not_called()


@pytest.mark.parametrize(
    ("owns_contact", "owns_label", "expected"),
    [
        (False, True, ContactNotFound),
        (True, False, LabelNotFound),
    ],
)
def test_assignment_checks_both_owners(labels, monkeypatch, owns_contact, owns_label, expected):
    monkeypatch.setattr(queries, "lock_contact", Mock(return_value=owns_contact))
    monkeypatch.setattr(queries, "lock_label", Mock(return_value=owns_label))
    assign = Mock()
    monkeypatch.setattr(queries, "assign_label", assign)

    with pytest.raises(expected):
        labels.set_assignment(uuid4(), uuid4(), assigned=True)

    assign.assert_not_called()
