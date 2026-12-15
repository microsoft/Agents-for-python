# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

from os import environ, path
from dotenv import load_dotenv
from microsoft_agents.activity import load_configuration_from_env
from microsoft_agents.authentication.msal import (
    MsalConnectionManager,
)
from microsoft_agents.hosting.core import (
    AgentApplication,
    TurnState,
    TurnContext,
    MemoryStorage,
    OutboundHostValidator,
)
from microsoft_agents.hosting.core.storage import (
    ConsoleTranscriptLogger,
    TranscriptLoggerMiddleware,
)
from microsoft_agents.hosting.aiohttp import CloudAdapter
from microsoft_agents.hosting.core.app.oauth.authorization import Authorization

from shared import start_server

load_dotenv(path.join(path.dirname(__file__), ".env"))

agents_sdk_config = load_configuration_from_env(environ)

STORAGE = MemoryStorage()
CONNECTION_MANAGER = MsalConnectionManager(config=agents_sdk_config)
HOST_VALIDATOR = OutboundHostValidator.from_config(agents_sdk_config)
ADAPTER = CloudAdapter(
    connection_manager=CONNECTION_MANAGER, host_validator=HOST_VALIDATOR
)
ADAPTER.use(TranscriptLoggerMiddleware(ConsoleTranscriptLogger()))

AUTHORIZATION = Authorization(STORAGE, CONNECTION_MANAGER, config=agents_sdk_config)

AGENT_APP = AgentApplication[TurnState](storage=STORAGE, authorization=AUTHORIZATION)


async def _help(context: TurnContext, _state: TurnState):
    await context.send_activity(
        "Welcome to the Echo Agent sample 🚀. "
        "Type /help for help or send a message to see the echo feature in action."
    )


AGENT_APP.conversation_update("membersAdded")(_help)

AGENT_APP.message("/help")(_help)


@AGENT_APP.activity("message")
async def on_message(context: TurnContext, _):
    await context.send_activity(f"you said: {context.activity.text}")


if __name__ == "__main__":
    try:
        start_server(
            agent_application=AGENT_APP,
            adapter=ADAPTER,
            config=agents_sdk_config,
        )
    except Exception as error:
        raise error
