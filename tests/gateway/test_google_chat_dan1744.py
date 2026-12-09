"""DAN-1744: Google Chat answers and thinking cards remain isolated by thread."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import logging

from gateway.config import Platform
from gateway.platforms.event import MessageEvent, ProcessingOutcome
from gateway.session import SessionSource
from tests.gateway.test_google_chat import GoogleChatAdapter, _base_config


_SPACE = "spaces/AAQAHj8MQMc"
_THREAD_ONE = f"{_SPACE}/threads/LBql5cQnhuE"
_THREAD_TWO = f"{_SPACE}/threads/OTHER"


def _source(thread_id=_THREAD_ONE):
    return SessionSource(
        platform=Platform("google_chat"),
        chat_id=_SPACE,
        thread_id=thread_id,
        user_id="users/12345",
    )


@pytest.fixture
def adapter(tmp_path):
    from plugins.platforms.google_chat.adapter import _ThreadCountStore

    instance = GoogleChatAdapter(_base_config())
    instance._thread_count_store = _ThreadCountStore(tmp_path / "thread-counts.json")
    instance._message_handler = AsyncMock()
    instance._create_message = AsyncMock(side_effect=lambda _chat, _body: SimpleNamespace(
        success=True, message_id="spaces/S/messages/ANSWER", raw_response=None))
    instance._patch_message = AsyncMock(return_value=SimpleNamespace(
        success=True, message_id="spaces/S/messages/THINK"))
    return instance


@pytest.mark.asyncio
async def test_success_with_stranded_card_patches_dot_without_sorry_or_alert(adapter, monkeypatch):
    from plugins.platforms.google_chat import adapter as module

    monkeypatch.setattr(module, "_owner_alert", lambda *_: pytest.fail("success raised owner alert"), raising=False)
    adapter._typing_messages[(_SPACE, _THREAD_ONE)] = "spaces/S/messages/THINK"
    event = MessageEvent(text="question", source=_source())

    await adapter.on_processing_complete(event, ProcessingOutcome.SUCCESS)

    assert adapter._patch_message.await_args.args == ("spaces/S/messages/THINK", {"text": "·"})
    assert (_SPACE, _THREAD_ONE) not in adapter._typing_messages


@pytest.mark.asyncio
async def test_failed_turn_keeps_sorry_line_and_owner_alert(adapter, monkeypatch):
    from plugins.platforms.google_chat import adapter as module

    alerts = []
    monkeypatch.setattr(module, "_owner_alert", lambda event, outcome: alerts.append((event, outcome)))
    adapter._typing_messages[(_SPACE, _THREAD_ONE)] = "spaces/S/messages/THINK"
    event = MessageEvent(text="question", source=_source())

    await adapter.on_processing_complete(event, ProcessingOutcome.FAILURE)

    assert adapter._patch_message.await_args.args[1]["text"] == module._NO_ANSWER_LINE
    assert alerts == [(event, ProcessingOutcome.FAILURE)]


@pytest.mark.asyncio
async def test_overlapping_threads_keep_their_own_thinking_cards(adapter):
    created = []

    async def create_card(_chat_id, body):
        message_id = f"spaces/S/messages/CARD{len(created) + 1}"
        created.append((message_id, body))
        return SimpleNamespace(success=True, message_id=message_id)

    adapter._create_message = AsyncMock(side_effect=create_card)
    adapter._patch_message.side_effect = lambda name, _body: SimpleNamespace(success=True, message_id=name)
    await adapter.send_typing(_SPACE, metadata={"thread_id": _THREAD_ONE})
    await adapter.send_typing(_SPACE, metadata={"thread_id": _THREAD_TWO})
    event = MessageEvent(text="answer one", source=_source(_THREAD_ONE))

    await adapter.send(_SPACE, "answer one", metadata={"thread_id": _THREAD_ONE})
    await adapter.on_processing_complete(event, ProcessingOutcome.SUCCESS)

    assert created[0][1]["thread"]["name"] == _THREAD_ONE
    assert created[1][1]["thread"]["name"] == _THREAD_TWO
    assert adapter._typing_messages[(_SPACE, _THREAD_TWO)] == "spaces/S/messages/CARD2"
    assert [call.args[0] for call in adapter._patch_message.await_args_list] == ["spaces/S/messages/CARD1"]


def _typing_metadata_for(adapter, turn_id):
    return {"thread_id": _THREAD_ONE, "_google_chat_turn_id": turn_id}


def test_status_metadata_for_turn_carries_event_identity(adapter):
    metadata = adapter.status_metadata_for_turn(_SPACE, "TURN_A", {"thread_id": _THREAD_ONE})

    assert metadata == {"thread_id": _THREAD_ONE, "_google_chat_turn_id": "TURN_A"}


@pytest.mark.asyncio
async def test_same_thread_watch_overlap_replay_keeps_each_turns_card(adapter):
    """Replay of the 18:29Z sequence: A completes after same-thread B starts."""
    created = []

    async def create_card(_chat_id, _body):
        message_id = f"spaces/S/messages/CARD{len(created) + 1}"
        created.append(message_id)
        return SimpleNamespace(success=True, message_id=message_id)

    adapter._create_message = AsyncMock(side_effect=create_card)
    turn_a_metadata = _typing_metadata_for(adapter, "TURN_A")
    await adapter.send_typing(_SPACE, metadata=turn_a_metadata)
    await adapter.send(_SPACE, "answer A", reply_to="TURN_A", metadata=turn_a_metadata)
    await adapter.stop_typing(_SPACE, metadata=turn_a_metadata)
    await adapter.send_typing(_SPACE, metadata=_typing_metadata_for(adapter, "TURN_B"))

    await adapter.on_processing_complete(
        MessageEvent(text="answer A", message_id="TURN_A", source=_source()),
        ProcessingOutcome.SUCCESS,
    )

    assert adapter._patch_message.await_args_list[0].args == (created[0], {"text": "answer A"})
    assert adapter._typing_messages

    await adapter.on_processing_complete(
        MessageEvent(text="answer B", message_id="TURN_B", source=_source()),
        ProcessingOutcome.SUCCESS,
    )
    assert [call.args[0] for call in adapter._patch_message.await_args_list] == created


@pytest.mark.asyncio
@pytest.mark.parametrize("completion_order", [("A", "B"), ("B", "A")])
async def test_anchorless_watch_overlap_replay_keeps_each_turns_card(adapter, completion_order):
    """The 18:29Z watch event has no reply anchor; each started turn still owns its card."""
    created = []

    async def create_card(_chat_id, _body):
        message_id = f"spaces/S/messages/CARD{len(created) + 1}"
        created.append(message_id)
        return SimpleNamespace(success=True, message_id=message_id)

    adapter._create_message = AsyncMock(side_effect=create_card)
    from gateway.platforms.base import _thread_metadata_for_event
    from gateway.platforms.helpers import ensure_event_turn_identity

    event_a = MessageEvent(text="watch turn A", source=_source(), metadata={"thread_id": _THREAD_ONE})
    event_b = MessageEvent(text="watch turn B", source=_source(), metadata={"thread_id": _THREAD_ONE})
    ensure_event_turn_identity(event_a)
    ensure_event_turn_identity(event_b)
    assert event_a._hermes_turn_id != event_b._hermes_turn_id
    assert "_hermes_turn_id" not in event_a.metadata
    metadata_a = _thread_metadata_for_event(event_a)
    metadata_b = _thread_metadata_for_event(event_b)
    await adapter.send_typing(_SPACE, metadata=metadata_a)
    await adapter.send_typing(_SPACE, metadata=metadata_b)

    for turn in completion_order:
        metadata = metadata_a if turn == "A" else metadata_b
        event = event_a if turn == "A" else event_b
        event.text = f"answer {turn}"
        await adapter.send(_SPACE, f"answer {turn}", metadata=metadata)
        await adapter.on_processing_complete(event, ProcessingOutcome.SUCCESS)

    assert len(created) == 2
    expected = [(created[0 if turn == "A" else 1], {"text": f"answer {turn}"})
                for turn in completion_order]
    assert [call.args for call in adapter._patch_message.await_args_list] == expected
    assert not adapter._typing_messages


@pytest.mark.asyncio
async def test_same_thread_turn_b_can_finish_before_turn_a(adapter):
    created = []

    async def create_card(_chat_id, _body):
        message_id = f"spaces/S/messages/CARD{len(created) + 1}"
        created.append(message_id)
        return SimpleNamespace(success=True, message_id=message_id)

    adapter._create_message = AsyncMock(side_effect=create_card)
    await adapter.send_typing(_SPACE, metadata=_typing_metadata_for(adapter, "TURN_A"))
    await adapter.send_typing(_SPACE, metadata=_typing_metadata_for(adapter, "TURN_B"))

    await adapter.on_processing_complete(
        MessageEvent(text="answer B", message_id="TURN_B", source=_source()),
        ProcessingOutcome.SUCCESS,
    )
    assert adapter._patch_message.await_args.args == (created[1], {"text": "·"})
    assert len(adapter._typing_messages) == 1

    await adapter.on_processing_complete(
        MessageEvent(text="answer A", message_id="TURN_A", source=_source()),
        ProcessingOutcome.SUCCESS,
    )
    assert [call.args[0] for call in adapter._patch_message.await_args_list] == [created[1], created[0]]


@pytest.mark.asyncio
async def test_late_watch_notification_after_answer_is_accepted_and_dropped(adapter, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="gateway.platforms.google_chat")
    from gateway.platforms.base import BasePlatformAdapter

    event = MessageEvent(text="answer", source=_source(), metadata={"thread_id": _THREAD_ONE})
    notification = MessageEvent(
        text="background process finished",
        source=_source(),
        internal=True,
        metadata={"notification_origin": "process_registry_synthetic"},
    )
    parent_handler = AsyncMock()
    monkeypatch.setattr(BasePlatformAdapter, "handle_message", parent_handler)

    await adapter.send(_SPACE, "the answer", metadata={"thread_id": _THREAD_ONE})
    await adapter.handle_message(notification)
    await adapter.on_processing_complete(event, ProcessingOutcome.SUCCESS)

    assert adapter._create_message.await_count == 1
    assert parent_handler.await_count == 0
    assert notification._gateway_accepted is True
    assert "dropping late watch notification" in caplog.text
    assert adapter._patch_message.await_count == 0


@pytest.mark.asyncio
async def test_cron_send_does_not_take_over_a_persons_thinking_card(adapter):
    card = "spaces/S/messages/PERSON"
    adapter._typing_messages[(_SPACE, _THREAD_ONE)] = card

    await adapter.send(_SPACE, "scheduled report", metadata={"job_id": "daily", "thread_id": _THREAD_ONE})

    assert adapter._typing_messages[(_SPACE, _THREAD_ONE)] == card
    assert adapter._patch_message.await_count == 0
    assert adapter._create_message.await_count == 1


@pytest.mark.asyncio
async def test_successful_image_send_marks_thread_answered(adapter):
    result = await adapter.send_image(
        _SPACE, "https://example.test/image.png", metadata={"thread_id": _THREAD_ONE})

    assert result.success is True
    assert (_SPACE, _THREAD_ONE) in adapter._answered_threads


@pytest.mark.asyncio
async def test_successful_attachment_send_marks_thread_answered(adapter, monkeypatch, tmp_path):
    from plugins.platforms.google_chat.adapter import SendResult

    async def successful_file_send(*_args, **_kwargs):
        return SendResult(success=True, message_id="spaces/S/messages/FILE")

    monkeypatch.setattr(adapter, "_send_file", successful_file_send)
    result = await adapter.send_document(
        _SPACE, str(tmp_path / "answer.pdf"), metadata={"thread_id": _THREAD_ONE})

    assert result.success is True
    assert (_SPACE, _THREAD_ONE) in adapter._answered_threads


@pytest.mark.asyncio
async def test_successful_card_send_marks_thread_answered(adapter):
    result = await adapter.send_card(
        _SPACE, {"cardId": "answer", "card": {}}, metadata={"thread_id": _THREAD_ONE})

    assert result.success is True
    assert (_SPACE, _THREAD_ONE) in adapter._answered_threads


@pytest.mark.asyncio
async def test_slash_command_stranded_card_gets_dot_without_sorry(adapter, monkeypatch):
    from plugins.platforms.google_chat import adapter as module

    monkeypatch.setattr(module, "_owner_alert", lambda *_: pytest.fail("slash command raised owner alert"), raising=False)
    adapter._typing_messages[(_SPACE, _THREAD_ONE)] = "spaces/S/messages/SLASH"
    event = MessageEvent(text="/help", source=_source())

    await adapter.on_processing_complete(event, ProcessingOutcome.FAILURE)

    assert adapter._patch_message.await_args.args == ("spaces/S/messages/SLASH", {"text": "·"})


@pytest.mark.asyncio
async def test_watch_notification_during_unanswered_turn_still_enters_gateway(adapter, monkeypatch):
    from gateway.platforms.base import BasePlatformAdapter

    notification = MessageEvent(
        text="background process finished",
        source=_source(),
        internal=True,
        metadata={"notification_origin": "process_registry_synthetic"},
    )
    parent_handler = AsyncMock()
    monkeypatch.setattr(BasePlatformAdapter, "handle_message", parent_handler)

    await adapter.handle_message(notification)

    parent_handler.assert_awaited_once_with(notification)


@pytest.mark.asyncio
async def test_late_watch_notification_bypasses_durable_turn_admission(adapter, monkeypatch):
    from gateway import session_authorities, session_automation, session_detached, session_local_recovery
    from gateway.run_notifications import GatewayNotificationsMixin

    class Runner(GatewayNotificationsMixin):
        adapters = {}

        def _build_process_event_source(self, _evt):
            return _source()

        def _resolve_injection_adapter(self, _platform_name, _source=None):
            return adapter

    runner = Runner()
    await adapter.send(_SPACE, "the answer", metadata={"thread_id": _THREAD_ONE})
    admit = AsyncMock()
    monkeypatch.setattr(session_local_recovery, "restore_completion_route", lambda *_: None)
    monkeypatch.setattr(session_detached, "follow_detached_pin", AsyncMock(side_effect=lambda _runner, evt: evt))
    monkeypatch.setattr(session_authorities, "active_authority", lambda _runner: object())
    monkeypatch.setattr(session_automation, "admit_process_notice", admit)
    notification = {
        "type": "watch_match",
        "platform": "google_chat",
        "session_key": "agent:main:google_chat:group:spaces/AAQAHj8MQMc:thread",
        "chat_id": _SPACE,
        "thread_id": _THREAD_ONE,
        "user_id": "users/12345",
    }

    delivered = await runner._inject_watch_notification("watch completed", notification)

    assert delivered is True
    admit.assert_not_awaited()
