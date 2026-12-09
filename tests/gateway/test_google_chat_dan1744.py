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


@pytest.mark.asyncio
@pytest.mark.parametrize("completion_order", [("person", "watch"), ("watch", "person")])
async def test_real_runner_anchorless_overlap(adapter, monkeypatch, completion_order):
    """Base refresh plus the proxy runner's typing start must share one owner."""
    import asyncio
    import aiohttp
    from tests.gateway.test_queued_followup_processing_hooks import _make_runner

    runner = _make_runner(adapter)
    monkeypatch.setattr(runner, "_get_proxy_url", lambda: "https://proxy.invalid")
    monkeypatch.setattr(runner, "_proxy_stream_consumer", lambda *_: None)
    entered = {name: asyncio.Event() for name in completion_order}
    release = {name: asyncio.Event() for name in completion_order}
    created, patched = [], []
    owner = None

    async def create(_chat, body):
        name = f"card-{len(created)}"
        created.append(name)
        return SimpleNamespace(success=True, message_id=name)

    async def patch(name, body):
        patched.append((owner, name, body["text"]))
        return SimpleNamespace(success=True, message_id=name)

    class Response:
        status = 200
        def __init__(self, name):
            self.name, self.content = name, self
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            pass
        async def iter_any(self):
            entered[self.name].set()
            await release[self.name].wait()
            yield b'data: {"choices":[{"delta":{"content":"answer"}}]}\ndata: [DONE]\n'

    class Session:
        def __init__(self, **_):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            pass
        def post(self, _url, *, json, headers):
            return Response(json["messages"][-1]["content"])

    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    adapter._create_message = AsyncMock(side_effect=create)
    adapter._patch_message = AsyncMock(side_effect=patch)

    async def handler(event):
        result = await runner._run_agent(
            message=event.text, context_prompt="", history=[], source=event.source,
            session_id=event.text, session_key=event.text, event_message_id=event.message_id)
        await runner._hmwa_stop_typing_for_turn(event, event.source)
        return result["final_response"]

    adapter.set_message_handler(handler)
    events = {
        "person": MessageEvent(text="person", source=_source(), message_id="person-message"),
        "watch": MessageEvent(text="watch", source=_source(), internal=True,
                              metadata={"notification_origin": "process_registry_synthetic"}),
    }
    tasks = []
    try:
        for name in ("person", "watch"):
            tasks.append(asyncio.create_task(adapter._process_message_in_task(events[name], name)))
            await asyncio.wait_for(entered[name].wait(), 5)
        for name in completion_order:
            owner = name
            release[name].set()
            await asyncio.wait_for(tasks[0 if name == "person" else 1], 5)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert len(created) == 2
    assert patched == [(name, created[0 if name == "person" else 1], "answer")
                       for name in completion_order]
    assert not adapter._typing_messages
    assert not adapter._typing_card_inflight
    assert not adapter._orphan_typing_messages
    assert all("_hermes_turn_id" not in event.metadata for event in events.values())


@pytest.mark.asyncio
async def test_real_runner_queued_anchorless_followup(adapter, monkeypatch, tmp_path):
    """A finished opener must never own the queued synthetic turn's typing card."""
    from tests.gateway.test_queued_followup_processing_hooks import (
        _make_runner, _install_fake_agent, _TwoTurnAgent,
    )
    _TwoTurnAgent.calls = []
    _install_fake_agent(monkeypatch, tmp_path, _TwoTurnAgent)
    runner = _make_runner(adapter)
    created, patches = [], []

    async def create(_chat, _body):
        name = f"card-{len(created)}"
        created.append(name)
        return SimpleNamespace(success=True, message_id=name)

    async def patch(name, body):
        patches.append((name, body["text"]))
        return SimpleNamespace(success=True, message_id=name)

    adapter._create_message = AsyncMock(side_effect=create)
    adapter._patch_message = AsyncMock(side_effect=patch)
    first = MessageEvent(text="first", source=_source(), message_id="person-message")
    queued = MessageEvent(text="queued", source=_source(), internal=True,
                          metadata={"notification_origin": "process_registry_synthetic"})
    key = runner._session_key_for_source(first.source)
    adapter._pending_messages[key] = queued

    async def handler(event):
        result = await runner._run_agent(
            message=event.text, context_prompt="", history=[], source=event.source,
            session_id="queued-test", session_key=key, event_message_id=event.message_id)
        await runner._hmwa_stop_typing_for_turn(event, event.source)
        return None if result.get("already_sent") else result["final_response"]

    adapter.set_message_handler(handler)
    await adapter._process_message_in_task(first, key)
    assert _TwoTurnAgent.calls == ["first", "queued"]
    assert len(created) == 2, (created, patches, adapter._typing_messages)
    assert patches == [(created[0], "done-1"), (created[1], "done-2")]
    assert not adapter._typing_messages
    assert not adapter._typing_card_inflight
    assert not adapter._orphan_typing_messages
    assert first._hermes_turn_id != queued._hermes_turn_id
    assert "_hermes_turn_id" not in queued.metadata


@pytest.mark.asyncio
async def test_producer_google_chat_turn_closes_its_own_card(adapter):
    """Complete-only Google Chat still needs the producer's delivery completion hook."""
    import asyncio
    from gateway.session_producer_lifecycle import _open

    created = asyncio.Event()
    async def create(_chat, _body):
        created.set()
        return SimpleNamespace(success=True, message_id="producer-card")
    adapter._create_message = AsyncMock(side_effect=create)
    authority = SimpleNamespace(
        producer_turns={"admission": None},
        runner=SimpleNamespace(_adapter_for_source=lambda _: adapter))
    event = MessageEvent(text="watch", source=_source(), internal=True)
    bracket = await _open(authority, {"admission_id": "admission"}, event)
    try:
        await asyncio.wait_for(created.wait(), 5)
    finally:
        await bracket.close(ProcessingOutcome.SUCCESS)
    assert [call.args for call in adapter._patch_message.await_args_list] == [("producer-card", {"text": "·"})]
    assert not adapter._typing_messages


def test_private_turn_identity_never_reaches_other_platform_metadata():
    from gateway.platforms.base import _thread_metadata_for_event
    from gateway.platforms.helpers import event_turn_scope

    owner = MessageEvent(text="person", source=_source())
    foreign = MessageEvent(text="person", source=SessionSource(
        platform=Platform.TELEGRAM, chat_id="other", thread_id="thread"),
        metadata={"_hermes_turn_id": "untrusted"})
    with event_turn_scope(owner):
        outgoing = _thread_metadata_for_event(foreign)
    assert "_hermes_turn_id" not in outgoing
    assert "_hermes_turn_id" not in owner.metadata
    assert not hasattr(foreign, "_hermes_turn_id")


@pytest.mark.asyncio
async def test_refresh_during_answer_patch_does_not_create_another_card(adapter):
    import asyncio
    from gateway.platforms.base import _thread_metadata_for_event
    from gateway.platforms.helpers import ensure_event_turn_identity
    event = MessageEvent(text="person", source=_source())
    ensure_event_turn_identity(event)
    metadata = _thread_metadata_for_event(event)
    await adapter.send_typing(_SPACE, metadata=metadata)
    entered, release = asyncio.Event(), asyncio.Event()
    async def patch(name, _body):
        entered.set()
        await release.wait()
        return SimpleNamespace(success=True, message_id=name)
    adapter._patch_message.side_effect = patch
    task = asyncio.create_task(adapter.send(_SPACE, "answer", metadata=metadata))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        # A concurrent turn's stop can release the shared transport pause.
        await adapter._stop_typing_refresh(_SPACE, metadata={"thread_id": _THREAD_ONE, "_hermes_turn_id": "other"})
        await adapter.send_typing(_SPACE, metadata=metadata)
    finally:
        release.set()
        await task
    await adapter.on_processing_complete(event, ProcessingOutcome.SUCCESS)
    assert adapter._create_message.await_count == 1
    assert not adapter._typing_messages


@pytest.mark.asyncio
async def test_completion_reaps_a_card_created_after_refresh_cancellation(adapter):
    import asyncio
    from gateway.platforms.base import _thread_metadata_for_event
    from gateway.platforms.helpers import ensure_event_turn_identity
    event = MessageEvent(text="watch", source=_source(), internal=True)
    ensure_event_turn_identity(event)
    entered, release = asyncio.Event(), asyncio.Event()
    async def create(_chat, _body):
        entered.set()
        await release.wait()
        return SimpleNamespace(success=True, message_id="late-card")
    adapter._create_message.side_effect = create
    typing = asyncio.create_task(adapter.send_typing(_SPACE, metadata=_thread_metadata_for_event(event)))
    await asyncio.wait_for(entered.wait(), 5)
    typing.cancel()
    await asyncio.gather(typing, return_exceptions=True)
    completion = asyncio.create_task(adapter.on_processing_complete(event, ProcessingOutcome.SUCCESS))
    # Queue the release after completion gets its first scheduling step.
    asyncio.get_running_loop().call_soon(release.set)
    await asyncio.wait_for(completion, 5)
    for inflight in list(adapter._typing_card_inflight.values()):
        await asyncio.wait_for(inflight.wait(), 5)
    assert [call.args for call in adapter._patch_message.await_args_list] == [("late-card", {"text": "·"})]
    assert not adapter._typing_messages


@pytest.mark.asyncio
async def test_native_authority_restore_preserves_private_runner_ownership(adapter, monkeypatch, tmp_path):
    from gateway.config import GatewayConfig
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from gateway.session_results import execution_result
    from gateway.platforms.base import _thread_metadata_for_event
    from persistence_assembly import close_stores_under
    from tests.gateway.test_queued_followup_processing_hooks import _install_fake_agent, _TwoTurnAgent

    _TwoTurnAgent.calls = []
    _install_fake_agent(monkeypatch, tmp_path, _TwoTurnAgent)
    monkeypatch.setenv("GOOGLE_CHAT_ALLOW_ALL_USERS", "true")
    runner = GatewayRunner(GatewayConfig(sessions_dir=tmp_path / "sessions"))
    adapter.gateway_runner, runner.adapters = runner, {adapter.platform: adapter}
    authority = await initialize_session_authority(runner, profile_id="default", instance_id="typing-ownership")
    runner._wire_adapter_handlers(adapter)
    restored = []
    async def turn(event, *_args, **_kwargs):
        restored.append(event)
        result = await runner._run_agent(
            message=event.text, context_prompt="", history=[], source=event.source,
            session_id="native-turn", event_message_id=event.message_id)
        # Exercise the runner's additional start, as a status/refresh would.
        await adapter.send_typing(_SPACE, metadata=runner._event_thread_metadata(event, event.source))
        execution_result.get()['result'] = result
        return result['final_response']
    monkeypatch.setattr(runner, '_handle_message_with_agent_in_turn', turn)
    from gateway.session_ingress import admit_message
    async def admit(event):
        return await admit_message(authority, event)
    adapter.set_message_handler(admit)
    created = []
    async def create(_chat, _body):
        name = f"card-{len(created)}"
        created.append(name)
        return SimpleNamespace(success=True, message_id=name)
    adapter._create_message.side_effect = create
    event = MessageEvent(text="native person", source=_source(), message_id="native-person")
    try:
        await adapter._process_message_in_task(event, runner._session_key_for_source(event.source))
        assert len(restored) == 1
        assert restored[0] is not event
        assert restored[0]._hermes_turn_id == event._hermes_turn_id
        assert len(created) == 1
        assert not adapter._typing_messages
        assert "_hermes_turn_id" not in event.metadata
        assert "_hermes_turn_id" not in restored[0].metadata
    finally:
        close_stores_under(authority.persistence.scope.profile_dir)


@pytest.mark.asyncio
async def test_cancel_during_queued_typing_start_closes_both_turns(adapter, monkeypatch, tmp_path):
    import asyncio
    from tests.gateway.test_queued_followup_processing_hooks import _make_runner, _install_fake_agent, _TwoTurnAgent
    _TwoTurnAgent.calls = []
    _install_fake_agent(monkeypatch, tmp_path, _TwoTurnAgent)
    runner = _make_runner(adapter)
    entered, release = asyncio.Event(), asyncio.Event()
    count = 0
    async def create(_chat, _body):
        nonlocal count
        count += 1
        name = f"card-{count}"
        if count == 2:
            entered.set()
            await release.wait()
        return SimpleNamespace(success=True, message_id=name)
    adapter._create_message.side_effect = create
    first = MessageEvent(text="first", source=_source(), message_id="first")
    key = runner._session_key_for_source(first.source)
    adapter._pending_messages[key] = MessageEvent(text="queued", source=_source(), internal=True)
    async def handler(event):
        result = await runner._run_agent(message=event.text, context_prompt="", history=[],
            source=event.source, session_id="cancel-queue", session_key=key, event_message_id=event.message_id)
        return result["final_response"]
    adapter.set_message_handler(handler)
    task = asyncio.create_task(adapter._process_message_in_task(first, key))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        adapter._expected_cancelled_tasks.add(task)
        task.cancel()
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        for inflight in list(adapter._typing_card_inflight.values()):
            await asyncio.wait_for(inflight.wait(), 5)
        assert not adapter._typing_messages
        assert not adapter._orphan_typing_messages
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
