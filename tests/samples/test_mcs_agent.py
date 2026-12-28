# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from microsoft_agents.activity import (
    Activity,
    ConversationAccount,
    load_configuration_from_env,
)


@pytest.fixture
def sample(monkeypatch):
    config = load_configuration_from_env(
        {
            "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID": "test-client",
            "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTSECRET": "test-secret",
            "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__TENANTID": "test-tenant",
        }
    )
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args: False)
    monkeypatch.setattr(
        "microsoft_agents.activity.load_configuration_from_env", lambda _: config
    )
    shared = ModuleType("shared")
    monkeypatch.setattr(shared, "start_server", MagicMock(), raising=False)
    monkeypatch.setitem(sys.modules, "shared", shared)
    path = (
        Path(__file__).resolve().parents[2]
        / "test_samples"
        / "app_style"
        / "mcs_agent.py"
    )
    spec = importlib.util.spec_from_file_location("mcs_agent_sample", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_client_loads_custom_environment_section(sample, monkeypatch):
    monkeypatch.setattr(
        sample,
        "environ",
        {
            "COPILOTSTUDIOAGENT__ENVIRONMENTID": "test-environment",
            "COPILOTSTUDIOAGENT__SCHEMANAME": "test-agent",
            "COPILOTSTUDIOAGENT__TENANTID": "test-tenant",
            "COPILOTSTUDIOAGENT__AGENTAPPID": "test-app",
            "COPILOTSTUDIOAGENT__CLOUD": "GOV",
            "OTHER__ENVIRONMENTID": "unrelated",
        },
    )
    factory = MagicMock()
    monkeypatch.setattr(sample, "CopilotClient", factory)

    client = sample._create_client("test-token")

    factory.assert_called_once()
    settings, token = factory.call_args.args
    assert client is factory.return_value
    assert token == "test-token"
    assert settings.environment_id == "test-environment"
    assert settings.agent_identifier == "test-agent"
    assert settings.tenant_id == "test-tenant"
    assert settings.app_client_id == "test-app"
    assert settings.cloud == sample.PowerPlatformCloud.GOV


@pytest.mark.asyncio
async def test_logout_uses_mcs_handler(sample, monkeypatch):
    auth = SimpleNamespace(sign_out=AsyncMock())
    monkeypatch.setattr(sample, "AGENT_APP", SimpleNamespace(auth=auth))
    context = MagicMock(send_activity=AsyncMock())

    await sample.sign_out(context, MagicMock())

    auth.sign_out.assert_awaited_once_with(context, "MCS")
    assert context.send_activity.await_args.args[0].text == "User signed out"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [None, ""])
async def test_missing_text_prompts_without_token_exchange(sample, monkeypatch, text):
    auth = SimpleNamespace(exchange_token=AsyncMock())
    monkeypatch.setattr(sample, "AGENT_APP", SimpleNamespace(auth=auth))
    context = MagicMock(
        activity=Activity(type="message", text=text), send_activity=AsyncMock()
    )

    await sample._handle_message(context, MagicMock())

    auth.exchange_token.assert_not_awaited()
    context.send_activity.assert_awaited_once()
    assert (
        context.send_activity.await_args.args[0].text == "Please send a text message."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [None, "Welcome"])
async def test_start_preserves_conversation_with_or_without_text(sample, text):
    async def responses():
        yield Activity(
            type="message",
            text=text,
            conversation=ConversationAccount(id="copilot-conversation"),
        )

    client = MagicMock()
    client.start_conversation.return_value = responses()
    context = MagicMock(send_activity=AsyncMock())
    state = MagicMock(save=AsyncMock())

    await sample._start_conversation(context, state, client)

    state.set_value.assert_called_once_with(
        sample.ConversationState.CONTEXT_SERVICE_KEY + ".conversation_id",
        "copilot-conversation",
    )
    state.save.assert_awaited_once_with(context)
    if text is None:
        context.send_activity.assert_not_awaited()
    else:
        assert context.send_activity.await_args.args[0].text == text
