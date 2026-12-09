from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest_plugins = ["tests.gateway.test_google_chat"]

from gateway.platforms.event import ProcessingOutcome


@pytest.mark.asyncio
async def test_same_thread_overlap_second_turn_finishes_first(adapter):
    """Ending the newer same-thread turn first must only clean up its own card."""
    cards = []

    async def create(_chat_id, body):
        card = f"spaces/S/messages/CARD{len(cards) + 1}"
        cards.append((card, body))
        return MagicMock(success=True, message_id=card)

    adapter._create_message = create
    thread = "spaces/S/threads/T"
    await adapter.send_typing("spaces/S", metadata={"thread_id": thread, "_typing_turn_id": "M1"})
    await adapter.send_typing("spaces/S", metadata={"thread_id": thread, "_typing_turn_id": "M2"})
    first_key = ("spaces/S", thread, "M1")
    second_key = ("spaces/S", thread, "M2")
    adapter._patch_message = AsyncMock(return_value=MagicMock(success=True, message_id="patched"))

    second = SimpleNamespace(
        source=SimpleNamespace(chat_id="spaces/S", thread_id=thread),
        message_id="M2", reply_anchor_override=None, text="second question",
    )
    await adapter.on_processing_complete(second, ProcessingOutcome.SUCCESS)

    adapter._patch_message.assert_awaited_once_with(cards[1][0], {"text": "·"})
    assert adapter._typing_messages[first_key] == cards[0][0]
    assert second_key not in adapter._typing_messages


@pytest.mark.asyncio
async def test_watch_dropped_only_after_successful_person_answer(adapter):
    """An unanswered thread and a human event remain admissible; a late watch is dropped."""
    thread = "spaces/S/threads/T"
    watch = SimpleNamespace(
        internal=True,
        metadata={"notification_origin": "process_registry_synthetic"},
        source=SimpleNamespace(chat_id="spaces/S", thread_id=thread),
    )
    human = SimpleNamespace(
        internal=False, metadata={}, source=SimpleNamespace(chat_id="spaces/S", thread_id=thread),
    )
    assert adapter.drop_late_watch_notification(watch) is False
    assert adapter.drop_late_watch_notification(human) is False

    adapter._create_message = AsyncMock(return_value=MagicMock(success=True, message_id="answer"))
    result = await adapter.send("spaces/S", "answer", metadata={"thread_id": thread})
    assert result.success

    late_watch = SimpleNamespace(
        internal=True,
        metadata={"notification_origin": "process_registry_synthetic"},
        source=SimpleNamespace(chat_id="spaces/S", thread_id=thread),
    )
    assert adapter.drop_late_watch_notification(late_watch) is True
    assert late_watch._gateway_accepted is True
    assert adapter.drop_late_watch_notification(human) is False


@pytest.mark.asyncio
async def test_same_thread_watch_without_message_anchor_gets_its_own_card(adapter):
    """The synthetic watch event intentionally has no message anchor in run_notifications."""
    from gateway.platforms.helpers import typing_metadata_for_turn

    cards = []

    async def create(_chat_id, body):
        card = f"spaces/S/messages/CARD{len(cards) + 1}"
        cards.append((card, body))
        return MagicMock(success=True, message_id=card)

    adapter._create_message = create
    thread = "spaces/S/threads/T"
    await adapter.send_typing("spaces/S", metadata={"thread_id": thread, "_typing_turn_id": "M1"})
    # A gateway-injected process event has source.message_id=None, so this turn has no anchor.
    watch_metadata = typing_metadata_for_turn(adapter, "spaces/S", None, {"thread_id": thread})
    await adapter.send_typing("spaces/S", metadata=watch_metadata)

    first = SimpleNamespace(
        source=SimpleNamespace(chat_id="spaces/S", thread_id=thread),
        message_id="M1", reply_anchor_override=None, text="human question",
    )
    watch = SimpleNamespace(
        source=SimpleNamespace(chat_id="spaces/S", thread_id=thread),
        message_id=None, reply_anchor_override=None, text="watch notification",
    )
    adapter._patch_message = AsyncMock(return_value=MagicMock(success=True, message_id="patched"))
    await adapter.on_processing_complete(watch, ProcessingOutcome.SUCCESS)
    assert len(cards) == 2, "the anchor-less watch turn should have its own thinking card"
    assert adapter._typing_messages[("spaces/S", thread, "M1")] == cards[0][0]
    await adapter.on_processing_complete(first, ProcessingOutcome.SUCCESS)
