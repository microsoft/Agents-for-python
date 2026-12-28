from unittest.mock import Mock

import pytest

from microsoft_agents.activity import (
    Activity,
    ActivityTypes,
    ChannelAccount,
    ConversationAccount,
)
from microsoft_agents.hosting.core.app.state import (
    ConversationState,
    TempState,
    TurnState,
)
from microsoft_agents.hosting.core.state.agent_state import CachedAgentState
from microsoft_agents.hosting.core.state import UserState
from microsoft_agents.hosting.core.storage import MemoryStorage
from microsoft_agents.hosting.core.turn_context import TurnContext
from microsoft_agents.testing import TestAdapter


class _DerivedTempState(TempState):
    pass


class _NamedTempState(TempState):
    SCOPE_NAME = "custom"


class _NamedConversationState(ConversationState):
    @property
    def name(self):
        return "custom"


@pytest.fixture(params=["constructor", "add", "with_storage"])
def register_state(request):
    if request.param == "constructor":
        return TurnState
    if request.param == "add":
        return lambda state: TurnState().add(state)
    return lambda state: TurnState.with_storage(MemoryStorage(), state)


def _create_context():
    activity = Activity(
        type=ActivityTypes.message,
        channel_id="test-channel",
        conversation=ConversationAccount(id="conversation-123"),
        from_property=ChannelAccount(id="user-123"),
    )
    return TurnContext(TestAdapter(), activity)


def test_turn_state_always_has_temp_scope():
    turn_state = TurnState()

    assert isinstance(turn_state.temp, TempState)
    assert turn_state.get_scope_by_name("temp") is turn_state.temp


@pytest.mark.parametrize("temp_type", [TempState, _DerivedTempState])
def test_turn_state_uses_supplied_temp_scope(register_state, temp_type):
    temp = temp_type()
    temp.set_value("topic", "AI Engineering")

    turn_state = register_state(temp)

    assert turn_state.get_value("topic") == "AI Engineering"
    assert turn_state.get_value("temp.topic") == "AI Engineering"
    assert turn_state.get_value("TempState.topic") == "AI Engineering"
    assert turn_state.temp is temp
    assert turn_state.get_scope_by_name("temp") is temp
    assert turn_state.get_scope_by_name("TempState") is temp
    assert turn_state.get_scope(temp_type) is temp


@pytest.mark.parametrize("path", ["items", "temp.items", "TempState.items"])
def test_turn_state_temp_aliases_share_mutations_and_defaults(register_state, path):
    temp = TempState()
    turn_state = register_state(temp)
    factory = Mock(return_value=[])

    items = turn_state.get_value(path, factory)
    items.append("item")

    for alias in ("items", "temp.items", "TempState.items"):
        assert turn_state.has_value(alias)
        assert turn_state.get_value(alias, factory) is items
    factory.assert_called_once_with()
    assert temp.get_value("items") == ["item"]

    turn_state.set_value(path, ["replacement"])
    assert temp.get_value("items") == ["replacement"]

    turn_state.delete_value(path)
    for alias in ("items", "temp.items", "TempState.items"):
        assert not turn_state.has_value(alias)


def test_turn_state_temp_alias_follows_replacement(register_state):
    original = TempState()
    original.set_value("topic", "original")
    turn_state = register_state(original)
    replacement = TempState()
    replacement.set_value("topic", "replacement")

    turn_state.add(replacement)

    assert turn_state.temp is replacement
    assert turn_state.get_scope_by_name("temp") is replacement
    assert turn_state.get_scope_by_name("TempState") is replacement
    assert turn_state.get_value("topic") == "replacement"
    assert original.get_value("topic") == "original"


def test_turn_state_custom_temp_constructor_uses_only_custom_scope():
    temp = _NamedTempState()
    temp.set_value("topic", "custom topic")

    turn_state = TurnState(temp)

    assert turn_state.temp is temp
    assert turn_state.get_scope_by_name("custom") is temp
    assert turn_state.get_scope_by_name("TempState") is temp
    assert turn_state.get_value("custom.topic") == "custom topic"
    for path in ("topic", "temp.topic"):
        with pytest.raises(ValueError, match="Scope 'temp' not found"):
            turn_state.get_value(path)


@pytest.mark.parametrize("with_storage", [False, True])
def test_turn_state_adding_custom_temp_preserves_default_scope(with_storage):
    temp = _NamedTempState()
    temp.set_value("topic", "custom topic")
    if with_storage:
        turn_state = TurnState.with_storage(MemoryStorage(), temp)
    else:
        turn_state = TurnState()
        default_temp = turn_state.temp
        turn_state.add(temp)
        assert turn_state.temp is default_temp

    assert turn_state.temp is not temp
    assert turn_state.get_scope(_NamedTempState) is temp
    assert turn_state.get_scope_by_name("custom") is temp
    assert turn_state.get_scope_by_name("TempState") is turn_state.temp
    assert turn_state.get_value("custom.topic") == "custom topic"
    assert turn_state.get_value("topic") is None

    turn_state.set_value("topic", "default topic")
    assert turn_state.get_value("temp.topic") == "default topic"
    assert temp.get_value("topic") == "custom topic"


def test_turn_state_with_storage_adds_default_persistent_scopes():
    storage = MemoryStorage()

    turn_state = TurnState.with_storage(storage)

    assert isinstance(turn_state.conversation, ConversationState)
    assert isinstance(turn_state.user, UserState)
    assert isinstance(turn_state.temp, TempState)


def test_turn_state_add_returns_self_and_registers_scope():
    storage = MemoryStorage()
    conversation_state = ConversationState(storage)
    turn_state = TurnState()

    result = turn_state.add(conversation_state)

    assert result is turn_state
    assert turn_state.get_scope(ConversationState) is conversation_state


def test_turn_state_add_rejects_none():
    turn_state = TurnState()

    with pytest.raises(ValueError, match="agent_state cannot be None"):
        turn_state.add(None)


def test_turn_state_get_scope_errors_for_missing_scope():
    turn_state = TurnState()

    with pytest.raises(ValueError, match="ConversationState"):
        turn_state.get_scope(ConversationState)

    with pytest.raises(ValueError, match="missing"):
        turn_state.get_scope_by_name("missing")


def test_turn_state_path_operations_default_to_temp_scope():
    turn_state = TurnState()

    assert not turn_state.has_value("name")

    turn_state.set_value("name", "value")

    assert turn_state.has_value("name")
    assert turn_state.get_value("name") == "value"

    turn_state.delete_value("name")

    assert not turn_state.has_value("name")


def test_turn_state_path_operations_use_named_scope():
    turn_state = TurnState()

    turn_state.set_value("temp.name", "value")

    assert turn_state.has_value("temp.name")
    assert turn_state.get_value("temp.name") == "value"


def test_turn_state_get_value_uses_default_factory_for_temp_scope():
    turn_state = TurnState()

    value = turn_state.get_value("items", lambda: [])
    value.append("item")

    assert turn_state.get_value("items") == ["item"]


def test_turn_state_clear_specific_scope_or_all_scopes():
    turn_state = TurnState()
    turn_state.set_value("temp.name", "value")

    turn_state.clear(None, scope="temp")

    assert not turn_state.has_value("temp.name")

    turn_state.set_value("temp.name", "value")
    turn_state.clear(None)

    assert not turn_state.has_value("temp.name")


@pytest.mark.parametrize("scope", [None, "temp", "TempState"])
def test_turn_state_clear_resolves_alias_without_duplicate_calls(
    register_state, mocker, scope
):
    temp = TempState()
    temp.set_value("topic", "value")
    turn_state = register_state(temp)
    clear = mocker.spy(temp, "clear")

    turn_state.clear(None, scope=scope)

    clear.assert_called_once_with(None)
    assert not temp.has_value("topic")


@pytest.mark.asyncio
@pytest.mark.parametrize("temp_type", [TempState, _NamedTempState])
async def test_turn_state_lifecycle_visits_each_temp_state_once(
    register_state, mocker, temp_type
):
    temp = temp_type()
    temp.set_value("topic", "value")
    turn_state = register_state(temp)
    context = _create_context()
    clear = mocker.spy(temp, "clear")
    save = mocker.spy(temp, "save")

    await turn_state.save(context)
    turn_state.clear(context)

    save.assert_awaited_once_with(context, False)
    clear.assert_called_once_with(context)
    assert not temp.has_value("topic")


@pytest.mark.asyncio
async def test_turn_state_load_initializes_default_scopes_with_storage():
    storage = MemoryStorage()
    context = _create_context()
    turn_state = TurnState()

    await turn_state.load(context, storage)

    assert isinstance(turn_state.conversation, ConversationState)
    assert isinstance(turn_state.user, UserState)
    assert isinstance(turn_state.temp, TempState)
    assert turn_state.conversation.get_cached_state(context) is not None
    assert turn_state.user.get_cached_state(context) is not None


@pytest.mark.asyncio
async def test_turn_state_load_retargets_temp_alias(register_state):
    original = TempState()
    original.set_value("topic", "previous turn")
    turn_state = register_state(original)

    result = await turn_state.load(_create_context(), MemoryStorage())

    assert result is turn_state
    assert turn_state.temp is not original
    assert turn_state.get_scope_by_name("temp") is turn_state.temp
    assert turn_state.get_scope_by_name("TempState") is turn_state.temp
    assert turn_state.get_value("topic") is None
    turn_state.set_value("TempState.topic", "current turn")
    assert turn_state.get_value("topic") == "current turn"
    assert original.get_value("topic") == "previous turn"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state_type, scope_name",
    [
        (ConversationState, "ConversationState"),
        (UserState, "UserState"),
        (_NamedConversationState, "custom"),
    ],
)
async def test_turn_state_registered_persistent_scope_round_trip(
    register_state, state_type, scope_name
):
    storage = MemoryStorage()
    context = _create_context()
    scope = state_type(storage)
    turn_state = register_state(scope)
    await scope.load(context)

    assert turn_state.get_scope(state_type) is scope
    assert turn_state.get_scope_by_name(scope_name) is scope
    turn_state.set_value(f"{scope_name}.topic", "persisted")
    turn_state.set_value("topic", "temporary")
    await turn_state.save(context)

    reloaded = state_type(storage)
    await reloaded.load(_create_context())
    assert reloaded.get_value("topic") == "persisted"
    assert turn_state.get_value("topic") == "temporary"


@pytest.mark.asyncio
async def test_turn_state_save_persists_loaded_default_scopes():
    storage = MemoryStorage()
    context = _create_context()
    turn_state = TurnState()

    await turn_state.load(context, storage)
    turn_state.conversation.set_value("topic", {"value": "state"})
    await turn_state.save(context, force=True)

    storage_key = turn_state.conversation.get_storage_key(context)
    stored_items = await storage.read(
        [storage_key],
        target_cls=CachedAgentState,
    )
    conversation_cache = stored_items[storage_key]
    assert conversation_cache.state["topic"] == {"value": "state"}


def test_turn_state_scope_path_parser():
    assert TurnState._get_scope_and_path("name") == ("temp", "name")
    assert TurnState._get_scope_and_path("scope.name") == ("scope", "name")
    assert TurnState._get_scope_and_path("scope.nested.name") == (
        "scope",
        "nested.name",
    )
