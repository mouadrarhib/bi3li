from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.realtime.schemas import ConversationEvent, ConversationEventData
from app.realtime.service import event_transaction


@pytest.mark.parametrize("commit_fails", [False, True])
def test_events_publish_only_after_successful_commit(commit_fails):
    db = MagicMock(spec=Session)
    commit = db.begin.return_value.__exit__
    if commit_fails:
        commit.side_effect = SQLAlchemyError("commit failed")
    user_id = uuid4()
    notification = ConversationEvent(
        type="conversation.read", data=ConversationEventData(conversation_id=uuid4())
    )

    def publish_after_commit(*_args):
        commit.assert_called_once_with(None, None, None)

    publish = Mock(side_effect=publish_after_commit)
    if commit_fails:
        with pytest.raises(SQLAlchemyError), event_transaction(db, publish) as events:
            events.append((user_id, notification))
        publish.assert_not_called()
    else:
        with event_transaction(db, publish) as events:
            events.append((user_id, notification))
            publish.assert_not_called()
        publish.assert_called_once_with(user_id, notification)
