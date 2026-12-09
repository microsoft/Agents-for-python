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

logger = logging.getLogger(__name__)


class RestChannelServiceClientFactory(ChannelServiceClientFactoryBase):
    _ANONYMOUS_TOKEN_PROVIDER = AnonymousTokenProvider()

    def __init__(
        self,
        connection_manager: Connections,
        token_service_endpoint=AuthenticationConstants.AGENTS_SDK_OAUTH_URL,
        token_service_audience=AuthenticationConstants.AGENTS_SDK_SCOPE,
        *,
        validator: OutboundHostValidator | None = None,
    ) -> None:
        self._connection_manager = connection_manager
        self._token_service_endpoint = token_service_endpoint
        self._token_service_audience = token_service_audience
        self._validator = validator or OutboundHostValidator(enabled=False)

    async def _get_agentic_token(self, context: TurnContext, service_url: str) -> str:
        logger.info(
            "Creating connector client for agentic request to service_url: %s",
            service_url,
        )

        if not context.identity:
            raise ValueError("context.identity is required for agentic activities")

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

    async def create_connector_client(
        self,
        context: TurnContext | None,
        claims_identity: ClaimsIdentity,
        service_url: str,
        audience: str,
        scopes: list[str] | None = None,
        use_anonymous: bool = False,
    ) -> ConnectorClientBase:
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
                    client=self._validator.client,
                )

            return TeamsConnectorClient(
                endpoint=service_url,
                token=token,
                session=self._validator.client,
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
                    session=self._validator.client,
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
                session=self._validator.client,
            )
