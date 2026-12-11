# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import socket

import pytest
from aiohttp import TCPConnector, web
from aiohttp.test_utils import TestServer

from microsoft_agents.activity import Activity, RoleTypes, ChannelAccount
from microsoft_agents.hosting.core import (
    ConnectorClientBase,
    HttpAdapterBase,
    OutboundHostValidator,
    RestChannelServiceClientFactory,
    TurnContext,
    UserTokenClientBase,
)
from microsoft_agents.hosting.core.authorization import (
    AuthenticationConstants,
    ClaimsIdentity,
    Connections,
    AccessTokenProviderBase,
    AgentAuthConfiguration,
    ConnectionSettingsBase,
)
from microsoft_agents.hosting.core.connector.teams import TeamsConnectorClient
from microsoft_agents.hosting.core.security._connector import _SSRFError

from tests._common.data import DEFAULT_TEST_VALUES

DEFAULTS = DEFAULT_TEST_VALUES()


class TestRestChannelServiceClientFactory:

    @pytest.fixture
    def activity(self):
        return Activity(
            type="message",
            channel_id="msteams",
            from_property=ChannelAccount(id="user1", role=RoleTypes.user),
            recipient=ChannelAccount(id="bot1", role=RoleTypes.agent),
            service_url="https://service.url/",
            conversation={"id": "conv1"},
            id="activity1",
            text="Hello, World!",
        )

    @pytest.fixture(params=[True, False])
    def context_flag(self, request):
        return request.param

    @pytest.fixture
    def authenticated_identity(self):
        return ClaimsIdentity(
            claims={"aud": DEFAULTS.ms_app_id}, authentication_type="test"
        )

    @pytest.fixture
    def activity_agentic_user(self):
        return Activity(
            type="message",
            channel_id="msteams",
            from_property=ChannelAccount(id="agentic_user", role=RoleTypes.user),
            recipient=ChannelAccount(
                id="bot1",
                agentic_app_id="agentic_app_id",
                agentic_user_id="agentic_user_id",
                tenant_id="tenant_id",
                role=RoleTypes.agentic_user,
            ),
            service_url="https://service.url/",
            conversation={"id": "conv1"},
            id="activity_agentic1",
            text="Hello, World!",
            properties={"agenticRequest": True},
        )

    @pytest.fixture
    def activity_agentic_identity(self):
        return Activity(
            type="message",
            channel_id="msteams",
            from_property=ChannelAccount(id="agentic_user", role=RoleTypes.user),
            recipient=ChannelAccount(
                id="bot1",
                agentic_app_id="agentic_app_id",
                tenant_id="tenant_id",
                role=RoleTypes.agentic_identity,
            ),
            service_url="https://service.url/",
            conversation={"id": "conv1"},
            id="activity_agentic1",
            text="Hello, World!",
            properties={"agenticRequest": True},
        )

    @pytest.mark.parametrize(
        "token_service_endpoint, token_service_audience",
        [
            (
                AuthenticationConstants.AGENTS_SDK_OAUTH_URL,
                AuthenticationConstants.AGENTS_SDK_SCOPE,
            ),
            ("https://custom.token.endpoint", "https://custom.token.audience"),
        ],
    )
    @pytest.mark.asyncio
    async def test_create_connector_client_anonymous(
        self,
        mocker,
        activity,
        token_service_endpoint,
        token_service_audience,
        context_flag,
    ):
        mock_connector_client = mocker.Mock(spec=TeamsConnectorClient)
        constructor = mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.TeamsConnectorClient",
            return_value=mock_connector_client,
        )

        factory = RestChannelServiceClientFactory(
            mocker.Mock(spec=Connections),
            token_service_endpoint,
            token_service_audience,
        )

        context = mocker.Mock(spec=TurnContext)
        context.activity = activity
        claims_identity = mocker.Mock(spec=ClaimsIdentity)
        scopes = ["scope1"]
        audience = "https://service.audience/"

        res = await factory.create_connector_client(
            context if context_flag else None,
            claims_identity,
            DEFAULTS.service_url,
            audience,
            scopes,
            use_anonymous=True,
        )

        # verify
        constructor.assert_called_once_with(
            endpoint=DEFAULTS.service_url, token="", session=None
        )
        assert res == mock_connector_client

    @pytest.mark.parametrize(
        "token_service_endpoint, token_service_audience",
        [
            (
                AuthenticationConstants.AGENTS_SDK_OAUTH_URL,
                AuthenticationConstants.AGENTS_SDK_SCOPE,
            ),
            ("https://custom.token.endpoint", "https://custom.token.audience"),
        ],
    )
    @pytest.mark.asyncio
    async def test_create_connector_client_normal_no_scopes(
        self,
        mocker,
        activity,
        token_service_endpoint,
        token_service_audience,
        context_flag,
    ):
        # setup
        mock_connector_client = mocker.Mock(spec=TeamsConnectorClient)
        constructor = mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.TeamsConnectorClient",
            return_value=mock_connector_client,
        )

        token_provider = mocker.Mock(spec=AccessTokenProviderBase)
        token_provider.get_access_token = mocker.AsyncMock(return_value=DEFAULTS.token)

        connection_manager = mocker.Mock(spec=Connections)
        connection_manager.get_token_provider = mocker.Mock(return_value=token_provider)

        factory = RestChannelServiceClientFactory(
            connection_manager, token_service_endpoint, token_service_audience
        )

        claims_identity = mocker.Mock(spec=ClaimsIdentity)
        service_url = DEFAULTS.service_url
        audience = "https://service.audience/"
        claims_identity.get_token_scope = mocker.Mock(
            return_value=[f"{audience}/.default"]
        )

        context = mocker.Mock(spec=TurnContext)
        context.activity = activity

        # test

        await factory.create_connector_client(
            context if context_flag else None,
            claims_identity,
            service_url,
            audience,
            None,
        )

        # verify
        assert connection_manager.get_token_provider.call_count == 1
        connection_manager.get_token_provider.assert_called_once_with(
            claims_identity, service_url
        )
        assert token_provider.get_access_token.call_count == 1
        token_provider.get_access_token.assert_called_once_with(
            audience, [f"{audience}/.default"]
        )
        constructor.assert_called_once_with(
            endpoint=DEFAULTS.service_url, token=DEFAULTS.token, session=None
        )

    @pytest.mark.parametrize(
        "token_service_endpoint, token_service_audience",
        [
            (
                AuthenticationConstants.AGENTS_SDK_OAUTH_URL,
                AuthenticationConstants.AGENTS_SDK_SCOPE,
            ),
            ("https://custom.token.endpoint", "https://custom.token.audience"),
        ],
    )
    @pytest.mark.asyncio
    async def test_create_connector_client_normal(
        self,
        mocker,
        activity,
        token_service_endpoint,
        token_service_audience,
        context_flag,
    ):
        # setup
        mock_connector_client = mocker.Mock(spec=TeamsConnectorClient)
        constructor = mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.TeamsConnectorClient",
            return_value=mock_connector_client,
        )

        token_provider = mocker.Mock(spec=AccessTokenProviderBase)
        token_provider.get_access_token = mocker.AsyncMock(return_value=DEFAULTS.token)

        connection_manager = mocker.Mock(spec=Connections)
        connection_manager.get_token_provider = mocker.Mock(return_value=token_provider)

        factory = RestChannelServiceClientFactory(
            connection_manager, token_service_endpoint, token_service_audience
        )

        claims_identity = mocker.Mock(spec=ClaimsIdentity)
        service_url = DEFAULTS.service_url
        audience = "https://service.audience/"
        scopes = ["scope1", "scope2"]

        context = mocker.Mock(spec=TurnContext)
        context.activity = activity

        # test

        await factory.create_connector_client(
            context if context_flag else None,
            claims_identity,
            service_url,
            audience,
            scopes,
        )

        # verify
        assert connection_manager.get_token_provider.call_count == 1
        connection_manager.get_token_provider.assert_called_once_with(
            claims_identity, service_url
        )
        assert token_provider.get_access_token.call_count == 1
        token_provider.get_access_token.assert_called_once_with(audience, scopes)
        constructor.assert_called_once_with(
            endpoint=DEFAULTS.service_url, token=DEFAULTS.token, session=None
        )

    @pytest.mark.parametrize("alt_blueprint", [True, False])
    @pytest.mark.asyncio
    async def test_create_connector_client_agentic_identity(
        self, mocker, activity_agentic_identity, alt_blueprint, authenticated_identity
    ):
        # setup
        mock_connector_client = mocker.Mock(spec=TeamsConnectorClient)
        constructor = mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.TeamsConnectorClient",
            return_value=mock_connector_client,
        )

        token_provider = mocker.Mock(spec=AccessTokenProviderBase)
        token_provider.get_agentic_instance_token = mocker.AsyncMock(
            return_value=(DEFAULTS.token, None)
        )

        connection_manager = mocker.Mock(spec=Connections)
        connection_manager.get_token_provider = mocker.Mock(return_value=token_provider)

        auth_config = AgentAuthConfiguration()
        if alt_blueprint:
            auth_config.ALT_BLUEPRINT_ID = "alt_blueprint_id"
            connection_manager.get_connection = mocker.Mock(return_value=token_provider)
        token_provider.config = ConnectionSettingsBase._from_agent_auth_config(
            auth_config
        )

        factory = RestChannelServiceClientFactory(connection_manager)

        claims_identity = authenticated_identity
        service_url = DEFAULTS.service_url
        audience = "https://service.audience/"
        scopes = ["scope1", "scope2"]

        context = mocker.Mock(spec=TurnContext)
        context.activity = activity_agentic_identity
        context.identity = claims_identity

        # test

        await factory.create_connector_client(
            context,
            claims_identity,
            service_url,
            audience,
            scopes,
        )

        # verify
        assert connection_manager.get_token_provider.call_count == 1
        connection_manager.get_token_provider.assert_called_once_with(
            context.identity, service_url
        )
        if alt_blueprint:
            connection_manager.get_connection.assert_called_once_with(
                "alt_blueprint_id"
            )
        assert token_provider.get_agentic_instance_token.call_count == 1
        token_provider.get_agentic_instance_token.assert_called_once_with(
            "tenant_id", "agentic_app_id"
        )
        constructor.assert_called_once_with(
            endpoint=DEFAULTS.service_url, token=DEFAULTS.token, session=None
        )

    @pytest.mark.asyncio
    async def test_create_connector_client_agentic_identity_non_msal_provider(
        self, mocker, activity_agentic_identity, authenticated_identity
    ):
        """Providers without ``_msal_configuration`` (e.g. the Entra sidecar)
        must still work via the generic ``config`` attribute."""
        # setup
        mock_connector_client = mocker.Mock(spec=TeamsConnectorClient)
        mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.TeamsConnectorClient",
            return_value=mock_connector_client,
        )

        token_provider = mocker.Mock(spec=AccessTokenProviderBase)
        token_provider.get_agentic_instance_token = mocker.AsyncMock(
            return_value=(DEFAULTS.token, DEFAULTS.token)
        )

        connection_manager = mocker.Mock(spec=Connections)
        connection_manager.get_token_provider = mocker.Mock(return_value=token_provider)

        # Non-MSAL provider: exposes typed settings with an alternate blueprint.
        auth_config = AgentAuthConfiguration()
        auth_config.ALT_BLUEPRINT_ID = "alt_blueprint_id"
        token_provider.config = ConnectionSettingsBase._from_agent_auth_config(
            auth_config
        )
        connection_manager.get_connection = mocker.Mock(return_value=token_provider)

        factory = RestChannelServiceClientFactory(connection_manager)

        context = mocker.Mock(spec=TurnContext)
        context.activity = activity_agentic_identity
        context.identity = authenticated_identity

        # test
        await factory.create_connector_client(
            context,
            authenticated_identity,
            DEFAULTS.service_url,
            "https://service.audience/",
            ["scope1", "scope2"],
        )

        # Verify the alternate blueprint redirect uses provider-independent settings.
        connection_manager.get_connection.assert_called_once_with("alt_blueprint_id")
        token_provider.get_agentic_instance_token.assert_called_once_with(
            "tenant_id", "agentic_app_id"
        )

    @pytest.mark.asyncio
    async def test_create_connector_client_agentic_no_configuration(
        self, mocker, activity_agentic_identity, authenticated_identity
    ):
        """A provider without an alternate blueprint configured must not raise; it
        should simply skip the alternate-blueprint redirect."""
        # setup
        mock_connector_client = mocker.Mock(spec=TeamsConnectorClient)
        mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.TeamsConnectorClient",
            return_value=mock_connector_client,
        )

        token_provider = mocker.Mock(spec=AccessTokenProviderBase)
        token_provider.get_agentic_instance_token = mocker.AsyncMock(
            return_value=(DEFAULTS.token, DEFAULTS.token)
        )
        token_provider.config = ConnectionSettingsBase()

        connection_manager = mocker.Mock(spec=Connections)
        connection_manager.get_token_provider = mocker.Mock(return_value=token_provider)
        connection_manager.get_connection = mocker.Mock()

        factory = RestChannelServiceClientFactory(connection_manager)

        context = mocker.Mock(spec=TurnContext)
        context.activity = activity_agentic_identity
        context.identity = authenticated_identity

        # test
        await factory.create_connector_client(
            context,
            authenticated_identity,
            DEFAULTS.service_url,
            "https://service.audience/",
            ["scope1", "scope2"],
        )

        # verify: no redirect attempted, token still acquired
        connection_manager.get_connection.assert_not_called()
        token_provider.get_agentic_instance_token.assert_called_once_with(
            "tenant_id", "agentic_app_id"
        )

    @pytest.mark.parametrize("alt_blueprint", [True, False])
    @pytest.mark.asyncio
    async def test_create_connector_client_agentic_user(
        self, mocker, activity_agentic_user, alt_blueprint, authenticated_identity
    ):
        # setup
        mock_connector_client = mocker.Mock(spec=TeamsConnectorClient)
        constructor = mocker.patch(
            "microsoft_agents.hosting.core.rest_channel_service_client_factory.TeamsConnectorClient",
            return_value=mock_connector_client,
        )

        token_provider = mocker.Mock(spec=AccessTokenProviderBase)
        token_provider.get_agentic_user_token = mocker.AsyncMock(
            return_value=DEFAULTS.token
        )

        connection_manager = mocker.Mock(spec=Connections)
        connection_manager.get_token_provider = mocker.Mock(return_value=token_provider)

        auth_config = AgentAuthConfiguration()
        if alt_blueprint:
            auth_config.ALT_BLUEPRINT_ID = "alt_blueprint_id"
            connection_manager.get_connection = mocker.Mock(return_value=token_provider)
        token_provider.config = ConnectionSettingsBase._from_agent_auth_config(
            auth_config
        )

        factory = RestChannelServiceClientFactory(connection_manager)

        claims_identity = authenticated_identity
        service_url = DEFAULTS.service_url
        audience = "https://service.audience/"
        scopes = ["scope1", "scope2"]

        context = mocker.Mock(spec=TurnContext)
        context.activity = activity_agentic_user
        context.identity = claims_identity

        # test

        await factory.create_connector_client(
            context,
            claims_identity,
            service_url,
            audience,
            scopes,
        )

        # verify
        assert connection_manager.get_token_provider.call_count == 1
        connection_manager.get_token_provider.assert_called_once_with(
            context.identity, service_url
        )
        if alt_blueprint:
            connection_manager.get_connection.assert_called_once_with(
                "alt_blueprint_id"
            )
        assert token_provider.get_agentic_user_token.call_count == 1
        token_provider.get_agentic_user_token.assert_called_once_with(
            "tenant_id",
            "agentic_app_id",
            "agentic_user_id",
            [AuthenticationConstants.APX_PRODUCTION_SCOPE],
        )
        constructor.assert_called_once_with(
            endpoint=DEFAULTS.service_url, token=DEFAULTS.token, session=None
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "role", [RoleTypes.agentic_identity, RoleTypes.agentic_user]
    )
    @pytest.mark.parametrize("client_kind", ["connector", "user_token"])
    @pytest.mark.parametrize(
        ("missing_identity", "error", "message"),
        [
            (False, PermissionError, "Authenticated identity required"),
            (True, ValueError, "context.identity is required for agentic activities"),
        ],
        ids=["anonymous", "missing"],
    )
    async def test_agentic_clients_reject_unauthenticated_identity(
        self,
        mocker,
        activity_agentic_user,
        role,
        client_kind,
        missing_identity,
        error,
        message,
    ):
        """Preserve missing-identity ValueError and reject anonymous provider lookup."""
        connections = mocker.Mock(spec=Connections)
        factory = RestChannelServiceClientFactory(connections)
        identity = ClaimsIdentity()
        context = mocker.Mock(spec=TurnContext)
        context.activity = activity_agentic_user
        context.activity.recipient.role = role
        context.identity = None if missing_identity else identity

        with pytest.raises(error, match=message):
            if client_kind == "connector":
                await factory.create_connector_client(
                    context,
                    identity,
                    DEFAULTS.service_url,
                    AuthenticationConstants.AGENTS_SDK_SCOPE,
                    use_anonymous=True,
                )
            else:
                await factory.create_user_token_client(context, identity)

        connections.get_token_provider.assert_not_called()
        connections.get_connection.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("client_kind", ["connector", "user_token"])
    @pytest.mark.parametrize(
        ("missing_field", "message"),
        [
            ("agentic_app_id", "Agent instance ID is required"),
            ("tenant_id", "Agentic tenant ID is required"),
            ("agentic_user_id", "Agentic user is required"),
        ],
    )
    async def test_agentic_clients_preserve_missing_field_value_error(
        self,
        mocker,
        activity_agentic_user,
        authenticated_identity,
        client_kind,
        missing_field,
        message,
    ):
        """Missing agentic fields retain ValueError through both public factories."""
        provider = mocker.Mock(spec=AccessTokenProviderBase)
        provider.config = ConnectionSettingsBase()
        connections = mocker.Mock(spec=Connections)
        connections.get_token_provider.return_value = provider
        factory = RestChannelServiceClientFactory(connections)
        context = mocker.Mock(spec=TurnContext)
        context.activity = activity_agentic_user
        context.identity = authenticated_identity
        setattr(context.activity.recipient, missing_field, None)

        with pytest.raises(ValueError, match=message):
            if client_kind == "connector":
                await factory.create_connector_client(
                    context,
                    authenticated_identity,
                    DEFAULTS.service_url,
                    AuthenticationConstants.AGENTS_SDK_SCOPE,
                )
            else:
                await factory.create_user_token_client(context, authenticated_identity)

        provider.get_agentic_instance_token.assert_not_called()
        provider.get_agentic_user_token.assert_not_called()

    @pytest.mark.asyncio
    async def test_anonymous_agentic_user_token_client_uses_no_credentials(
        self, mocker, activity_agentic_user
    ):
        """Explicit anonymous mode creates a client without resolving token providers."""
        connections = mocker.Mock(spec=Connections)
        factory = RestChannelServiceClientFactory(connections)
        identity = ClaimsIdentity()
        context = mocker.Mock(spec=TurnContext)
        context.identity = identity
        context.activity = activity_agentic_user

        client = await factory.create_user_token_client(
            context, identity, use_anonymous=True
        )
        await client.close()

        connections.get_token_provider.assert_not_called()
        connections.get_connection.assert_not_called()


@pytest.mark.integration
class TestValidatedClientTransport:
    @pytest.fixture(params=["connector", "mcs", "token"])
    def kind(self, request):
        return request.param

    @pytest.fixture
    def connections(self, mocker):
        provider = mocker.Mock(spec=AccessTokenProviderBase)
        provider.get_access_token = mocker.AsyncMock(return_value="connector-token")
        connections = mocker.Mock(spec=Connections)
        connections.get_token_provider.return_value = provider
        return connections

    @staticmethod
    def _validator():
        return OutboundHostValidator(
            hosts=["127.0.0.1"],
            enabled=True,
            include_default_microsoft_hosts=False,
            allow_private_network_addresses=True,
            allow_http_for_loopback=True,
        )

    async def _create_client(
        self, mocker, factory, kind, endpoint, use_anonymous=False
    ):
        identity = ClaimsIdentity({"aud": "agent-id"})
        context = mocker.Mock(spec=TurnContext)
        context.identity = identity
        context.activity = Activity(
            type="message",
            channel_id="msteams",
            recipient=ChannelAccount(
                id="agent-id",
                role=RoleTypes.connector_user if kind == "mcs" else RoleTypes.agent,
            ),
        )
        if kind == "token":
            return await factory.create_user_token_client(
                context, identity, use_anonymous=use_anonymous
            )
        return await factory.create_connector_client(
            context,
            identity,
            endpoint,
            "connector-audience",
            use_anonymous=use_anonymous,
        )

    @staticmethod
    async def _send(client, kind):
        if kind == "token":
            return await client.get_user_token("user-id", "oauth", "msteams")
        return await client.conversations.send_to_conversation(
            "conversation-id", Activity(type="message", text="outbound message")
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use_anonymous", [False, True])
    async def test_real_clients_send_to_correct_endpoint_and_manage_shared_session(
        self, mocker, connections, kind, use_anonymous
    ):
        requests = []

        async def handler(request):
            payload = await request.json() if request.method == "POST" else None
            requests.append(
                (request.path, request.headers.get("Authorization"), payload)
            )
            return web.json_response({"id": "sent-id", "token": "user-token"})

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        async with TestServer(app, host="127.0.0.1") as server:
            endpoint = str(server.make_url("/callback" if kind == "mcs" else "/"))
            factory = RestChannelServiceClientFactory(
                connections,
                token_service_endpoint=str(server.make_url("/")),
                validator=self._validator(),
            )
            client = await self._create_client(
                mocker, factory, kind, endpoint, use_anonymous
            )
            session = client._client
            try:
                children = (
                    [client.agent_sign_in, client.user_token]
                    if kind == "token"
                    else [client.conversations, client.attachments]
                )
                for child in children:
                    await child.close()
                assert not session.closed

                result = await self._send(client, kind)
                assert (result.token if kind == "token" else result.id) == (
                    "user-token" if kind == "token" else "sent-id"
                )
                expected_path = {
                    "connector": "/v3/conversations/conversation-id/activities",
                    "mcs": "/callback",
                    "token": "/api/usertoken/GetToken",
                }[kind]
                assert len(requests) == 1
                path, authorization, payload = requests[0]
                assert path == expected_path
                assert authorization == (
                    None if use_anonymous or kind == "mcs" else "Bearer connector-token"
                )
                if kind != "token":
                    assert payload["text"] == "outbound message"
            finally:
                await client.close()
            assert session.closed
            if use_anonymous:
                connections.get_token_provider.assert_not_called()

    @pytest.mark.asyncio
    async def test_disallowed_destination_is_rejected_before_server_receives_request(
        self, mocker, connections, kind
    ):
        handler = mocker.AsyncMock(return_value=web.json_response({"id": "unexpected"}))
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        validator = OutboundHostValidator(
            hosts=["allowed.example"], include_default_microsoft_hosts=False
        )
        async with TestServer(app, host="127.0.0.1") as server:
            endpoint = str(server.make_url("/"))
            factory = RestChannelServiceClientFactory(
                connections, token_service_endpoint=endpoint, validator=validator
            )
            async with await self._create_client(
                mocker, factory, kind, endpoint
            ) as client:
                with pytest.raises(_SSRFError, match="URL is not allowed"):
                    await self._send(client, kind)

            handler.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_redirect_to_disallowed_host_never_reaches_target(
        self, mocker, connections, kind
    ):
        paths = []
        target = None

        async def handler(request):
            await request.read()
            paths.append(request.path)
            if request.path == "/redirect-target":
                return web.json_response({"id": "unexpected", "token": "unexpected"})
            raise web.HTTPTemporaryRedirect(location=target)

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        async with TestServer(app, host="127.0.0.1") as server:
            target = str(server.make_url("/redirect-target").with_host("localhost"))
            endpoint = str(server.make_url("/"))
            factory = RestChannelServiceClientFactory(
                connections,
                token_service_endpoint=endpoint,
                validator=self._validator(),
            )
            async with await self._create_client(
                mocker, factory, kind, endpoint
            ) as client:
                with pytest.raises(_SSRFError, match="URL is not allowed"):
                    await self._send(client, kind)

            assert len(paths) == 1
            assert "/redirect-target" not in paths

    @pytest.mark.asyncio
    async def test_allowed_hostname_resolving_to_loopback_is_rejected(
        self, mocker, connections, kind
    ):
        resolver = mocker.AsyncMock(
            return_value=[
                {
                    "hostname": "allowed.example",
                    "host": "127.0.0.1",
                    "port": 443,
                    "family": socket.AF_INET,
                    "proto": 0,
                    "flags": 0,
                }
            ]
        )
        mocker.patch.object(TCPConnector, "_resolve_host", resolver)
        validator = OutboundHostValidator(
            hosts=["allowed.example"], include_default_microsoft_hosts=False
        )
        endpoint = "https://allowed.example/"
        factory = RestChannelServiceClientFactory(
            connections, token_service_endpoint=endpoint, validator=validator
        )
        async with await self._create_client(mocker, factory, kind, endpoint) as client:
            with pytest.raises(_SSRFError, match="127.0.0.1"):
                await self._send(client, kind)

        resolver.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("callback_fails", [False, True])
    async def test_proactive_turn_uses_adapter_policy_and_closes_real_clients(
        self, connections, callback_fails
    ):
        requests = []
        clients = []

        async def handler(request):
            await request.read()
            requests.append((request.path, request.headers.get("Authorization")))
            return web.json_response({"id": "sent-id", "token": "user-token"})

        async def callback(context):
            connector = context.services.get(ConnectorClientBase)
            tokens = context.services.get(UserTokenClientBase)
            clients.extend([connector, tokens])
            token = await tokens.get_user_token("user-id", "oauth", "msteams")
            assert token.token == "user-token"
            sent = await context.send_activity("proactive message")
            assert sent.id == "sent-id"
            if callback_fails:
                raise RuntimeError("callback failed")

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        async with TestServer(app, host="127.0.0.1") as server:
            endpoint = str(server.make_url("/"))
            adapter = HttpAdapterBase(
                connection_manager=connections,
                channel_service_client_factory_options={
                    "token_service_endpoint": endpoint
                },
                host_validator=self._validator(),
            )
            adapter.on_turn_error = None
            activity = Activity(
                type="event",
                channel_id="msteams",
                service_url=endpoint,
                conversation={"id": "conversation-id"},
                from_property=ChannelAccount(id="user-id"),
                recipient=ChannelAccount(id="agent-id"),
            )
            if callback_fails:
                with pytest.raises(RuntimeError, match="callback failed"):
                    await adapter.continue_conversation("agent-id", activity, callback)
            else:
                await adapter.continue_conversation("agent-id", activity, callback)

            assert requests == [
                ("/api/usertoken/GetToken", "Bearer connector-token"),
                (
                    "/v3/conversations/conversation-id/activities",
                    "Bearer connector-token",
                ),
            ]
            assert len(clients) == 2
            assert all(client._client.closed for client in clients)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("redirect_client", ["connector", "token"])
    async def test_adapter_policy_blocks_redirects_and_cleans_up_proactive_clients(
        self, connections, redirect_client
    ):
        requests = []
        clients = []
        target = None

        async def handler(request):
            await request.read()
            requests.append(request.path)
            if request.path == "/redirect-target":
                return web.json_response({"id": "unexpected", "token": "unexpected"})
            if redirect_client == "token" or request.path != "/api/usertoken/GetToken":
                raise web.HTTPTemporaryRedirect(location=target)
            return web.json_response({"token": "user-token"})

        async def callback(context):
            connector = context.services.get(ConnectorClientBase)
            tokens = context.services.get(UserTokenClientBase)
            clients.extend([connector, tokens])
            await tokens.get_user_token("user-id", "oauth", "msteams")
            await context.send_activity("must not reach redirect target")

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        async with TestServer(app, host="127.0.0.1") as server:
            target = str(server.make_url("/redirect-target").with_host("localhost"))
            endpoint = str(server.make_url("/"))
            adapter = HttpAdapterBase(
                connection_manager=connections,
                channel_service_client_factory_options={
                    "token_service_endpoint": endpoint
                },
                host_validator=self._validator(),
            )
            adapter.on_turn_error = None
            activity = Activity(
                type="event",
                channel_id="msteams",
                service_url=endpoint,
                conversation={"id": "conversation-id"},
                from_property=ChannelAccount(id="user-id"),
                recipient=ChannelAccount(id="agent-id"),
            )
            with pytest.raises(_SSRFError, match="URL is not allowed"):
                await adapter.continue_conversation("agent-id", activity, callback)

            expected = ["/api/usertoken/GetToken"]
            if redirect_client == "connector":
                expected.append("/v3/conversations/conversation-id/activities")
            assert requests == expected
            assert len(clients) == 2
            assert all(client._client.closed for client in clients)
