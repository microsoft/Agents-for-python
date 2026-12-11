import pytest
from msal import ManagedIdentityClient, ConfidentialClientApplication

from microsoft_agents.authentication.msal import MsalAuth, MsalConnectionSettings
from microsoft_agents.hosting.core import Connections
from microsoft_agents.hosting.core.authorization import (
    AgentAuthConfiguration,
    AuthTypes,
)

from tests._common.testing_objects import MockMsalAuth


class TestMsalAuth:
    """
    Test suite for testing MsalAuth functionality
    """

    @pytest.mark.asyncio
    async def test_get_access_token_managed_identity(self, mocker):
        mock_auth = MockMsalAuth(mocker, ManagedIdentityClient)
        token = await mock_auth.get_access_token(
            "https://test.api.botframework.com", scopes=["test-scope"]
        )

        assert token == "token"
        mock_auth.mock_client.acquire_token_for_client.assert_called_with(
            resource="https://test.api.botframework.com"
        )

    @pytest.mark.asyncio
    async def test_get_access_token_confidential(self, mocker):
        mock_auth = MockMsalAuth(mocker, ConfidentialClientApplication)
        token = await mock_auth.get_access_token(
            "https://test.api.botframework.com", scopes=["test-scope"]
        )

        assert token == "token"
        mock_auth.mock_client.acquire_token_for_client.assert_called_with(
            scopes=["test-scope"]
        )

    @pytest.mark.asyncio
    async def test_get_access_token_converts_expires_in_to_expires_on(self, mocker):
        mock_auth = MockMsalAuth(
            mocker,
            ConfidentialClientApplication,
            {
                "access_token": "token",
                "expires_in": 3600,
            },
        )
        mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.time.time",
            return_value=1000,
        )

        token = await mock_auth._get_access_token(
            "https://test.api.botframework.com",
            scopes=["test-scope"],
        )

        assert token.token == "token"
        assert token.expires_on == 4600

    @pytest.mark.asyncio
    async def test_acquire_token_on_behalf_of_managed_identity(self, mocker):
        mock_auth = MockMsalAuth(mocker, ManagedIdentityClient)

        try:
            await mock_auth.acquire_token_on_behalf_of(
                scopes=["test-scope"], user_assertion="test-assertion"
            )
        except NotImplementedError:
            assert True
        else:
            assert False

    @pytest.mark.asyncio
    async def test_acquire_token_on_behalf_of_confidential(self, mocker):
        mock_auth = MockMsalAuth(mocker, ConfidentialClientApplication)

        token = await mock_auth.acquire_token_on_behalf_of(
            scopes=["test-scope"], user_assertion="test-assertion"
        )

        assert token == "token"
        mock_auth.mock_client.acquire_token_on_behalf_of.assert_called_with(
            scopes=["test-scope"], user_assertion="test-assertion"
        )


class TestMsalAuthTokenAcquisitionFailures:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "client_type", [ManagedIdentityClient, ConfidentialClientApplication]
    )
    @pytest.mark.parametrize(
        "response", [None, {}, {"error": "invalid_client"}, {"access_token": ""}]
    )
    async def test_get_access_token_rejects_missing_token(
        self, mocker, client_type, response
    ):
        """Missing provider tokens raise ValueError for both MSAL client types."""
        auth = MockMsalAuth(mocker, client_type, response)

        with pytest.raises(ValueError):
            await auth.get_access_token("https://example.com", ["scope"])

    @pytest.mark.asyncio
    async def test_get_access_token_rejects_missing_expiration(self, mocker):
        """A token lacking both expiration fields is an acquisition failure."""
        auth = MockMsalAuth(
            mocker, ConfidentialClientApplication, {"access_token": "token"}
        )

        with pytest.raises(ValueError, match="does not include an expiration"):
            await auth.get_access_token("https://example.com", ["scope"])

    @pytest.mark.asyncio
    async def test_get_access_token_preserves_invalid_resource_error(self, mocker):
        """Reject malformed resource URLs with ValueError before invoking MSAL."""
        auth = MockMsalAuth(mocker, ConfidentialClientApplication)

        with pytest.raises(ValueError):
            await auth.get_access_token("not-a-url", ["scope"])

        auth.mock_client.acquire_token_for_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_on_behalf_of_rejects_failed_acquisition(self, mocker):
        """An MSAL error response in the OBO flow raises ValueError."""
        auth = MockMsalAuth(mocker, ConfidentialClientApplication)
        auth.mock_client.acquire_token_on_behalf_of.return_value = {
            "error": "invalid_grant"
        }

        with pytest.raises(ValueError):
            await auth.acquire_token_on_behalf_of(["scope"], "assertion")

    @pytest.fixture
    def agentic_auth(self, mocker):
        auth = MockMsalAuth(mocker, ConfidentialClientApplication)
        mocker.patch.object(
            auth,
            "get_agentic_application_token",
            new=mocker.AsyncMock(return_value="application-token"),
        )
        instance_client = mocker.Mock(spec=ConfidentialClientApplication)
        constructor = mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.ConfidentialClientApplication",
            return_value=instance_client,
        )
        return auth, instance_client, constructor

    @pytest.mark.asyncio
    @pytest.mark.parametrize("application_token", [None, ""])
    async def test_instance_token_requires_application_token(
        self, agentic_auth, application_token
    ):
        """Stop the instance exchange when its prerequisite token is absent."""
        auth, _, constructor = agentic_auth
        auth.get_agentic_application_token.return_value = application_token

        with pytest.raises(Exception) as exc_info:
            await auth.get_agentic_instance_token("tenant", "instance")

        assert type(exc_info.value) is Exception
        constructor.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (None, Exception),
            ({}, Exception),
            ({"error": "invalid_client"}, ValueError),
            ({"access_token": ""}, ValueError),
        ],
    )
    async def test_instance_token_rejects_failed_acquisition(
        self, agentic_auth, response, error
    ):
        """Preserve distinct errors for absent results versus tokenless responses."""
        auth, instance_client, _ = agentic_auth
        instance_client.acquire_token_for_client.return_value = response

        with pytest.raises(error) as exc_info:
            await auth.get_agentic_instance_token("tenant", "instance")

        assert type(exc_info.value) is error

    @pytest.mark.asyncio
    async def test_instance_token_returns_acquired_tokens(self, agentic_auth):
        """A successful instance exchange returns both acquired tokens unchanged."""
        auth, instance_client, _ = agentic_auth
        instance_client.acquire_token_for_client.return_value = {
            "access_token": "instance-token"
        }

        assert await auth.get_agentic_instance_token("tenant", "instance") == (
            "instance-token",
            "application-token",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tokens", [(None, "application-token"), ("instance-token", None), ("", "")]
    )
    async def test_user_token_requires_instance_and_application_tokens(
        self, mocker, agentic_auth, tokens
    ):
        """Reject either missing prerequisite token before creating a user client."""
        auth, _, constructor = agentic_auth
        mocker.patch.object(
            auth,
            "get_agentic_instance_token",
            new=mocker.AsyncMock(return_value=tokens),
        )

        with pytest.raises(Exception) as exc_info:
            await auth.get_agentic_user_token("tenant", "instance", "user", ["scope"])

        assert type(exc_info.value) is Exception
        constructor.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("response", [None, {}, {"error": "invalid_grant"}])
    async def test_user_token_preserves_missing_result(
        self, mocker, agentic_auth, response
    ):
        """Preserve the optional contract: a failed final user exchange returns None."""
        auth, instance_client, _ = agentic_auth
        mocker.patch.object(
            auth,
            "get_agentic_instance_token",
            new=mocker.AsyncMock(return_value=("instance-token", "application-token")),
        )
        instance_client.acquire_token_for_client.return_value = response

        assert (
            await auth.get_agentic_user_token("tenant", "instance", "user", ["scope"])
            is None
        )


class TestMsalAuthTenantResolution:
    """
    Test suite for testing tenant resolution methods in MsalAuth.
    These methods are critical for multi-tenant authentication support.
    """

    def test_resolve_tenant_id_with_override_parameter(self):
        """Test that tenant_id parameter takes precedence when provided"""
        config = AgentAuthConfiguration(
            tenant_id="12345678-1234-1234-1234-123456789abc"
        )
        result = MsalAuth._resolve_tenant_id(config, "tenant-override")
        assert result == "tenant-override"

    def test_resolve_tenant_id_with_common_and_tenant_parameter(self):
        """Test that tenant_id parameter is used when config.TENANT_ID is 'common'"""
        config = AgentAuthConfiguration(tenant_id="common")
        result = MsalAuth._resolve_tenant_id(config, "specific-tenant")
        assert result == "specific-tenant"

    def test_resolve_tenant_id_with_common_no_tenant_parameter(self):
        """Test that None is returned when config.TENANT_ID is 'common' and no tenant_id provided"""
        config = AgentAuthConfiguration(tenant_id="common")
        result = MsalAuth._resolve_tenant_id(config, None)
        assert result is None

    def test_resolve_tenant_id_with_specific_tenant(self):
        """Test that config.TENANT_ID is returned when it's a specific value"""
        config = AgentAuthConfiguration(
            tenant_id="12345678-1234-1234-1234-123456789abc"
        )
        result = MsalAuth._resolve_tenant_id(config, None)
        assert result == "12345678-1234-1234-1234-123456789abc"

    def test_resolve_tenant_id_no_config_tenant_with_parameter(self):
        """Test that tenant_id parameter is used when config.TENANT_ID is not set.
        Note: tenant_id can be any string, not just GUID format."""
        config = AgentAuthConfiguration()
        result = MsalAuth._resolve_tenant_id(config, "fallback-tenant")
        assert result == "fallback-tenant"

    def test_resolve_tenant_id_no_config_tenant_no_parameter(self):
        """Test that ValueError is raised when neither config.TENANT_ID nor tenant_id are set"""
        config = AgentAuthConfiguration()
        with pytest.raises(
            ValueError, match="TENANT_ID is not set in the configuration"
        ):
            MsalAuth._resolve_tenant_id(config, None)

    def test_resolve_authority_with_common_replacement(self):
        """Test that /common is replaced with the resolved tenant_id in authority URL"""
        config = AgentAuthConfiguration(
            tenant_id="12345678-1234-1234-1234-123456789abc",
            authority="https://login.microsoftonline.com/common",
        )
        result = MsalAuth._resolve_authority(config, None)
        assert (
            result
            == "https://login.microsoftonline.com/12345678-1234-1234-1234-123456789abc"
        )

    def test_resolve_authority_with_tenant_guid_replacement(self):
        """Test that existing tenant GUID is replaced with new tenant_id in authority URL"""
        config = AgentAuthConfiguration(
            tenant_id="12345678-1234-1234-1234-123456789abc",
            authority="https://login.microsoftonline.com/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        )
        result = MsalAuth._resolve_authority(
            config, "new-tenant-11111111-2222-3333-4444-555555555555"
        )
        assert (
            result
            == "https://login.microsoftonline.com/new-tenant-11111111-2222-3333-4444-555555555555"
        )

    def test_resolve_authority_with_common_and_tenant_parameter(self):
        """Test that /common is replaced with provided tenant_id parameter"""
        config = AgentAuthConfiguration(
            tenant_id="common", authority="https://login.microsoftonline.com/common"
        )
        result = MsalAuth._resolve_authority(
            config, "override-22222222-3333-4444-5555-666666666666"
        )
        assert (
            result
            == "https://login.microsoftonline.com/override-22222222-3333-4444-5555-666666666666"
        )

    def test_resolve_authority_no_authority_configured(self):
        """Test fallback to default URL when no authority is configured"""
        config = AgentAuthConfiguration(
            tenant_id="12345678-1234-1234-1234-123456789abc"
        )
        result = MsalAuth._resolve_authority(config, None)
        assert (
            result
            == "https://login.microsoftonline.com/12345678-1234-1234-1234-123456789abc"
        )

    def test_resolve_authority_no_authority_with_tenant_override(self):
        """Test fallback to default URL with tenant override when no authority is configured"""
        config = AgentAuthConfiguration(
            tenant_id="12345678-1234-1234-1234-123456789abc"
        )
        result = MsalAuth._resolve_authority(
            config, "override-99999999-8888-7777-6666-555555555555"
        )
        assert (
            result
            == "https://login.microsoftonline.com/override-99999999-8888-7777-6666-555555555555"
        )

    def test_resolve_authority_with_common_no_tenant_parameter(self):
        """Test behavior when config.TENANT_ID is 'common' and no tenant_id parameter"""
        config = AgentAuthConfiguration(
            tenant_id="common", authority="https://login.microsoftonline.com/common"
        )
        # When tenant_id is None after resolution, should return original authority
        result = MsalAuth._resolve_authority(config, None)
        assert result == "https://login.microsoftonline.com/common"

    def test_resolve_authority_regex_with_trailing_slash(self):
        """Test that regex correctly handles authority URLs with trailing slashes"""
        config = AgentAuthConfiguration(
            tenant_id="12345678-1234-1234-1234-123456789abc",
            authority="https://login.microsoftonline.com/common/",
        )
        result = MsalAuth._resolve_authority(config, None)
        assert (
            result
            == "https://login.microsoftonline.com/12345678-1234-1234-1234-123456789abc/"
        )

    def test_resolve_authority_regex_preserves_path(self):
        """Test that regex correctly replaces tenant while preserving additional path segments"""
        config = AgentAuthConfiguration(
            tenant_id="12345678-1234-1234-1234-123456789abc",
            authority="https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        )
        result = MsalAuth._resolve_authority(config, None)
        assert (
            result
            == "https://login.microsoftonline.com/12345678-1234-1234-1234-123456789abc/oauth2/v2.0/authorize"
        )


class TestMsalAuthAzureRegion:
    """
    Test suite for resolving the Azure regional token service (ESTS-R).
    """

    def test_resolve_azure_region_when_configured(self):
        config = MsalConnectionSettings(azure_region="westus")
        assert MsalAuth._resolve_azure_region(config) == "westus"

    def test_resolve_azure_region_none_when_unset(self):
        config = MsalConnectionSettings()
        assert MsalAuth._resolve_azure_region(config) is None

    def test_resolve_azure_region_none_when_whitespace(self):
        config = MsalConnectionSettings(azure_region="   ")
        assert MsalAuth._resolve_azure_region(config) is None

    def test_create_client_application_passes_azure_region(self, mocker):
        config = AgentAuthConfiguration(
            auth_type=AuthTypes.client_secret,
            tenant_id="12345678-1234-1234-1234-123456789abc",
            client_id="test-client-id",
            client_secret="test-client-secret",
            azure_region="westus",
        )
        mock_cca = mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.ConfidentialClientApplication"
        )
        auth = MsalAuth(config)
        auth._create_client_application()
        assert mock_cca.call_args.kwargs["azure_region"] == "westus"

    def test_create_client_application_azure_region_defaults_none(self, mocker):
        config = AgentAuthConfiguration(
            auth_type=AuthTypes.client_secret,
            tenant_id="12345678-1234-1234-1234-123456789abc",
            client_id="test-client-id",
            client_secret="test-client-secret",
        )
        mock_cca = mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.ConfidentialClientApplication"
        )
        auth = MsalAuth(config)
        auth._create_client_application()
        assert mock_cca.call_args.kwargs["azure_region"] is None


class TestMsalAuthSendX5C:
    def test_create_client_application_send_x5c(self, mocker):
        config = AgentAuthConfiguration(
            auth_type=AuthTypes.certificate,
            tenant_id="12345678-1234-1234-1234-123456789abc",
            client_id="test-client-id",
            cert_pfx_file="test-cert.pfx",
            send_x5c=True,
        )
        mock_cca = mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.ConfidentialClientApplication"
        )

        MsalAuth(config)._create_client_application()

        assert mock_cca.call_args.kwargs["client_credential"] == {
            "private_key_pfx_path": "test-cert.pfx",
            "public_certificate": True,
        }

    def test_create_client_application_send_x5c_defaults_false(self, mocker):
        config = AgentAuthConfiguration(
            auth_type=AuthTypes.certificate,
            tenant_id="12345678-1234-1234-1234-123456789abc",
            client_id="test-client-id",
            cert_pfx_file="test-cert.pfx",
        )
        mock_cca = mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.ConfidentialClientApplication"
        )

        MsalAuth(config)._create_client_application()

        assert mock_cca.call_args.kwargs["client_credential"] == {
            "private_key_pfx_path": "test-cert.pfx",
        }


class TestMsalAuthWorkloadIdentity:
    def test_create_client_application_reads_projected_token(self, mocker, tmp_path):
        token_file = tmp_path / "workload-token"
        token_file.write_text("  first-token\r\n", encoding="utf-8")
        config = AgentAuthConfiguration(
            auth_type=AuthTypes.workload_identity,
            tenant_id="12345678-1234-1234-1234-123456789abc",
            client_id="test-client-id",
            federated_token_file=str(token_file),
        )
        mock_cca = mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.ConfidentialClientApplication"
        )

        MsalAuth(config)._create_client_application()

        client_assertion = mock_cca.call_args.kwargs["client_credential"][
            "client_assertion"
        ]
        assert client_assertion() == "first-token"

        token_file.write_text("\trefreshed-token\n", encoding="utf-8")
        assert client_assertion() == "refreshed-token"

    def test_configuration_requires_token_file(self):
        with pytest.raises(
            ValueError,
            match="FEDERATED_TOKEN_FILE is required for workload_identity authentication",
        ):
            AgentAuthConfiguration(
                auth_type=AuthTypes.workload_identity,
                tenant_id="12345678-1234-1234-1234-123456789abc",
                client_id="test-client-id",
            )


class TestMsalAuthIdentityProxyManager:
    """
    Test suite for the Identity Proxy Manager (IDPM) authentication type.
    """

    def test_resolve_idpm_resource_defaults_when_unset(self):
        config = MsalConnectionSettings(
            auth_type=AuthTypes.identity_proxy_manager,
            client_id="test-client-id",
        )
        assert (
            MsalAuth._resolve_idpm_resource(config)
            == "api://AzureAdTokenExchange/.default"
        )

    def test_resolve_idpm_resource_uses_custom_resource(self):
        config = MsalConnectionSettings(
            auth_type=AuthTypes.identity_proxy_manager,
            client_id="test-client-id",
            idpm_resource="https://custom-resource/.default",
        )
        assert (
            MsalAuth._resolve_idpm_resource(config)
            == "https://custom-resource/.default"
        )

    def test_resolve_idpm_resource_raises_on_invalid_uri(self):
        config = MsalConnectionSettings(
            auth_type=AuthTypes.identity_proxy_manager,
            client_id="test-client-id",
            idpm_resource="not-a-valid-uri",
        )
        with pytest.raises(ValueError):
            MsalAuth._resolve_idpm_resource(config)

    def test_create_client_application_returns_managed_identity_client(self, mocker):
        config = AgentAuthConfiguration(
            auth_type=AuthTypes.identity_proxy_manager,
            client_id="test-client-id",
        )
        mock_mic = mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.ManagedIdentityClient"
        )
        mock_umi = mocker.patch(
            "microsoft_agents.authentication.msal.msal_auth.UserAssignedManagedIdentity"
        )
        auth = MsalAuth(config)
        auth._create_client_application()
        mock_umi.assert_called_once_with(client_id="test-client-id")
        mock_mic.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_agentic_application_token_identity_proxy_manager(self, mocker):
        config = AgentAuthConfiguration(
            auth_type=AuthTypes.identity_proxy_manager,
            client_id="test-client-id",
            idpm_resource="https://custom-resource/.default",
        )
        auth = MsalAuth(config)

        mock_client = mocker.Mock(spec=ManagedIdentityClient)
        mock_client.acquire_token_for_client.return_value = {
            "access_token": "idpm-token"
        }
        mocker.patch.object(auth, "_get_client", return_value=mock_client)

        token = await auth.get_agentic_application_token(
            "test-tenant-id", "test-agent-app-instance-id"
        )

        assert token == "idpm-token"
        mock_client.acquire_token_for_client.assert_called_once_with(
            resource="https://custom-resource/.default"
        )

    @pytest.mark.asyncio
    async def test_get_agentic_application_token_unsupported_client_raises(
        self, mocker
    ):
        config = AgentAuthConfiguration(
            auth_type=AuthTypes.user_managed_identity,
            client_id="test-client-id",
        )
        auth = MsalAuth(config)

        mock_client = mocker.Mock(spec=ManagedIdentityClient)
        mocker.patch.object(auth, "_get_client", return_value=mock_client)

        with pytest.raises(RuntimeError):
            await auth.get_agentic_application_token(
                "test-tenant-id", "test-agent-app-instance-id"
            )


# class TestMsalAuthAgentic:

#     @pytest.mark.asyncio
#     async def test_get_agentic_user_token_data_flow(self, mocker):
#         agent_app_instance_id = "test-agent-app-id"
#         app_token = "app-token"
#         instance_token = "instance-token"
#         agent_user_token = "agent-token"
#         upn = "test-upn"
#         scopes = ["user.read"]

#         mocker.patch.object(MsalAuth, "get_agentic_instance_token", return_value=[instance_token, app_token])

#         mock_auth = MockMsalAuth(mocker, ConfidentialClientApplication)
#         mocker.patch.object(ConfidentialClientApplication, "__new__", return_value=mocker.Mock(spec=ConfidentialClientApplication))

#         result = await mock_auth.get_agentic_user_token(agent_app_instance_id, upn, scopes)
#         mock_auth.get_agentic_instance_token.assert_called_once_with(agent_app_instance_id)

#         assert result == agent_user_token

#     @pytest.mark.asyncio
#     async def test_get_agentic_user_token_failure(self, mocker):
#         agent_app_instance_id = "test-agent-app-id"
#         app_token = "app-token"
#         instance_token = "instance-token"
#         agent_user_token = "agent-token"
#         upn = "test-upn"
#         scopes = ["user.read"]

#         mocker.patch.object(MsalAuth, "get_agentic_instance_token", return_value=[instance_token, app_token])

#         mock_auth = MockMsalAuth(mocker, ConfidentialClientApplication, acquire_token_for_client_return=None)
#         mocker.patch.object(ConfidentialClientApplication, "__new__", return_value=mocker.Mock(spec=ConfidentialClientApplication))

#         result = await mock_auth.get_agentic_user_token(agent_app_instance_id, upn, scopes)

#         mock_auth.get_agentic_instance_token.assert_called_once_with(agent_app_instance_id)

#         assert result is None
