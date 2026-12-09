# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

from __future__ import annotations

from abc import ABC
from contextlib import AsyncExitStack
from http import HTTPStatus
from typing import Awaitable, Callable, Optional, cast, TYPE_CHECKING
from uuid import uuid4

from microsoft_agents.activity import (
    Activity,
    ActivityEventNames,
    ActivityTypes,
    CallerIdConstants,
    Channels,
    ChannelId,
    ChannelAccount,
    ConversationAccount,
    ConversationReference,
    ConversationResourceResponse,
    ConversationParameters,
    DeliveryModes,
    ExpectedReplies,
    InvokeResponse,
    ResourceResponse,
)
from microsoft_agents.hosting.core.connector import (
    ConnectorClientBase,
    UserTokenClientBase,
)
from microsoft_agents.hosting.core.authorization import (
    AuthenticationConstants,
    ClaimsIdentity,
)
from microsoft_agents.hosting.core.telemetry.adapter import spans
from .channel_service_client_factory_base import ChannelServiceClientFactoryBase
from .channel_adapter import ChannelAdapter
from .turn_context import TurnContext
from .security import OutboundHostValidator

if TYPE_CHECKING:
    from microsoft_agents.hosting.core.app.proactive import CreateConversationOptions


class ChannelServiceAdapter(ChannelAdapter, ABC):
    """An adapter that implements the Activity Protocol and can be hosted in different cloud
    environments, both public and private.

    This is class is most similar to .NET's ChannelServiceAdapterBase. This class is designed
    for interacting with a "channel service" that uses a ConnectorClient by way of
    ChannelServiceClientFactoryBase to send and receive activities. This is the case for
    Azure Bot Service and other SDK Agents.
    """

    _AGENT_CONNECTOR_CLIENT_KEY = "ConnectorClient"

    def __init__(
        self,
        channel_service_client_factory: ChannelServiceClientFactoryBase,
        host_validator: OutboundHostValidator | None = None,
    ):
        """
        Initialize the ChannelServiceAdapter.

        :param channel_service_client_factory: The factory for creating channel service clients.
        :type channel_service_client_factory: :class:`microsoft_agents.hosting.core.channel_service_client_factory_base.ChannelServiceClientFactoryBase`
        """
        super().__init__()
        self._channel_service_client_factory = channel_service_client_factory
        self._host_validator = host_validator or OutboundHostValidator(enabled=False)

    async def send_activities(
        self, context: TurnContext, activities: list[Activity]
    ) -> list[ResourceResponse]:
        """
        Send a list of activities to the conversation.

        :param context: The turn context for this conversation turn.
        :type context: :class:`microsoft_agents.hosting.core.turn_context.TurnContext`
        :param activities: The list of activities to send.
        :type activities: list[:class:`microsoft_agents.activity.Activity`]
        :return: List of resource responses for the sent activities.
        :rtype: list[:class:`microsoft_agents.activity.ResourceResponse`]
        :raises ValueError: If the activities list is empty.
        """
        if len(activities) == 0:
            raise ValueError("send_activities: activities list cannot be empty")

        responses = []
        buffered_reply_activities = []

        for activity in activities:
            activity.id = None

            response = ResourceResponse()

            buffer_replies = (
                context.activity.delivery_mode == DeliveryModes.expect_replies
            )
            if buffer_replies:
                buffered_reply_activities.append(activity)

            if activity.type == ActivityTypes.invoke_response:
                context.turn_state[self.INVOKE_RESPONSE_KEY] = activity
            elif (
                activity.type == ActivityTypes.trace
                and activity.channel_id != Channels.emulator
            ):
                # no-op
                pass
            elif not buffer_replies:
                connector_client = context.services.get(ConnectorClientBase)
                if not connector_client:
                    raise RuntimeError(
                        "Unable to extract ConnectorClient from turn context."
                    )

                with spans.AdapterSendActivities([activity]):
                    if activity.reply_to_id:
                        response = (
                            await connector_client.conversations.reply_to_activity(
                                activity.conversation.id,
                                activity.reply_to_id,
                                activity,
                            )
                        )
                    else:
                        response = (
                            await connector_client.conversations.send_to_conversation(
                                activity.conversation.id,
                                activity,
                            )
                        )
            response = response or ResourceResponse(id=activity.id or "")

            responses.append(response)

        if buffered_reply_activities:
            context.buffered_reply_activities.extend(buffered_reply_activities)
        return responses

    async def update_activity(self, context: TurnContext, activity: Activity):
        """
        Update an existing activity in the conversation.

        :param context: The turn context for this conversation turn.
        :type context: :class:`microsoft_agents.hosting.core.turn_context.TurnContext`
        :param activity: The activity to update.
        :type activity: :class:`microsoft_agents.activity.Activity`
        :return: Resource response for the updated activity.
        :rtype: :class:`microsoft_agents.activity.ResourceResponse`
        :raises TypeError: activity.id is None
        """

        if activity.id is None:
            raise TypeError("Expected Activity with an id but got None instead")

        with spans.AdapterUpdateActivity(activity):

            connector_client = context.services.get(ConnectorClientBase)
            if not connector_client:
                raise RuntimeError(
                    "Unable to extract ConnectorClient from turn context."
                )

            return await connector_client.conversations.update_activity(
                activity.conversation.id, activity.id, activity
            )

    async def delete_activity(
        self, context: TurnContext, reference: ConversationReference
    ):
        """
        Delete an activity from the conversation.

        :param context: The turn context for this conversation turn.
        :type context: :class:`microsoft_agents.hosting.core.turn_context.TurnContext`
        :param reference: Reference to the conversation and activity to delete.
        :type reference: :class:`microsoft_agents.activity.ConversationReference`
        :raises TypeError: reference.conversation or reference.activity_id is None
        """
        if not reference.conversation or not reference.activity_id:
            raise TypeError(
                "Expected ConversationReference with conversation and activity_id but got None instead"
            )

        with spans.AdapterDeleteActivity(context.activity):

            connector_client = context.services.get(ConnectorClientBase)
            if not connector_client:
                raise RuntimeError(
                    "Unable to extract ConnectorClient from turn context."
                )

            await connector_client.conversations.delete_activity(
                reference.conversation.id, reference.activity_id
            )

    async def continue_conversation(  # pylint: disable=arguments-differ
        self,
        agent_app_id: str,
        continuation_activity: Activity,
        callback: Callable[[TurnContext], Awaitable],
    ):
        """
        Sends a proactive message to a conversation.
        Call this method to proactively send a message to a conversation.
        Most channels require a user to initiate a conversation with an agent before the agent can send activities
        to the user.

        :param agent_app_id: The application Id of the agent. This is the appId returned by the Azure portal registration,
            and is generally found in the `MicrosoftAppId` parameter in `config.py`.
        :type agent_app_id: str
        :param continuation_activity: The activity to continue the conversation with.
        :type continuation_activity: :class:`microsoft_agents.activity.Activity`
        :param callback: The method to call for the resulting agent turn.
        :type callback: Callable[[:class:`microsoft_agents.hosting.core.turn_context.TurnContext`], Awaitable]
        """
        if not callable(callback):
            raise TypeError(
                "Expected Callback (Callable[[TurnContext], Awaitable]) but got None instead"
            )

        with spans.AdapterContinueConversation(continuation_activity):

            self._validate_continuation_activity(continuation_activity)

            claims_identity = self.create_claims_identity(agent_app_id)

            return await self.process_proactive(
                claims_identity,
                continuation_activity,
                claims_identity.get_token_audience(),
                callback,
            )

    async def continue_conversation_with_claims(
        self,
        claims_identity: ClaimsIdentity,
        continuation_activity: Activity,
        callback: Callable[[TurnContext], Awaitable],
        audience: str | None = None,
    ):
        """
        Continue a conversation with the provided claims identity.

        :param claims_identity: The claims identity for the conversation.
        :type claims_identity: :class:`microsoft_agents.hosting.core.authorization.ClaimsIdentity`
        :param continuation_activity: The activity to continue the conversation with.
        :type continuation_activity: :class:`microsoft_agents.activity.Activity`
        :param callback: The method to call for the resulting agent turn.
        :type callback: Callable[[:class:`microsoft_agents.hosting.core.turn_context.TurnContext`], Awaitable]
        :param audience: The audience for the conversation.
        :type audience: str | None
        """
        with spans.AdapterContinueConversation(continuation_activity):
            return await self.process_proactive(
                claims_identity,
                continuation_activity,
                audience or claims_identity.get_token_audience(),
                callback,
            )

    async def create_conversation(  # pylint: disable=arguments-differ
        self,
        agent_app_id: str,
        channel_id: str,
        service_url: str,
        audience: str,
        conversation_parameters: ConversationParameters,
        callback: Callable[[TurnContext], Awaitable],
    ):
        if not service_url:
            raise TypeError(
                "CloudAdapter.create_conversation(): service_url is required."
            )

        # Create a ClaimsIdentity, to create the connector and for adding to the turn context.
        claims_identity = self.create_claims_identity(agent_app_id)
        claims_identity.claims[AuthenticationConstants.SERVICE_URL_CLAIM] = service_url

        use_anonymous_auth_callback = claims_identity.allow_anonymous

        params = conversation_parameters
        agent_id: str | None = None
        if use_anonymous_auth_callback and params.agent:
            agent_id = params.agent.id
        else:
            agent_id = claims_identity.get_incoming_audience()
        if not agent_id:
            raise TypeError("CloudAdapter.create_conversation(): agent_id is required.")

        from microsoft_agents.hosting.core.app.proactive import (
            CreateConversationOptions,
        )

        self._validate_create_conversation(
            CreateConversationOptions(
                identity=claims_identity,
                channel_id=channel_id,
                service_url=service_url,
                audience=audience,
                parameters=conversation_parameters,
            )
        )

        async with AsyncExitStack() as cleanup:

            # Create the connector client to use for outbound requests.
            connector_client = (
                await self._channel_service_client_factory.create_connector_client(
                    None,
                    claims_identity,
                    service_url,
                    audience,
                    use_anonymous=use_anonymous_auth_callback,
                )
            )

            # Make the actual create conversation call using the connector.
            try:
                create_conversation_result = (
                    await connector_client.conversations.create_conversation(
                        conversation_parameters
                    )
                )
            except BaseException:
                await connector_client.close()
                raise

            # Create the create activity to communicate the results to the application.
            create_activity = self._create_create_activity(
                create_conversation_result,
                channel_id,
                service_url,
                conversation_parameters,
            )

            # Create a turn context and run the pipeline.
            context = self._create_turn_context(
                claims_identity,
                None,
                create_activity,
            )
            cleanup.push_async_callback(context._aclose)
            cleanup.push_async_callback(connector_client.close)

            context.services.set(ConnectorClientBase, connector_client)
            context.turn_state[self._AGENT_CONNECTOR_CLIENT_KEY] = (
                connector_client  # for back-compat
            )

            # Create a UserTokenClient instance for the application to use. (For example, in the OAuthPrompt.)
            user_token_client = (
                await self._channel_service_client_factory.create_user_token_client(
                    context, claims_identity, use_anonymous_auth_callback
                )
            )
            cleanup.push_async_callback(user_token_client.close)

            context.services.set(UserTokenClientBase, user_token_client)
            context.turn_state[self.USER_TOKEN_CLIENT_KEY] = (
                user_token_client  # for back-compat
            )
            await self.run_pipeline(context, callback)

    async def process_proactive(
        self,
        claims_identity: ClaimsIdentity,
        continuation_activity: Activity,
        audience: str,
        callback: Callable[[TurnContext], Awaitable],
    ):

        use_anonymous_auth_callback = claims_identity.allow_anonymous

        self._validate_continuation_activity(continuation_activity)
        self._validate_conversation(
            claims_identity, continuation_activity.get_conversation_reference()
        )

        async with AsyncExitStack() as cleanup:

            # Create a turn context and run the pipeline.
            context = self._create_turn_context(
                claims_identity,
                audience,
                activity=continuation_activity,
            )
            cleanup.push_async_callback(context._aclose)

            user_token_client = (
                await self._channel_service_client_factory.create_user_token_client(
                    context, claims_identity, use_anonymous_auth_callback
                )
            )
            cleanup.push_async_callback(user_token_client.close)

            context.services.set(UserTokenClientBase, user_token_client)
            context.turn_state[self.USER_TOKEN_CLIENT_KEY] = (
                user_token_client  # for back-compat
            )

            # Create the connector client to use for outbound requests.
            connector_client = (
                await self._channel_service_client_factory.create_connector_client(
                    context,
                    claims_identity,
                    continuation_activity.service_url,
                    audience,
                    use_anonymous=use_anonymous_auth_callback,
                )
            )
            cleanup.push_async_callback(connector_client.close)

            context.services.set(ConnectorClientBase, connector_client)
            context.turn_state[self._AGENT_CONNECTOR_CLIENT_KEY] = (
                connector_client  # for back-compat
            )

            await self.run_pipeline(context, callback)

    def _resolve_if_connector_client_is_needed(self, activity: Activity) -> bool:
        """Determine if a connector client is needed based on the activity's delivery mode and service URL.

        :param activity: The activity to evaluate.
        :type activity: :class:`microsoft_agents.activity.Activity`
        """
        if activity.delivery_mode in [
            DeliveryModes.expect_replies,
            DeliveryModes.stream,
        ]:
            return False
        return True

    async def process_activity(
        self,
        claims_identity: ClaimsIdentity,
        activity: Activity,
        callback: Callable[[TurnContext], Awaitable],
    ) -> InvokeResponse | None:
        """
        Creates a turn context and runs the middleware pipeline for an incoming activity.

        :param claims_identity: The claims identity of the agent.
        :type claims_identity: :class:`microsoft_agents.hosting.core.authorization.ClaimsIdentity`
        :param activity: The incoming activity
        :type activity: :class:`microsoft_agents.activity.Activity`
        :param callback: The callback to execute at the end of the adapter's middleware pipeline.
        :type callback: Callable[[:class:`microsoft_agents.hosting.core.turn_context.TurnContext`], Awaitable]

        :return: A task that represents the work queued to execute.
        :rtype: :class:`microsoft_agents.activity.InvokeResponse` | None

        .. note::
            This class processes an activity received by the agents web server. This includes any messages
            sent from a user and is the method that drives what's often referred to as the
            agent *reactive messaging* flow.
            Call this method to reactively send a message to a conversation.
            If the task completes successfully, then an :class:`microsoft_agents.activity.InvokeResponse` is returned;
            otherwise, `None` is returned.
        """
        scopes: list[str] = claims_identity.get_token_scope()
        outgoing_audience: str | None = None

        if claims_identity.is_agent_claim():
            outgoing_audience = claims_identity.get_token_audience()
            activity.caller_id = f"{CallerIdConstants.agent_to_agent_prefix}{claims_identity.get_outgoing_app_id()}"
        else:
            outgoing_audience = AuthenticationConstants.AGENTS_SDK_SCOPE

        use_anonymous_auth_callback = claims_identity.allow_anonymous

        async with AsyncExitStack() as cleanup:

            # Create a turn context and run the pipeline.
            context = self._create_turn_context(
                claims_identity,
                outgoing_audience,
                activity=activity,
            )
            cleanup.push_async_callback(context._aclose)

            # Create a UserTokenClient instance for the OAuth flow.
            user_token_client = (
                await self._channel_service_client_factory.create_user_token_client(
                    context, claims_identity, use_anonymous_auth_callback
                )
            )
            cleanup.push_async_callback(user_token_client.close)

            context.services.set(UserTokenClientBase, user_token_client)
            context.turn_state[self.USER_TOKEN_CLIENT_KEY] = (
                user_token_client  # for back-compat
            )

            # Create the connector client to use for outbound requests.
            connector_client: ConnectorClientBase | None = None
            if self._resolve_if_connector_client_is_needed(activity):
                connector_client = (
                    await self._channel_service_client_factory.create_connector_client(
                        context,
                        claims_identity,
                        activity.service_url,
                        outgoing_audience,
                        scopes,
                        use_anonymous_auth_callback,
                    )
                )
                cleanup.push_async_callback(connector_client.close)

                context.services.set(ConnectorClientBase, connector_client)
                context.turn_state[self._AGENT_CONNECTOR_CLIENT_KEY] = (
                    connector_client  # for back-compat
                )
            await self.run_pipeline(context, callback)

            # If there are any results they will have been left on the TurnContext.
            return self._process_turn_results(context)

    def create_claims_identity(self, agent_app_id: str = "") -> ClaimsIdentity:
        """
        Create a claims identity for the given agent app ID.

        :param agent_app_id: The agent application ID.
        :type agent_app_id: str
        :return: A claims identity for the agent.
        :rtype: :class:`microsoft_agents.hosting.core.authorization.ClaimsIdentity`
        """
        return ClaimsIdentity(
            {
                AuthenticationConstants.AUDIENCE_CLAIM: agent_app_id,
                AuthenticationConstants.APP_ID_CLAIM: agent_app_id,
            },
        )

    @staticmethod
    def _validate_continuation_activity(continuation_activity: Activity):

        if not continuation_activity.conversation:
            raise TypeError(
                "CloudAdapter: continuation_activity.conversation is required."
            )

        if not continuation_activity.service_url:
            raise TypeError(
                "CloudAdapter: continuation_activity.service_url is required."
            )

    @staticmethod
    def _validate_conversation_reference(
        reference: ConversationReference, validate_conversation: bool = True
    ):
        if not reference.channel_id:
            raise ValueError("Channel ID is required in the conversation reference.")
        if not reference.agent or not reference.agent.id:
            raise ValueError("Agent ID is required in the conversation reference.")
        if not reference.user or not reference.user.id:
            raise ValueError("User ID is required in the conversation reference.")
        if not reference.service_url:
            raise ValueError("Service URL is required in the conversation reference.")
        if validate_conversation and (
            not reference.conversation or not reference.conversation.id
        ):
            raise ValueError(
                "Conversation ID is required in the conversation reference."
            )

    def _validate_conversation(
        self, claims_identity: ClaimsIdentity, reference: ConversationReference
    ):
        self._validate_conversation_reference(reference)
        self._validate_outbound_service_url(reference.service_url)
        self._validate_proactive_identity(claims_identity)

    def _validate_create_conversation(self, options: CreateConversationOptions):
        options.validate()
        assert options.service_url  # guaranteed to be truthy by the above step
        self._validate_outbound_service_url(options.service_url)
        self._validate_proactive_identity(options.identity)

    def _validate_outbound_service_url(self, service_url: str):
        if (
            self._host_validator.enabled
            and service_url
            and not self._host_validator.is_allowed(service_url)
        ):
            raise RuntimeError("The service URL host is not allowed.")

    def _validate_proactive_identity(self, identity: ClaimsIdentity):
        if identity.allow_anonymous:
            raise ValueError(
                "Anonymous proactive delivery is not yet implemented in this SDK"
            )
        elif not identity.get_incoming_audience():
            raise ValueError("aud claim is required in Claims")

    def _create_create_activity(
        self,
        create_conversation_result: ConversationResourceResponse,
        channel_id: str,
        service_url: str,
        conversation_parameters: ConversationParameters,
    ) -> Activity:
        # Create a conversation update activity to represent the result.
        activity = Activity.create_event_activity()
        activity.name = ActivityEventNames.create_conversation
        activity.channel_id = ChannelId(channel_id)
        activity.service_url = service_url
        activity.id = create_conversation_result.activity_id or str(uuid4())
        activity.conversation = ConversationAccount(
            id=create_conversation_result.id,
            tenant_id=conversation_parameters.tenant_id,
        )
        activity.channel_data = conversation_parameters.channel_data
        activity.recipient = conversation_parameters.agent

        return activity

    def _create_turn_context(
        self,
        claims_identity: ClaimsIdentity,
        oauth_scope: str | None = None,
        activity: Optional[Activity] = None,
    ) -> TurnContext:
        context = TurnContext(self, activity, claims_identity)
        context.turn_state[self.OAUTH_SCOPE_KEY] = oauth_scope
        context.turn_state[self.AGENT_IDENTITY_KEY] = claims_identity  # for back-compat
        return context

    def _process_turn_results(self, context: TurnContext) -> InvokeResponse | None:
        """Process the results of a turn and return the appropriate response.

        :param context: The turn context
        :type context: :class:`microsoft_agents.hosting.core.turn_context.TurnContext`
        :return: The invoke response, if applicable
        :rtype: :class:`microsoft_agents.activity.InvokeResponse` | None
        """
        # Handle ExpectedReplies scenarios where all activities have been
        # buffered and sent back at once in an invoke response.
        if context.activity.delivery_mode == DeliveryModes.expect_replies:
            with spans.AdapterSendActivities([context.activity]):
                return InvokeResponse(
                    status=HTTPStatus.OK,
                    body=ExpectedReplies(
                        activities=context.buffered_reply_activities
                    ).model_dump(mode="json", by_alias=True, exclude_unset=True),
                )

        # Handle Invoke scenarios where the agent will return a specific body and return code.
        if context.activity.type == ActivityTypes.invoke:

            with spans.AdapterSendActivities([context.activity]):
                activity_invoke_response: Activity | None = cast(
                    Activity | None, context.turn_state.get(self.INVOKE_RESPONSE_KEY)
                )
                if not activity_invoke_response:
                    return InvokeResponse(status=HTTPStatus.NOT_IMPLEMENTED)

                return InvokeResponse.model_validate(activity_invoke_response.value)

        # No body to return
        return None
