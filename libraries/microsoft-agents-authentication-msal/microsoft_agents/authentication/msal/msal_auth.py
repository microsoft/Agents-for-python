# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

from __future__ import annotations

import re
import asyncio
import logging
import time
import jwt
import warnings

from urllib.parse import urlparse, ParseResult as URI
from msal import (
    ConfidentialClientApplication,
    ManagedIdentityClient,
    UserAssignedManagedIdentity,
    SystemAssignedManagedIdentity,
    TokenCache,
)

from azure.core.credentials import AccessToken
from azure.core.credentials_async import AsyncTokenCredential

from requests import Session

from microsoft_agents.activity.config import Configuration
from microsoft_agents.activity._utils import _DeferredString

from microsoft_agents.hosting.core import (
    AuthTypes,
    AccessTokenProviderBase,
    AgentAuthConfiguration,
)
from microsoft_agents.hosting.core.authorization.telemetry import spans
from .connection_settings import MsalConnectionSettings
from .errors import authentication_errors

logger = logging.getLogger(__name__)


async def _async_acquire_token_for_client(msal_auth_client, *args, **kwargs):
    """MSAL in Python does not support async, so we use asyncio.to_thread to run it in
    a separate thread and avoid blocking the event loop
    """
    return await asyncio.to_thread(
        lambda: msal_auth_client.acquire_token_for_client(*args, **kwargs)
    )


class MsalAuth(AccessTokenProviderBase):

    def __init__(
        self,
        msal_configuration: (
            Configuration | MsalConnectionSettings | AgentAuthConfiguration
        ),
    ):
        """Create an MSAL token provider for one connection.

        :param msal_configuration: MsalConnectionSettings, or a Configuration
            containing one connection's settings. For a dictionary, use
            ``MsalConnectionSettings.from_config(your_settings)`` first.
            Do not pass the whole application's configuration. Legacy
            AgentAuthConfiguration is still accepted but is deprecated.
            Existing settings objects are reused; do not change their nested
            lists or dictionaries after creating the provider.
        :type msal_configuration: Configuration | MsalConnectionSettings | AgentAuthConfiguration
        """
        config = msal_configuration
        if isinstance(config, MsalConnectionSettings):
            self._deprecated_config = None
            _msal_configuration = config
        elif isinstance(config, Configuration):
            self._deprecated_config = None
            _msal_configuration = MsalConnectionSettings.from_config(config)
        else:
            warnings.warn(
                "AgentAuthConfiguration is deprecated and will be removed in future versions. "
                "Please pass a config of type Mapping instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            self._deprecated_config = config
            _msal_configuration = MsalConnectionSettings._from_agent_auth_config(config)

        self._msal_configuration = _msal_configuration
        self._msal_auth_client_map: dict[
            str, ConfidentialClientApplication | ManagedIdentityClient
        ] = {}

        # TokenCache is thread-safe and async-safe per MSAL documentation
        self._token_cache = TokenCache()
        logger.debug("Initializing MsalAuth provider.")

    @property
    def configuration(self) -> AgentAuthConfiguration:
        """Return the deprecated AgentAuthConfiguration compatibility view.

        Use :attr:`config` to read the MsalConnectionSettings instead.

        :return: The legacy authentication configuration.
        :rtype: AgentAuthConfiguration
        """
        warnings.warn(
            "Accessing the deprecated configuration. This will be removed in future versions.",
            DeprecationWarning,
            stacklevel=2,
        )
        if self._deprecated_config is None:
            self._deprecated_config = self._msal_configuration._to_agent_auth_config()
        return self._deprecated_config

    @property
    def config(self) -> MsalConnectionSettings:
        """Return the MSAL settings this provider uses.

        This is not a copy. Do not change lists or dictionaries inside it after
        creating the provider.

        :return: The MSAL connection settings.
        :rtype: MsalConnectionSettings
        """
        return self._msal_configuration

    async def get_access_token(
        self, resource_url: str, scopes: list[str], force_refresh: bool = False
    ) -> str:
        """Gets an access token for the specified resource URL and scopes.

        :param resource_url: The resource URL for which to acquire the access token.
        :param scopes: The scopes for which the access token is requested.
        :param force_refresh: Whether to force a refresh of the access token.
        :return: The acquired access token as a string.
        :rtype: str
        :raises ValueError: If the resource URL is invalid, token acquisition fails,
            or the token expiration is missing or invalid.
        """
        access_token = await self._get_access_token(resource_url, scopes, force_refresh)
        return access_token.token

    def get_token_credential(self) -> AsyncTokenCredential:
        """Gets the token credential for the access token provider.

        :return: The token credential.
        :rtype: AsyncTokenCredential
        """
        from .msal_token_credential import MsalTokenCredential

        return MsalTokenCredential(self._msal_configuration, provider=self)

    async def _get_access_token(
        self, resource_url: str, scopes: list[str], force_refresh: bool = False
    ) -> AccessToken:
        """Internal method to get an access token for the specified resource URL and scopes.

        :param resource_url: The resource URL for which to acquire the access token.
        :param scopes: The scopes for which the access token is requested.
        :param force_refresh: Whether to force a refresh of the access token.
        :return: The acquired access token as an AccessToken object.
        :rtype: AccessToken
        :raises ValueError: If the resource URL is invalid, token acquisition fails,
            or the token expiration is missing or invalid.
        """
        with spans.GetAccessToken(
            scopes,
            self._msal_configuration.auth_type,
        ):
            logger.debug(
                f"Requesting access token for resource: {resource_url}, scopes: {scopes}"
            )
            valid_uri, instance_uri = self._uri_validator(resource_url)
            if not valid_uri:
                raise ValueError(str(authentication_errors.InvalidInstanceUrl))
            assert instance_uri is not None  # for mypy

            local_scopes = self._resolve_scopes_list(instance_uri, scopes)
            msal_auth_client = self._get_client()

            if isinstance(msal_auth_client, ManagedIdentityClient):
                logger.info("Acquiring token using Managed Identity Client.")
                auth_result_payload = await _async_acquire_token_for_client(
                    msal_auth_client, resource=resource_url
                )
            elif isinstance(msal_auth_client, ConfidentialClientApplication):
                logger.info("Acquiring token using Confidential Client Application.")
                auth_result_payload = await _async_acquire_token_for_client(
                    msal_auth_client, scopes=local_scopes
                )
            else:
                auth_result_payload = {}

            res = (
                auth_result_payload.get("access_token") if auth_result_payload else None
            )
            if not res:
                logger.error(
                    "Failed to acquire token for resource %s", auth_result_payload
                )
                raise ValueError(
                    authentication_errors.FailedToAcquireToken.format(
                        str(auth_result_payload)
                    )
                )

            expires_on = auth_result_payload.get("expires_on")
            if expires_on is not None:
                return AccessToken(res, int(expires_on))

            expires_in = auth_result_payload.get("expires_in")
            if expires_in is None:
                raise ValueError("Token response does not include an expiration.")

            return AccessToken(res, int(time.time()) + int(expires_in))

    async def acquire_token_on_behalf_of(
        self, scopes: list[str], user_assertion: str
    ) -> str:
        """
        Acquire a token on behalf of a user.
        :param scopes: The scopes for which to get the token.
        :param user_assertion: The user assertion token.
        :return: The access token as a string.
        :raises ValueError: If the provider response has no access token.
        :raises NotImplementedError: If the authentication type does not support OBO.
        """
        with spans.AcquireTokenOnBehalfOf(scopes):
            msal_auth_client = self._get_client()
            if isinstance(msal_auth_client, ManagedIdentityClient):
                logger.error(
                    "Attempted on-behalf-of flow with Managed Identity authentication."
                )
                raise NotImplementedError(
                    str(authentication_errors.OnBehalfOfFlowNotSupportedManagedIdentity)
                )
            elif isinstance(msal_auth_client, ConfidentialClientApplication):
                # TODO: Handling token error / acquisition failed

                # MSAL in Python does not support async, so we use asyncio.to_thread to run it in
                # a separate thread and avoid blocking the event loop
                token = await asyncio.to_thread(
                    lambda: msal_auth_client.acquire_token_on_behalf_of(
                        scopes=scopes, user_assertion=user_assertion
                    )
                )

                if "access_token" not in token:
                    logger.error(f"Failed to acquire token on behalf of user.")
                    raise ValueError(
                        authentication_errors.FailedToAcquireToken.format(str(token))
                    )

                return token["access_token"]

            logger.error(
                f"On-behalf-of flow is not supported with the current authentication type: {msal_auth_client.__class__.__name__}"
            )
            raise NotImplementedError(
                authentication_errors.OnBehalfOfFlowNotSupportedAuthType.format(
                    msal_auth_client.__class__.__name__
                )
            )

    @staticmethod
    def _resolve_authority(
        config: MsalConnectionSettings, tenant_id: str | None = None
    ) -> str:
        tenant_id = MsalAuth._resolve_tenant_id(config, tenant_id)
        if not tenant_id:
            return (
                config.authority
                or f"https://login.microsoftonline.com/{config.tenant_id}"
            )

        if config.authority:
            return re.sub(
                r"/(?:common|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?=/|$)",
                f"/{tenant_id}",
                config.authority,
            )

        return f"https://login.microsoftonline.com/{tenant_id}"

    @staticmethod
    def _resolve_azure_region(config: MsalConnectionSettings) -> str | None:
        """Resolves the Azure regional token service (ESTS-R) to use, if configured.

        :param config: The bound MSAL connection settings.
        :type config: :class:`microsoft_agents.authentication.msal.MsalConnectionSettings`
        :return: The resolved Azure region or None if not configured.
        :rtype: str | None

        Returns the configured region only when it is populated and non-whitespace,
        otherwise None so that MSAL falls back to the global token service.
        """
        azure_region = config.azure_region
        if azure_region and azure_region.strip():
            return azure_region
        return None

    @staticmethod
    def _resolve_idpm_resource(config: MsalConnectionSettings) -> str:
        """Resolves the resource URL for Identity Proxy Manager (IDPM) token acquisition.

        When no resource is configured, defaults to the AzureAdTokenExchange resource.
        Otherwise the configured value must be a valid absolute URI.
        """
        idpm_resource = config.idpm_resource
        if not idpm_resource:
            return "api://AzureAdTokenExchange/.default"

        valid_uri, _ = MsalAuth._uri_validator(idpm_resource)
        if not valid_uri:
            raise ValueError("IDPM_RESOURCE must be a valid absolute URI")

        return idpm_resource

    @staticmethod
    def _resolve_tenant_id(
        config: MsalConnectionSettings, tenant_id: str | None = None
    ) -> str:

        if not config.tenant_id:
            if tenant_id:
                return tenant_id
            raise ValueError("TENANT_ID is not set in the configuration.")

        if tenant_id or config.tenant_id.lower() == "common":
            return tenant_id

        return config.tenant_id

    def _create_client_application(
        self, tenant_id: str | None = None
    ) -> ConfidentialClientApplication | ManagedIdentityClient:

        if self._msal_configuration.auth_type in (
            AuthTypes.user_managed_identity,
            AuthTypes.identity_proxy_manager,
        ):
            return ManagedIdentityClient(
                UserAssignedManagedIdentity(
                    client_id=self._msal_configuration.client_id
                ),
                http_client=Session(),
            )

        elif self._msal_configuration.auth_type == AuthTypes.system_managed_identity:
            return ManagedIdentityClient(
                SystemAssignedManagedIdentity(),
                http_client=Session(),
            )
        else:
            authority = MsalAuth._resolve_authority(self._msal_configuration, tenant_id)
            client_credential = None

            if self._msal_configuration.auth_type == AuthTypes.client_secret:
                client_credential = self._msal_configuration.client_secret
            elif self._msal_configuration.auth_type == AuthTypes.certificate:
                client_credential = {
                    "private_key_pfx_path": self._msal_configuration.cert_pfx_file,
                }
                if self._msal_configuration.send_x5c:
                    client_credential["public_certificate"] = True
            elif self._msal_configuration.auth_type == AuthTypes.federated_credentials:
                mi_client = ManagedIdentityClient(
                    UserAssignedManagedIdentity(
                        client_id=self._msal_configuration.federated_client_id
                    ),
                    http_client=Session(),
                )

                def get_assertion() -> str:
                    result = mi_client.acquire_token_for_client(
                        resource="api://AzureADTokenExchange"
                    )
                    if "access_token" not in result:
                        logger.error(
                            f"Failed to acquire token for federated credentials: {result}"
                        )
                        raise ValueError(
                            authentication_errors.FailedToAcquireToken.format(
                                str(result)
                            )
                        )
                    return result["access_token"]

                client_credential = {"client_assertion": get_assertion}
            elif self._msal_configuration.auth_type == AuthTypes.workload_identity:
                if not self._msal_configuration.federated_token_file:
                    raise ValueError(
                        "FEDERATED_TOKEN_FILE must be set in configuration."
                    )

                federated_token_file = self._msal_configuration.federated_token_file

                def get_assertion() -> str:
                    with open(federated_token_file, encoding="utf-8") as f:
                        return f.read().strip()

                client_credential = {"client_assertion": get_assertion}
            else:
                logger.error(
                    f"Unsupported authentication type: {self._msal_configuration.auth_type}"
                )
                raise NotImplementedError(
                    str(authentication_errors.AuthenticationTypeNotSupported)
                )

            return ConfidentialClientApplication(
                client_id=self._msal_configuration.client_id,
                authority=authority,
                client_credential=client_credential,
                azure_region=MsalAuth._resolve_azure_region(self._msal_configuration),
            )

    def _client_rep(
        self, tenant_id: str | None = None, instance_id: str | None = None
    ) -> str:
        # Create a unique representation for the client based on tenant_id and instance_id
        # instance_id None is for when no agentic instance is associated with the request.
        tenant_id = tenant_id or self._msal_configuration.tenant_id
        return f"tenant:{tenant_id}.instance:{instance_id}"

    def _get_client(
        self, tenant_id: str | None = None, instance_id: str | None = None
    ) -> ConfidentialClientApplication | ManagedIdentityClient:
        rep = self._client_rep(tenant_id, instance_id)
        if rep in self._msal_auth_client_map:
            return self._msal_auth_client_map[rep]
        else:
            client = self._create_client_application(tenant_id)
            self._msal_auth_client_map[rep] = client
            return client

    @staticmethod
    def _uri_validator(url_str: str) -> tuple[bool, URI | None]:
        try:
            result = urlparse(url_str)
            return all([result.scheme, result.netloc]), result
        except AttributeError:
            logger.error(f"URI parsing error for {url_str}")
            return False, None

    def _resolve_scopes_list(self, instance_url: URI, scopes=None) -> list[str]:
        if scopes:
            return scopes

        temp_list: list[str] = []
        lst = self._msal_configuration.scopes or []
        for scope in lst:
            scope_placeholder = scope
            if "{instance}" in scope_placeholder.lower():
                scope_placeholder = scope_placeholder.replace(
                    "{instance}", f"{instance_url.scheme}://{instance_url.hostname}"
                )
            temp_list.append(scope_placeholder)
        logger.debug(f"Resolved scopes: {temp_list}")
        return temp_list

    # the call to MSAL is blocking, but in the future we want to create an asyncio task
    # to avoid this
    async def get_agentic_application_token(
        self, tenant_id: str, agent_app_instance_id: str
    ) -> str | None:
        """Gets the agentic application token for the given agent application instance ID.

        :param agent_app_instance_id: The agent application instance ID.
        :type agent_app_instance_id: str
        :return: The agentic application token, or None if not found.
        :rtype: str | None
        """

        if not agent_app_instance_id:
            raise ValueError(
                str(authentication_errors.AgentApplicationInstanceIdRequired)
            )

        logger.info(
            "Attempting to get agentic application token from agent_app_instance_id %s",
            agent_app_instance_id,
        )
        msal_auth_client = self._get_client(tenant_id, agent_app_instance_id)

        if isinstance(msal_auth_client, ConfidentialClientApplication):

            # https://github.dev/AzureAD/microsoft-authentication-library-for-dotnet
            auth_result_payload = await _async_acquire_token_for_client(
                msal_auth_client,
                ["api://AzureAdTokenExchange/.default"],
                data={"fmi_path": agent_app_instance_id},
            )

            if auth_result_payload:
                return auth_result_payload.get("access_token")

            return None

        if (
            self._msal_configuration.auth_type == AuthTypes.identity_proxy_manager
            and isinstance(msal_auth_client, ManagedIdentityClient)
        ):
            resource = MsalAuth._resolve_idpm_resource(self._msal_configuration)
            logger.info(
                "Acquiring agentic application token using Identity Proxy Manager for resource %s",
                resource,
            )
            auth_result_payload = await _async_acquire_token_for_client(
                msal_auth_client, resource=resource
            )

            if auth_result_payload:
                return auth_result_payload.get("access_token")

            return None

        raise RuntimeError(
            "Agentic token acquisition supports ConfidentialClientApplication, or ManagedIdentityClient when AUTH_TYPE is AuthTypes.identity_proxy_manager."
        )

    async def get_agentic_instance_token(
        self, tenant_id: str, agent_app_instance_id: str
    ) -> tuple[str, str]:
        """Gets the agentic instance token for the given agent application instance ID.

        :param agent_app_instance_id: The agent application instance ID.
        :type agent_app_instance_id: str
        :return: A tuple containing the agentic instance token and the agent application token.
        :rtype: tuple[str, str]
        :raises ValueError: If the instance ID is missing or the instance-token
            response contains no access token.
        :raises Exception: If the application token or instance-token result is absent.
        """
        if not agent_app_instance_id:
            raise ValueError(
                str(authentication_errors.AgentApplicationInstanceIdRequired)
            )

        with spans.GetAgenticInstanceToken(agent_app_instance_id):

            logger.info(
                "Attempting to get agentic instance token from agent_app_instance_id %s",
                agent_app_instance_id,
            )
            agent_token_result = await self.get_agentic_application_token(
                tenant_id, agent_app_instance_id
            )

            if not agent_token_result:
                logger.error(
                    "Failed to acquire agentic instance token or agent token for agent_app_instance_id %s",
                    agent_app_instance_id,
                )
                raise Exception(
                    authentication_errors.FailedToAcquireAgenticInstanceToken.format(
                        agent_app_instance_id
                    )
                )

            authority = MsalAuth._resolve_authority(self._msal_configuration, tenant_id)

            instance_app = ConfidentialClientApplication(
                client_id=agent_app_instance_id,
                authority=authority,
                client_credential={"client_assertion": agent_token_result},
                azure_region=MsalAuth._resolve_azure_region(self._msal_configuration),
                # token_cache=self._token_cache,
            )

            agentic_instance_token = await _async_acquire_token_for_client(
                instance_app, ["api://AzureAdTokenExchange/.default"]
            )

            if not agentic_instance_token:
                logger.error(
                    "Failed to acquire agentic instance token or agent token for agent_app_instance_id %s",
                    agent_app_instance_id,
                )
                raise Exception(
                    authentication_errors.FailedToAcquireAgenticInstanceToken.format(
                        agent_app_instance_id
                    )
                )

            # future scenario where we don't know the blueprint id upfront

            token = agentic_instance_token.get("access_token")
            if not token:
                logger.error(
                    "Failed to acquire agentic instance token, %s",
                    agentic_instance_token,
                )
                raise ValueError(
                    authentication_errors.FailedToAcquireToken.format(
                        str(agentic_instance_token)
                    )
                )

            logger.debug(
                "Agentic blueprint id: %s",
                _DeferredString(
                    lambda: jwt.decode(token, options={"verify_signature": False}).get(
                        "xms_par_app_azp"
                    )
                ),
            )

            return agentic_instance_token["access_token"], agent_token_result

    async def get_agentic_user_token(
        self,
        tenant_id: str,
        agent_app_instance_id: str,
        agentic_user_id: str,
        scopes: list[str],
    ) -> str | None:
        """Gets the agentic user token for the given agent application instance ID and agentic user Id and the scopes.

        :param agent_app_instance_id: The agent application instance ID.
        :type agent_app_instance_id: str
        :param agentic_user_id: The agentic user ID.
        :type agentic_user_id: str
        :param scopes: The scopes to request for the token.
        :type scopes: list[str]
        :return: The agentic user token, or None if not found.
        :rtype: str | None
        :raises ValueError: If the agent application instance ID or user ID is missing.
        :raises Exception: If the prerequisite instance or application token is absent.
        """
        if not agent_app_instance_id or not agentic_user_id:
            raise ValueError(
                str(authentication_errors.AgentApplicationInstanceIdAndUserIdRequired)
            )

        with spans.GetAgenticUserToken(agent_app_instance_id, agentic_user_id, scopes):

            logger.info(
                "Attempting to get agentic user token from agent_app_instance_id %s and agentic_user_id %s",
                agent_app_instance_id,
                agentic_user_id,
            )
            instance_token, agent_token = await self.get_agentic_instance_token(
                tenant_id, agent_app_instance_id
            )

            if not instance_token or not agent_token:
                logger.error(
                    "Failed to acquire instance token or agent token for agent_app_instance_id %s and agentic_user_id %s",
                    agent_app_instance_id,
                    agentic_user_id,
                )
                raise Exception(
                    authentication_errors.FailedToAcquireInstanceOrAgentToken.format(
                        agent_app_instance_id, agentic_user_id
                    )
                )

            authority = MsalAuth._resolve_authority(self._msal_configuration, tenant_id)

            instance_app = ConfidentialClientApplication(
                client_id=agent_app_instance_id,
                authority=authority,
                client_credential={"client_assertion": agent_token},
                azure_region=MsalAuth._resolve_azure_region(self._msal_configuration),
                # token_cache=self._token_cache,
            )

            logger.info(
                "Acquiring agentic user token for agent_app_instance_id %s and agentic_user_id %s",
                agent_app_instance_id,
                agentic_user_id,
            )
            # MSAL in Python does not support async, so we use asyncio.to_thread to run it in
            # a separate thread and avoid blocking the event loop
            auth_result_payload = await _async_acquire_token_for_client(
                instance_app,
                scopes,
                data={
                    "user_id": agentic_user_id,
                    "user_federated_identity_credential": instance_token,
                    "grant_type": "user_fic",
                },
            )

            if not auth_result_payload:
                logger.error(
                    "Failed to acquire agentic user token for agent_app_instance_id %s and agentic_user_id %s, %s",
                    agent_app_instance_id,
                    agentic_user_id,
                    auth_result_payload,
                )
                return None

            access_token = auth_result_payload.get("access_token")
            if not access_token:
                logger.error(
                    "Failed to acquire agentic user token for agent_app_instance_id %s and agentic_user_id %s, %s",
                    agent_app_instance_id,
                    agentic_user_id,
                    auth_result_payload,
                )
                return None

            logger.info("Acquired agentic user token response.")
            return access_token
