import asyncio

import aiohttp
import pytest

from microsoft_agents.activity import (
    Activity,
    ActivityTypes,
    ChannelAccount,
    ConversationAccount,
    ConversationReference,
    ConversationResourceResponse,
    ConversationParameters,
    DeliveryModes,
)
from microsoft_agents.hosting.core import (
    ChannelServiceAdapter,
    TurnContext,
    ConnectorClientBase,
    UserTokenClientBase,
    ChannelServiceClientFactoryBase,
    RestChannelServiceClientFactory,
    TeamsConnectorClient,
    UserTokenClient,
    Connections,
    ClaimsIdentity,
    HttpAdapterBase,
    OutboundHostValidator,
)
from microsoft_agents.hosting.core.connector.conversations_base import ConversationsBase


class MyChannelServiceAdapter(ChannelServiceAdapter):
    pass


class TestChannelServiceAdapter:

    @pytest.fixture
    def connector_client(self, mocker):
        connector_client = mocker.Mock(spec=TeamsConnectorClient)
        mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.TeamsConnectorClient",
            return_value=connector_client,
        )
        return connector_client

    @pytest.fixture
    def user_token_client(self, mocker):
        user_token_client = mocker.Mock(spec=UserTokenClient)
        mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.UserTokenClient",
            return_value=user_token_client,
        )
        return user_token_client

    @pytest.fixture
    def connection_manager(self, mocker, user_token_client):
        connection_manager = mocker.Mock(spec=Connections)
        connection_manager.get_token_provider = mocker.Mock(
            return_value=user_token_client
        )
        return connection_manager

    @pytest.fixture
    def factory(self, connection_manager):
        client_factory = RestChannelServiceClientFactory(connection_manager)
        return client_factory

    @pytest.fixture
    def adapter(self, factory):
        return MyChannelServiceAdapter(factory)

    @pytest.mark.asyncio
    async def test_create_conversation_basic(
        self, mocker, user_token_client, connector_client, adapter
    ):

        user_token_client.get_access_token = mocker.AsyncMock(
            return_value="user_token_value"
        )
        adapter.run_pipeline = mocker.AsyncMock()

        connector_client.conversations = mocker.Mock(spec=ConversationsBase)
        connector_client.conversations.create_conversation.return_value = (
            ConversationResourceResponse(
                activity_id="activity123",
                service_url="https://service.url",
                id="conversation123",
            )
        )

        async def callback(context: TurnContext):
            return None

        await adapter.create_conversation(
            "agent_app_id",
            "channel_id",
            "service_url",
            "audience",
            ConversationParameters(),
            callback,
        )

        adapter.run_pipeline.assert_awaited_once()

        context_arg, callback_arg = adapter.run_pipeline.call_args[0]
        assert callback_arg == callback
        assert context_arg.activity.conversation.id == "conversation123"
        assert context_arg.activity.channel_id == "channel_id"
        assert context_arg.activity.service_url == "service_url"
        connector_client.close.assert_awaited_once_with()
        user_token_client.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(
                aiohttp.ClientResponseError(
                    request_info=None, history=(), status=403, message="Forbidden"
                ),
                id="forbidden",
            ),
            pytest.param(
                aiohttp.ClientResponseError(
                    request_info=None,
                    history=(),
                    status=429,
                    message="Too Many Requests",
                ),
                id="rate-limited",
            ),
            pytest.param(TimeoutError("request timed out"), id="timeout"),
            pytest.param(asyncio.CancelledError(), id="cancelled"),
        ],
    )
    async def test_create_conversation_closes_connector_when_request_fails(
        self, mocker, user_token_client, connector_client, adapter, factory, error
    ):
        user_token_client.get_access_token = mocker.AsyncMock(
            return_value="user_token_value"
        )
        connector_client.conversations = mocker.Mock(spec=ConversationsBase)
        connector_client.conversations.create_conversation.side_effect = error
        create_user_token_client = mocker.patch.object(
            factory, "create_user_token_client"
        )
        adapter.run_pipeline = mocker.AsyncMock()

        with pytest.raises(type(error)) as exc_info:
            await adapter.create_conversation(
                "agent_app_id",
                "channel_id",
                "service_url",
                "audience",
                ConversationParameters(),
                mocker.AsyncMock(),
            )

        assert exc_info.value is error
        connector_client.close.assert_awaited_once_with()
        create_user_token_client.assert_not_awaited()
        adapter.run_pipeline.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_create_conversation_closes_connector_when_user_token_creation_fails(
        self, mocker, user_token_client, connector_client, adapter, factory
    ):
        user_token_client.get_access_token = mocker.AsyncMock(
            return_value="user_token_value"
        )
        connector_client.conversations = mocker.Mock(spec=ConversationsBase)
        connector_client.conversations.create_conversation.return_value = (
            ConversationResourceResponse(
                id="conversation123", activity_id="activity123"
            )
        )
        error = RuntimeError("user token client creation failed")
        mocker.patch.object(factory, "create_user_token_client", side_effect=error)
        adapter.run_pipeline = mocker.AsyncMock()

        with pytest.raises(RuntimeError) as exc_info:
            await adapter.create_conversation(
                "agent_app_id",
                "channel_id",
                "service_url",
                "audience",
                ConversationParameters(),
                mocker.AsyncMock(),
            )

        assert exc_info.value is error
        connector_client.close.assert_awaited_once_with()
        adapter.run_pipeline.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "delivery_mode, service_url",
        [
            [DeliveryModes.expect_replies, None],
            [DeliveryModes.stream, None],
            [DeliveryModes.expect_replies, "https://service.url"],
            [DeliveryModes.stream, "https://service.url"],
        ],
    )
    async def test_process_activity_expect_replies_and_stream(
        self, mocker, user_token_client, adapter, delivery_mode, service_url
    ):
        user_token_client.get_access_token = mocker.AsyncMock(
            return_value="user_token_value"
        )
        adapter.run_pipeline = mocker.AsyncMock()

        async def callback(context: TurnContext):
            return None

        activity = Activity(  # type: ignore
            type="message",
            conversation={"id": "conversation123"},
            channel_id="channel_id",
            delivery_mode=delivery_mode,
        )
        activity.service_url = service_url

        claims_identity = ClaimsIdentity(
            {
                "aud": "agent_app_id",
                "ver": "2.0",
                "azp": "outgoing_app_id",
            },
        )

        await adapter.process_activity(
            claims_identity,
            activity,
            callback,
        )

        adapter.run_pipeline.assert_awaited_once()

        context_arg, callback_arg = adapter.run_pipeline.call_args[0]
        assert callback_arg == callback
        assert context_arg.activity == activity

        assert context_arg.activity.conversation.id == "conversation123"
        assert context_arg.activity.channel_id == "channel_id"
        assert context_arg.activity.service_url == service_url
        assert context_arg.services.get(UserTokenClientBase) is user_token_client
        assert not context_arg.services.has(ConnectorClientBase)

    @pytest.mark.asyncio
    async def test_send_activities_buffers_expect_replies_without_connector(
        self, adapter
    ):
        context = TurnContext(
            adapter,
            Activity(
                type=ActivityTypes.message,
                conversation={"id": "conversation123"},
                channel_id="channel_id",
                delivery_mode=DeliveryModes.expect_replies,
            ),
        )
        activities = [
            Activity(type=ActivityTypes.message, text="reply"),
            Activity(type=ActivityTypes.typing),
        ]

        responses = await adapter.send_activities(context, activities)

        assert len(responses) == 2
        assert context.buffered_reply_activities == activities
        assert not context.services.has(ConnectorClientBase)

    @pytest.mark.asyncio
    async def test_process_activity_normal_no_service_url(
        self, mocker, user_token_client, adapter
    ):
        user_token_client.get_access_token = mocker.AsyncMock(
            return_value="user_token_value"
        )
        adapter.run_pipeline = mocker.AsyncMock()

        async def callback(context: TurnContext):
            return None

        activity = Activity(  # type: ignore
            type="message",
            conversation={"id": "conversation123"},
            channel_id="channel_id",
        )

        claims_identity = ClaimsIdentity(
            {
                "aud": "agent_app_id",
                "ver": "2.0",
                "azp": "outgoing_app_id",
            },
        )

        with pytest.raises(Exception) as exc_info:
            await adapter.process_activity(
                claims_identity,
                activity,
                callback,
            )

    @pytest.mark.asyncio
    async def test_process_proactive(
        self, mocker, user_token_client, connector_client, adapter, factory
    ):
        user_token_client.get_access_token = mocker.AsyncMock(
            return_value="user_token_value"
        )
        adapter.run_pipeline = mocker.AsyncMock()
        create_connector_client = mocker.spy(factory, "create_connector_client")

        async def callback(context: TurnContext):
            return None

        activity = Activity(  # type: ignore
            type="message",
            conversation={"id": "conversation123"},
            channel_id="channel_id",
            service_url="service_url",
            recipient={"id": "agent_app_id"},
            from_property={"id": "user_id"},
        )

        claims_identity = ClaimsIdentity(
            {
                "aud": "agent_app_id",
                "ver": "2.0",
                "azp": "outgoing_app_id",
            },
        )

        await adapter.process_proactive(
            claims_identity,
            activity,
            "audience",
            callback,
        )

        adapter.run_pipeline.assert_awaited_once()

        context_arg, callback_arg = adapter.run_pipeline.call_args[0]
        assert callback_arg == callback
        assert context_arg.activity == activity

        assert context_arg.activity.conversation.id == "conversation123"
        assert context_arg.activity.channel_id == "channel_id"
        assert context_arg.activity.service_url == "service_url"
        assert context_arg.services.get(UserTokenClientBase) is user_token_client
        assert context_arg.services.get(ConnectorClientBase) is connector_client
        create_connector_client.assert_awaited_once_with(
            context_arg,
            claims_identity,
            "service_url",
            "audience",
            use_anonymous=False,
        )
        connector_client.close.assert_awaited_once_with()
        user_token_client.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_process_proactive_closes_user_token_when_connector_creation_fails(
        self, mocker, user_token_client, adapter, factory
    ):
        user_token_client.get_access_token = mocker.AsyncMock(
            return_value="user_token_value"
        )
        error = RuntimeError("connector client creation failed")
        create_connector_client = mocker.patch.object(
            factory, "create_connector_client", side_effect=error
        )
        adapter.run_pipeline = mocker.AsyncMock()
        identity = ClaimsIdentity({"aud": "agent_app_id"})
        callback = mocker.AsyncMock()

        with pytest.raises(RuntimeError) as exc_info:
            await adapter.process_proactive(
                identity,
                Activity(
                    type="message",
                    conversation={"id": "conversation123"},
                    channel_id="channel_id",
                    service_url="service_url",
                    recipient={"id": "agent_app_id"},
                    from_property={"id": "user_id"},
                ),
                "audience",
                callback,
            )

        assert exc_info.value is error
        create_connector_client.assert_awaited_once_with(
            mocker.ANY,
            identity,
            "service_url",
            "audience",
            use_anonymous=False,
        )
        user_token_client.close.assert_awaited_once_with()
        adapter.run_pipeline.assert_not_awaited()
        callback.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_proactive_attempts_all_cleanup_when_connector_close_fails(
        self, mocker, user_token_client, connector_client, adapter
    ):
        user_token_client.get_access_token = mocker.AsyncMock(
            return_value="user_token_value"
        )
        connector_error = RuntimeError("connector close failed")
        connector_client.close = mocker.AsyncMock(side_effect=connector_error)
        user_token_client.close = mocker.AsyncMock()
        context_cleanup = mocker.AsyncMock()

        async def run_pipeline(context, callback):
            context._on_aclose(context_cleanup)

        adapter.run_pipeline = mocker.AsyncMock(side_effect=run_pipeline)
        activity = Activity(
            type="message",
            conversation={"id": "conversation123"},
            channel_id="channel_id",
            service_url="service_url",
            recipient={"id": "agent_app_id"},
            from_property={"id": "user_id"},
        )

        with pytest.raises(RuntimeError, match="connector close failed"):
            await adapter.process_proactive(
                ClaimsIdentity({"aud": "agent_app_id"}),
                activity,
                "audience",
                mocker.AsyncMock(),
            )

        connector_client.close.assert_awaited_once_with()
        user_token_client.close.assert_awaited_once_with()
        context_cleanup.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_proactive_rejects_anonymous_identity_before_creating_clients(
        self, mocker
    ):
        factory = mocker.Mock(spec=ChannelServiceClientFactoryBase)
        factory.create_user_token_client = mocker.AsyncMock()
        factory.create_connector_client = mocker.AsyncMock()
        adapter = MyChannelServiceAdapter(factory)
        adapter.run_pipeline = mocker.AsyncMock()
        identity = ClaimsIdentity()
        activity = Activity(
            type="message",
            conversation={"id": "conversation123"},
            channel_id="channel_id",
            service_url="service_url",
            recipient={"id": "agent_app_id"},
            from_property={"id": "user_id"},
        )
        callback = mocker.AsyncMock()

        with pytest.raises(
            ValueError, match="Anonymous proactive delivery is not yet implemented"
        ):
            await adapter.process_proactive(
                identity,
                activity,
                "audience",
                callback,
            )

        factory.create_user_token_client.assert_not_awaited()
        factory.create_connector_client.assert_not_awaited()
        adapter.run_pipeline.assert_not_awaited()
        callback.assert_not_awaited()


class TestChannelServiceAdapterValidation:
    @pytest.fixture
    def factory(self, mocker):
        return mocker.Mock(spec=ChannelServiceClientFactoryBase)

    @pytest.fixture
    def adapter(self, factory):
        return MyChannelServiceAdapter(
            factory,
            host_validator=OutboundHostValidator(
                enabled=True,
                hosts=["allowed.example"],
                include_default_microsoft_hosts=False,
            ),
        )

    @pytest.fixture
    def reference(self):
        return ConversationReference(
            channel_id="test",
            agent=ChannelAccount(id="agent_app_id"),
            user=ChannelAccount(id="user_id"),
            conversation=ConversationAccount(id="conversation123"),
            service_url="https://allowed.example/",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "entrypoint",
        [
            "continue_conversation",
            "continue_conversation_with_claims",
            "create_conversation",
        ],
    )
    @pytest.mark.parametrize(
        "service_url",
        ["https://excluded.example/", "http://allowed.example/"],
    )
    async def test_public_entrypoints_reject_destination_before_creating_clients(
        self, mocker, adapter, factory, reference, entrypoint, service_url
    ):
        reference = reference.model_copy(update={"service_url": service_url})
        callback = mocker.AsyncMock()

        with pytest.raises(RuntimeError, match="service URL host is not allowed"):
            if entrypoint == "continue_conversation":
                await adapter.continue_conversation(
                    "agent_app_id", reference.get_continuation_activity(), callback
                )
            elif entrypoint == "continue_conversation_with_claims":
                await adapter.continue_conversation_with_claims(
                    ClaimsIdentity({"aud": "agent_app_id"}),
                    reference.get_continuation_activity(),
                    callback,
                )
            else:
                await adapter.create_conversation(
                    "agent_app_id",
                    str(reference.channel_id),
                    service_url,
                    "audience",
                    ConversationParameters(),
                    callback,
                )

        factory.create_user_token_client.assert_not_awaited()
        factory.create_connector_client.assert_not_awaited()
        callback.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "entrypoint",
        [
            "continue_conversation",
            "continue_conversation_with_claims",
            "create_conversation",
        ],
    )
    @pytest.mark.parametrize("allow_http", [False, True])
    async def test_http_adapter_proactive_paths_honor_loopback_permission(
        self, mocker, factory, reference, entrypoint, allow_http
    ):
        service_url = "http://localhost:3978/"
        adapter = HttpAdapterBase(
            channel_service_client_factory=factory,
            host_validator=OutboundHostValidator(
                enabled=True,
                hosts=["localhost"],
                include_default_microsoft_hosts=False,
                allow_private_network_addresses=True,
                allow_http_for_loopback=allow_http,
            ),
        )
        connector = mocker.Mock(spec=ConnectorClientBase)
        connector.conversations = mocker.Mock(spec=ConversationsBase)
        connector.conversations.create_conversation.return_value = (
            ConversationResourceResponse(id="created-conversation")
        )
        factory.create_connector_client.return_value = connector
        factory.create_user_token_client.return_value = mocker.Mock(
            spec=UserTokenClientBase
        )
        reference = reference.model_copy(update={"service_url": service_url})
        callback = mocker.AsyncMock()

        if entrypoint == "continue_conversation":
            operation = adapter.continue_conversation(
                "agent_app_id", reference.get_continuation_activity(), callback
            )
        elif entrypoint == "continue_conversation_with_claims":
            operation = adapter.continue_conversation_with_claims(
                ClaimsIdentity({"aud": "agent_app_id"}),
                reference.get_continuation_activity(),
                callback,
                audience="custom-audience",
            )
        else:
            operation = adapter.create_conversation(
                "agent_app_id",
                str(reference.channel_id),
                service_url,
                "custom-audience",
                ConversationParameters(agent=reference.agent),
                callback,
            )

        if not allow_http:
            with pytest.raises(RuntimeError, match="service URL host is not allowed"):
                await operation
            factory.create_user_token_client.assert_not_awaited()
            factory.create_connector_client.assert_not_awaited()
            callback.assert_not_awaited()
            return

        await operation

        callback.assert_awaited_once()
        context = callback.await_args.args[0]
        assert context.activity.service_url == service_url
        expected_audience = (
            adapter.create_claims_identity("agent_app_id").get_token_audience()
            if entrypoint == "continue_conversation"
            else "custom-audience"
        )
        factory.create_connector_client.assert_awaited_once_with(
            None if entrypoint == "create_conversation" else context,
            context.identity,
            service_url,
            expected_audience,
            use_anonymous=False,
        )
        factory.create_user_token_client.assert_awaited_once_with(
            context, context.identity, False
        )
        if entrypoint == "create_conversation":
            assert context.activity.conversation.id == "created-conversation"

    @pytest.mark.parametrize(
        ("field", "value", "message"),
        [
            ("channel_id", None, "Channel ID"),
            ("agent", None, "Agent ID"),
            ("agent", ChannelAccount(), "Agent ID"),
            ("service_url", None, "Service URL"),
            ("service_url", "", "Service URL"),
            ("conversation", None, "Conversation ID"),
            (
                "conversation",
                ConversationAccount(id="conversation123").model_copy(update={"id": ""}),
                "Conversation ID",
            ),
        ],
    )
    def test_validate_conversation_reference_rejects_missing_addressing(
        self, adapter, reference, field, value, message
    ):
        reference = reference.model_copy(update={field: value})

        with pytest.raises(ValueError, match=message):
            adapter._validate_conversation_reference(reference)

    @pytest.mark.parametrize("validate_conversation", [False, True])
    def test_validate_conversation_reference_accepts_complete_reference(
        self, adapter, reference, validate_conversation
    ):
        adapter._validate_conversation_reference(reference, validate_conversation)

    @pytest.mark.parametrize("user", [None, ChannelAccount()])
    def test_validate_conversation_accepts_reference_without_user_id(
        self, adapter, reference, user
    ):
        reference = reference.model_copy(update={"user": user})

        adapter._validate_conversation(
            ClaimsIdentity({"aud": "agent_app_id"}), reference
        )

    def test_validate_conversation_reference_can_skip_conversation_check(
        self, adapter, reference
    ):
        reference = reference.model_copy(update={"conversation": None})

        adapter._validate_conversation_reference(reference, validate_conversation=False)

        with pytest.raises(ValueError, match="Conversation ID"):
            adapter._validate_conversation_reference(reference)

    @pytest.mark.parametrize(
        "url",
        [
            "https://excluded.example/",
            "http://allowed.example/",
        ],
    )
    @pytest.mark.parametrize("enabled", [False, True])
    def test_validate_outbound_service_url_enforces_enabled_validator(
        self, mocker, url, enabled
    ):
        adapter = MyChannelServiceAdapter(
            mocker.Mock(spec=ChannelServiceClientFactoryBase),
            host_validator=OutboundHostValidator(
                enabled=enabled,
                hosts=["allowed.example"],
                include_default_microsoft_hosts=False,
            ),
        )

        if enabled:
            with pytest.raises(RuntimeError, match="service URL host is not allowed"):
                adapter._validate_outbound_service_url(url)
        else:
            adapter._validate_outbound_service_url(url)

    def test_validate_outbound_service_url_accepts_allowlisted_host(
        self, adapter, reference
    ):
        adapter._validate_outbound_service_url(reference.service_url)

    @pytest.mark.parametrize(
        ("identity", "message"),
        [
            (ClaimsIdentity(), "Anonymous proactive delivery"),
            (
                ClaimsIdentity(authentication_type="anonymous"),
                "Anonymous proactive delivery",
            ),
            (
                ClaimsIdentity(authentication_type="authenticated"),
                "aud claim is required",
            ),
            (ClaimsIdentity({"aud": ""}), "aud claim is required"),
            (ClaimsIdentity({"sub": "user_id"}), "aud claim is required"),
        ],
    )
    def test_validate_proactive_identity_rejects_invalid_identity(
        self, adapter, identity, message
    ):
        with pytest.raises(ValueError, match=message):
            adapter._validate_proactive_identity(identity)

    @pytest.mark.parametrize(
        "claims", [{"aud": "agent_app_id"}, {"appid": "agent_app_id"}]
    )
    def test_validate_proactive_identity_accepts_app_identity(self, adapter, claims):
        adapter._validate_proactive_identity(ClaimsIdentity(claims))

    @pytest.mark.parametrize(
        ("create", "invalid", "error", "message"),
        [
            (False, "channel", ValueError, "[Cc]hannel"),
            (False, "url", ValueError, "Service URL"),
            (True, "url", ValueError, "Service URL"),
            (False, "host", RuntimeError, "service URL host is not allowed"),
            (True, "host", RuntimeError, "service URL host is not allowed"),
            (False, "identity", ValueError, "Anonymous proactive delivery"),
            (True, "identity", ValueError, "Anonymous proactive delivery"),
            (False, "audience", ValueError, "aud claim is required"),
            (True, "audience", ValueError, "aud claim is required"),
        ],
    )
    def test_conversation_validators_enforce_required_fields_host_and_identity(
        self, adapter, reference, create, invalid, error, message
    ):
        identity = ClaimsIdentity({"aud": "agent_app_id"})
        if invalid == "channel":
            reference = reference.model_copy(update={"channel_id": None})
        elif invalid == "url":
            reference = reference.model_copy(update={"service_url": None})
        elif invalid == "host":
            reference = reference.model_copy(
                update={"service_url": "https://excluded.example/"}
            )
        elif invalid == "identity":
            identity = ClaimsIdentity()
        else:
            identity = ClaimsIdentity({"sub": "user_id"})

        with pytest.raises(error, match=message):
            if create:
                adapter._validate_create_conversation(identity, reference.service_url)
            else:
                adapter._validate_conversation(identity, reference)

    @pytest.mark.parametrize("create", [False, True])
    def test_conversation_validators_accept_valid_destination(
        self, adapter, reference, create
    ):
        identity = ClaimsIdentity({"aud": "agent_app_id"})

        if create:
            adapter._validate_create_conversation(identity, reference.service_url)
        else:
            adapter._validate_conversation(identity, reference)
