from datetime import UTC, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy.orm import Session

from app.conversations.history_service import get_message_history
from app.conversations.models import Message, MessageAttachment
from app.conversations.schemas import HistoryPagination
from app.transcription.models import MessageTranscription


def test_history_includes_transcripts_only_for_the_owners_audio_on_the_page():
    db = Mock(spec=Session)
    user_id, conversation_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    message, lookahead = (
        Message(
            id=uuid4(),
            direction="inbound",
            message_type="audio",
            status="received",
            message_timestamp=now,
        )
        for _ in range(2)
    )
    audio = MessageAttachment(id=uuid4(), message_id=message.id, media_type="audio")
    audio.storage_path = audio.id.hex
    image = MessageAttachment(id=uuid4(), message_id=message.id, media_type="image")
    completed = MessageTranscription(
        id=uuid4(),
        user_id=user_id,
        message_id=message.id,
        attachment_id=audio.id,
        status="completed",
        transcription_text="سلام",
        detected_language="Darija",
        model_name="fihria-asr-0.6b-Q4_K_M",
        processing_duration=1.2,
        retry_count=0,
        created_at=now,
        updated_at=now,
    )
    with (
        patch("app.conversations.history_service.conversation_exists", return_value=True) as owned,
        patch("app.conversations.history_service.list_messages", return_value=[message, lookahead]),
        patch(
            "app.conversations.history_service.list_attachments_for_messages",
            return_value=[audio, image],
        ) as attachments,
        patch(
            "app.conversations.history_service.list_attachment_transcriptions",
            return_value=[completed],
        ) as transcripts,
    ):
        history = get_message_history(
            db,
            user_id=user_id,
            conversation_id=conversation_id,
            pagination=HistoryPagination(limit=1),
        )

    owned.assert_called_once_with(db, user_id=user_id, conversation_id=conversation_id)
    attachments.assert_called_once_with(db, user_id=user_id, message_ids=[message.id])
    transcripts.assert_called_once_with(db, user_id=user_id, attachment_ids=[audio.id])
    audio_data, image_data = history.items[0].model_dump()["attachments"]
    assert audio_data["transcription"]["id"] == completed.id
    assert audio_data["transcription"]["status"] == "completed"
    assert audio_data["transcription"]["transcription_text"] == "سلام"
    assert audio_data["transcription"]["processing_duration"] == 1.2
    assert "user_id" not in audio_data["transcription"]
    assert "claim_token" not in audio_data["transcription"]
    assert image_data["transcription"] is None
    assert history.has_more
