"""
Copyright (c) Microsoft Corporation. All rights reserved.
Licensed under the MIT License.
"""

from __future__ import annotations

from .agent_application import AgentApplication
from .app_error import ApplicationError
from .app_options import ApplicationOptions
from ._input import (
    InputFile,
    InputFileDownloader,
    AttachmentDownloader,
    M365AttachmentDownloader,
)
from .query import Query
from ._routes import _RouteList, _Route, RouteRank
from .typing_indicator import TypingChannelStrategy, TypingIndicator, TypingOptions
from ._type_defs import RouteHandler, RouteSelector, StateT

# Auth
from .oauth import (
    Authorization,
    AuthHandler,
    AuthHandlerConfig,
    AuthorizationConfig,
    AgenticUserAuthorization,
)

# Proactive
from .proactive import (
    Conversation,
    ConversationBuilder,
    ConversationReferenceBuilder,
    CreateConversationOptions,
    Proactive,
    ProactiveOptions,
)

# App State
from .state.conversation_state import ConversationState
from .state.state import State, StatePropertyAccessor, state
from .state.temp_state import TempState
from .state.turn_state import TurnState

__all__ = [
    "AgentApplication",
    "ApplicationError",
    "ApplicationOptions",
    "InputFile",
    "InputFileDownloader",
    "Query",
    "RouteRank",
    "RouteHandler",
    "TypingChannelStrategy",
    "TypingIndicator",
    "TypingOptions",
    "StatePropertyAccessor",
    "ConversationState",
    "state",
    "State",
    "StatePropertyAccessor",
    "TurnState",
    "TempState",
    "Authorization",
    "AuthHandlerConfig",
    "AuthorizationConfig",
    "AgenticUserAuthorization",
    "AttachmentDownloader",
    "M365AttachmentDownloader",
    # Proactive
    "AuthHandler",
    "Conversation",
    "ConversationBuilder",
    "ConversationReferenceBuilder",
    "CreateConversationOptions",
    "Proactive",
    "ProactiveOptions",
]
