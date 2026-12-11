# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import logging

from aiohttp import ClientSession

from microsoft_agents.activity import RoleTypes
from microsoft_agents.hosting.core.authorization import (
    AuthenticationConstants,
    AnonymousTokenProvider,
    ClaimsIdentity,
    Connections,
)
from microsoft_agents.hosting.core.authorization import AccessTokenProviderBase
from microsoft_agents.hosting.core.connector import ConnectorClientBase
from microsoft_agents.hosting.core.connector.client import UserTokenClient
from microsoft_agents.hosting.core.connector.teams import TeamsConnectorClient
from microsoft_agents.hosting.core.connector.mcs import MCSConnectorClient
from microsoft_agents.hosting.core.telemetry.adapter import spans

from .channel_service_client_factory_base import ChannelServiceClientFactoryBase
from .security import OutboundHostValidator
from .turn_context import TurnContext
from .connector.client._factory import _ClientSessionFactory

logger = logging.getLogger(__name__)


class RestChannelServiceClientFactory(ChannelServiceClientFactoryBase):
    """Create authenticated REST clients with optional outbound host validation."""

    _ANONYMOUS_TOKEN_PROVIDER = AnonymousTokenProvider()

    def __init__(
        self,
        connection_manager: Connections,
        token_service_endpoint=AuthenticationConstants.AGENTS_SDK_OAUTH_URL,
        token_service_audience=AuthenticationConstants.AGENTS_SDK_SCOPE,
        *,
        validator: OutboundHostValidator | None = None,
    ) -> None:
        """
        Configure connector and user-token client construction.

        :param connection_manager: Resolves token providers for outbound requests.
        :param token_service_endpoint: Base URL for user-token service requests.
        :param token_service_audience: OAuth audience for the user-token service.
        :param validator: Optional validator used to create HTTP sessions for both
            connector and user-token clients. None creates ordinary sessions;
            restrictions are enforced only when the validator is enabled.
        """
        self._connection_manager = connection_manager
        self._token_service_endpoint = token_service_endpoint
        self._token_service_audience = token_service_audience
        self._validator = validator

    async def _get_agentic_token(self, context: TurnContext, service_url: str) -> str:
        """
        Acquire an instance or user token for an agentic request.

        :param context: Turn containing the agentic identity and activity.
        :param service_url: Destination used to select the token provider.
        :return: An access token for the agentic request.
        :raises ValueError: If the identity, required agentic fields, or token is missing.
        :raises PermissionError: If the identity permits anonymous access.
        """
        logger.info(
            "Creating connector client for agentic request to service_url: %s",
            service_url,
        )

        if not context.identity:
            raise ValueError("context.identity is required for agentic activities")
        if context.identity.allow_anonymous:
            raise PermissionError("Authenticated identity required")

        connection = self._connection_manager.get_token_provider(
            context.identity, service_url
        )

        alt_blueprint_id = connection.config.alternate_blueprint_connection_name

        if alt_blueprint_id:
            logger.debug(
                "Using alternative blueprint ID for agentic token retrieval: %s",
                alt_blueprint_id,
            )
            connection = self._connection_manager.get_connection(alt_blueprint_id)

        agent_instance_id = context.activity.get_agentic_instance_id()
        if not agent_instance_id:
            raise ValueError("Agent instance ID is required for agentic identity role")

        tenant_id = context.activity.get_agentic_tenant_id()
        if not tenant_id:
            raise ValueError("Agentic tenant ID is required for agentic activities")

        if context.activity.recipient.role == RoleTypes.agentic_identity:
            token, _ = await connection.get_agentic_instance_token(
                tenant_id, agent_instance_id
            )
        else:
            agentic_user = context.activity.get_agentic_user()
            if not agentic_user:
                raise ValueError("Agentic user is required for agentic user role")
            token = await connection.get_agentic_user_token(
                tenant_id,
                agent_instance_id,
                agentic_user,
                [AuthenticationConstants.APX_PRODUCTION_SCOPE],
            )

        if not token:
            raise ValueError("Failed to obtain token for agentic activity")
        return token

    def _get_session_factory(self) -> _ClientSessionFactory | None:
        """Return the configured validator's session factory, or None."""
        return self._validator.client if self._validator else None

    async def create_connector_client(
        self,
        context: TurnContext | None,
        claims_identity: ClaimsIdentity,
        service_url: str,
        audience: str,
        scopes: list[str] | None = None,
        use_anonymous: bool = False,
    ) -> ConnectorClientBase:
        """
        Acquire credentials and construct a connector for the target channel.

        :param context: Optional turn context used for agentic auth and MCS routing.
        :param claims_identity: Identity used to select credentials and token scope.
        :param service_url: Target connector endpoint.
        :param audience: OAuth audience for the connector token.
        :param scopes: Optional scopes overriding those on the identity.
        :param use_anonymous: Whether to use the anonymous token provider.
        :return: An MCS or Teams connector client. The caller must close it.
        :raises TypeError: If the service URL or audience is missing.
        """
        if not service_url:
            raise TypeError(
                "RestChannelServiceClientFactory.create_connector_client: service_url can't be None or Empty"
            )
        if not audience:
            raise TypeError(
                "RestChannelServiceClientFactory.create_connector_client: audience can't be None or Empty"
            )

        is_agentic_request = context.activity.is_agentic_request() if context else False

        with spans.AdapterCreateConnectorClient(
            service_url=service_url,
            scopes=scopes,
            is_agentic_request=is_agentic_request,
        ):

            if context and is_agentic_request:
                token = await self._get_agentic_token(context, service_url)
            else:
                token_provider: AccessTokenProviderBase = (
                    self._connection_manager.get_token_provider(
                        claims_identity, service_url
                    )
                    if not use_anonymous
                    else self._ANONYMOUS_TOKEN_PROVIDER
                )

                token = await token_provider.get_access_token(
                    audience, scopes or claims_identity.get_token_scope()
                )

            # Check if this is a connector request (e.g., from Copilot Studio)
            if (
                context
                and context.activity.recipient
                and context.activity.recipient.role == RoleTypes.connector_user
            ):
                return MCSConnectorClient(
                    endpoint=service_url,
                    client=self._get_session_factory(),
                )

            return TeamsConnectorClient(
                endpoint=service_url,
                token=token,
                session=self._get_session_factory(),
            )

    async def create_user_token_client(
        self,
        context: TurnContext,
        claims_identity: ClaimsIdentity,
        use_anonymous: bool = False,
    ) -> UserTokenClient:
        """Create a UserTokenClient for the given context and claims identity.

        :param context: The TurnContext for the current turn of conversation.
        :param claims_identity: The ClaimsIdentity of the user.
        :param use_anonymous: Whether to use an anonymous token provider.
        """

        scopes = claims_identity.get_token_scope()

        with spans.AdapterCreateUserTokenClient(
            token_service_endpoint=self._token_service_endpoint,
            scopes=scopes,
        ):

            if use_anonymous:
                return UserTokenClient(
                    app_id=claims_identity.get_app_id(),
                    endpoint=self._token_service_endpoint,
                    token="",
                    session=self._get_session_factory(),
                )

            if context.activity.is_agentic_request():
                token = await self._get_agentic_token(
                    context, self._token_service_endpoint
                )
            else:
                token_provider = self._connection_manager.get_token_provider(
                    claims_identity, self._token_service_endpoint
                )

                token = await token_provider.get_access_token(
                    self._token_service_audience, scopes
                )

            if not token:
                logger.error("Failed to obtain token for user token client")
                raise ValueError("Failed to obtain token for user token client")

            return UserTokenClient(
                app_id=claims_identity.get_app_id(),
                endpoint=self._token_service_endpoint,
                token=token,
                session=self._get_session_factory(),
            )
