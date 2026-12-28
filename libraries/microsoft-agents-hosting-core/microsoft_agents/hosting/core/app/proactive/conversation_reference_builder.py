"""
Copyright (c) Microsoft Corporation. All rights reserved.
Licensed under the MIT License.
"""

from __future__ import annotations

import re

from microsoft_agents.activity import (
    ChannelAccount,
    Channels,
    ConversationAccount,
    ConversationReference,
)
from microsoft_agents.activity._model_utils import pick_model, SkipNone


def _service_url_for_channel(channel_id: str) -> str:
    """Return the default service URL for a given channel.

    :param channel_id: The channel identifier (e.g. ``"msteams"``).
    :type channel_id: str
    :return: The service URL for that channel.
    :rtype: str
    """
    if not isinstance(channel_id, str) or not re.fullmatch(
        r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", channel_id
    ):
        raise ValueError(
            "The channel must be a single ASCII DNS label to derive a service URL."
        )

    if channel_id == Channels.ms_teams or channel_id == "msteams":
        return "https://smba.trafficmanager.net/teams/"
    return f"https://{channel_id}.botframework.com/"


class ConversationReferenceBuilder:
    """
    Fluent builder for :class:`~microsoft_agents.activity.ConversationReference`.

    Typical usage::

        reference = (
            ConversationReferenceBuilder
            .create("msteams", "19:conversation-id@thread.v2")
            .with_agent("28:agent-app-id", "My Agent")
            .with_user("user-aad-oid", "User Display Name")
            .with_locale("en-US")
            .build()
        )
    """

    def __init__(self) -> None:
        self._channel_id: str | None = None
        self._conversation_id: str | None = None
        self._service_url: str | None = None
        self._agent_id: str | None = None
        self._agent_name: str | None = None
        self._user_id: str | None = None
        self._user_name: str | None = None
        self._activity_id: str | None = None
        self._locale: str | None = None

    # ------------------------------------------------------------------
    # Entry-point factories
    # ------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        channel_id: str,
        conversation_id: str,
    ) -> ConversationReferenceBuilder:
        """
        Start building a :class:`~microsoft_agents.activity.ConversationReference`
        from a channel ID and an existing conversation ID.

        :param channel_id: The channel identifier (e.g. ``"msteams"``).
        :type channel_id: str
        :param conversation_id: The existing conversation ID.
        :type conversation_id: str
        :return: A builder pre-populated with the channel and conversation.
        :rtype: :class:`microsoft_agents.hosting.core.app.proactive.ConversationReferenceBuilder`
        """
        builder = cls()
        builder._channel_id = channel_id
        builder._conversation_id = conversation_id
        return builder

    @classmethod
    def create_for_agent(
        cls,
        agent_client_id: str,
        channel_id: str,
        service_url: str | None = None,
    ) -> ConversationReferenceBuilder:
        """
        Start building a :class:`~microsoft_agents.activity.ConversationReference`
        from an agent application ID and channel.

        For the ``msteams`` channel the agent ID is automatically prefixed with
        ``28:`` as required by Teams.

        :param agent_client_id: The agent's AAD application ID.
        :type agent_client_id: str
        :param channel_id: The channel identifier.
        :type channel_id: str
        :param service_url: Override the service URL.  When ``None`` the default
            URL for the channel is used.
        :type service_url: str | None
        :return: A builder pre-populated for the agent.
        :rtype: :class:`microsoft_agents.hosting.core.app.proactive.ConversationReferenceBuilder`
        """
        builder = cls()
        builder._channel_id = channel_id
        builder._service_url = service_url or _service_url_for_channel(channel_id)

        # Teams requires the "28:" prefix on agent IDs.
        if channel_id == Channels.ms_teams or channel_id == "msteams":
            builder._agent_id = f"28:{agent_client_id}"
        else:
            builder._agent_id = agent_client_id

        return builder

    # ------------------------------------------------------------------
    # Fluent setters
    # ------------------------------------------------------------------

    def with_agent(
        self,
        agent_id: str,
        agent_name: str | None = None,
    ) -> ConversationReferenceBuilder:
        """
        Set the agent (bot) account on the reference.

        :param agent_id: The agent's channel account ID.
        :type agent_id: str
        :param agent_name: Optional display name.
        :type agent_name: str | None
        :return: ``self`` for chaining.
        :rtype: :class:`microsoft_agents.hosting.core.app.proactive.ConversationReferenceBuilder`
        """
        self._agent_id = agent_id
        self._agent_name = agent_name
        return self

    def with_user(
        self,
        user_id: str,
        user_name: str | None = None,
    ) -> ConversationReferenceBuilder:
        """
        Set the user account on the reference.

        :param user_id: The user's channel account ID.
        :type user_id: str
        :param user_name: Optional display name.
        :type user_name: str | None
        :return: ``self`` for chaining.
        :rtype: :class:`microsoft_agents.hosting.core.app.proactive.ConversationReferenceBuilder`
        """
        self._user_id = user_id
        self._user_name = user_name
        return self

    def with_service_url(self, service_url: str) -> ConversationReferenceBuilder:
        """
        Override the service URL.

        :param service_url: The service URL to use.
        :type service_url: str
        :return: ``self`` for chaining.
        :rtype: :class:`microsoft_agents.hosting.core.app.proactive.ConversationReferenceBuilder`
        """
        self._service_url = service_url
        return self

    def with_activity_id(self, activity_id: str) -> ConversationReferenceBuilder:
        """
        Set the activity ID on the reference.

        :param activity_id: The activity ID.
        :type activity_id: str
        :return: ``self`` for chaining.
        :rtype: :class:`microsoft_agents.hosting.core.app.proactive.ConversationReferenceBuilder`
        """
        self._activity_id = activity_id
        return self

    def with_locale(self, locale: str) -> ConversationReferenceBuilder:
        """
        Set the locale on the reference.

        :param locale: BCP-47 locale string (e.g. ``"en-US"``).
        :type locale: str
        :return: ``self`` for chaining.
        :rtype: :class:`microsoft_agents.hosting.core.app.proactive.ConversationReferenceBuilder`
        """
        self._locale = locale
        return self

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------

    def build(self) -> ConversationReference:
        """
        Construct the :class:`~microsoft_agents.activity.ConversationReference`.

        :raises ValueError: If ``channel_id`` or ``conversation_id`` have not been set.
        :return: The built conversation reference.
        :rtype: :class:`~microsoft_agents.activity.ConversationReference`
        """
        if not self._channel_id:
            raise ValueError("ConversationReferenceBuilder: channel_id is required.")
        if not self._conversation_id:
            raise ValueError(
                "ConversationReferenceBuilder: conversation_id is required."
            )

        service_url = self._service_url or _service_url_for_channel(self._channel_id)

        agent = (
            pick_model(
                ChannelAccount, id=self._agent_id, name=SkipNone(self._agent_name)
            )
            if self._agent_id
            else None
        )
        user = (
            pick_model(ChannelAccount, id=self._user_id, name=SkipNone(self._user_name))
            if self._user_id
            else None
        )

        return pick_model(
            ConversationReference,
            channel_id=self._channel_id,
            conversation=ConversationAccount(id=self._conversation_id),
            service_url=service_url,
            agent=SkipNone(agent),
            user=SkipNone(user),
            activity_id=self._activity_id,
            locale=self._locale,
        )
