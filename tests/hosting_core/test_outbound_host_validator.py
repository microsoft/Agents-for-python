# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientTimeout, TCPConnector, web
from aiohttp.abc import ResolveResult
from aiohttp.test_utils import TestServer
from yarl import URL

from microsoft_agents.activity import load_configuration_from_env
from microsoft_agents.hosting.core.security._connector import (
    _SSRFConnector,
    _SSRFError,
)
from microsoft_agents.hosting.core.security._middleware import (
    _validator_middleware,
)
from microsoft_agents.hosting.core.security._utils import (
    _normalize_host,
    _try_create_url,
)
from microsoft_agents.hosting.core.security.outbound_host_validator import (
    OutboundHostValidator,
    _BasicResolveResultValidator,
)


def _resolve_result(
    host: str,
    *,
    hostname: str = "example.com",
    family: int = socket.AF_INET,
    port: int = 443,
) -> ResolveResult:
    return {
        "hostname": hostname,
        "host": host,
        "port": port,
        "family": family,
        "proto": 0,
        "flags": 0,
    }


class TestTryCreateUrl:
    def test_creates_url_from_string(self):
        assert _try_create_url("https://example.com/path") == URL(
            "https://example.com/path"
        )

    def test_returns_existing_url(self):
        url = URL("https://example.com/path")

        assert _try_create_url(url) is url

    @pytest.mark.parametrize(
        "url",
        [
            "http://[invalid",
            "https://example.com:invalid",
            None,
        ],
    )
    def test_returns_none_for_invalid_url(self, url):
        assert _try_create_url(url) is None


class TestNormalizeHost:
    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("EXAMPLE.COM", "example.com"),
            ("  example.com  ", "example.com"),
            ("*.example.com", "example.com"),
            ("example.com:443", "example.com"),
            ("example.com/path", "example.com"),
            ("https://Example.COM:443/path", "example.com"),
            ("2606:4700:4700::1111", "2606:4700:4700::1111"),
            ("  2606:4700:4700::1111  ", "2606:4700:4700::1111"),
            ("[2606:4700:4700::1111]", "2606:4700:4700::1111"),
            ("[2606:4700:4700::1111]:443", "2606:4700:4700::1111"),
            (
                "https://[2606:4700:4700::1111]:443/path",
                "2606:4700:4700::1111",
            ),
        ],
    )
    def test_normalizes_host(self, host, expected):
        assert _normalize_host(host) == expected

    @pytest.mark.parametrize("host", ["", " "])
    def test_returns_none_for_empty_normalized_host(self, host):
        assert _normalize_host(host) is None


class TestBasicResolveResultValidator:
    @pytest.mark.parametrize(
        "host",
        [
            "8.8.8.8",
            "2606:4700:4700::1111",
        ],
    )
    def test_allows_global_addresses(self, host):
        validator = _BasicResolveResultValidator()

        assert validator.is_allowed(_resolve_result(host)) is True

    @pytest.mark.parametrize(
        "host",
        [
            "10.0.0.1",
            "127.0.0.1",
            "169.254.169.254",
            "::1",
            "fe80::1",
        ],
    )
    def test_denies_non_global_addresses_by_default(self, host):
        validator = _BasicResolveResultValidator()

        assert validator.is_allowed(_resolve_result(host)) is False

    @pytest.mark.parametrize("host", ["10.0.0.1", "fd00::1", "127.0.0.1", "::1"])
    def test_allows_private_and_loopback_addresses_when_configured(self, host):
        validator = _BasicResolveResultValidator(allow_private_network_addresses=True)

        assert validator.is_allowed(_resolve_result(host)) is True

    @pytest.mark.parametrize(
        "host",
        [
            "169.254.169.254",
            "fe80::1",
            "0.0.0.0",
            "240.0.0.1",
        ],
    )
    def test_denies_special_addresses_when_private_addresses_are_configured(self, host):
        validator = _BasicResolveResultValidator(allow_private_network_addresses=True)

        assert validator.is_allowed(_resolve_result(host)) is False

    @pytest.mark.parametrize(
        "resolved",
        [
            _resolve_result("not-an-ip"),
            {
                "hostname": "example.com",
                "host": "",
                "port": 443,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": 0,
            },
        ],
    )
    def test_denies_invalid_resolved_results(self, resolved):
        validator = _BasicResolveResultValidator()

        assert validator.is_allowed(resolved) is False


class TestOutboundHostValidator:
    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.example.com/relay",
            "https://169.254.169.254/latest/meta-data",
            "http://localhost/admin",
            "not-a-uri",
            None,
        ],
    )
    def test_disabled_allows_everything(self, url):
        validator = OutboundHostValidator(enabled=False)

        assert validator.enabled is False
        assert validator.is_allowed(url) is True

    def test_default_options_disable_enforcement(self):
        validator = OutboundHostValidator()

        assert validator.enabled is False
        assert validator.is_allowed("https://evil.example.com/relay") is True

    def test_explicitly_disabled_with_hosts_remains_disabled(self):
        validator = OutboundHostValidator(
            hosts=["contoso.com"],
            enabled=False,
            include_default_microsoft_hosts=False,
        )

        assert validator.enabled is False
        assert validator.is_allowed("https://evil.example.com/relay") is True

    def test_hosts_enable_enforcement_when_enabled_is_unspecified(self):
        validator = OutboundHostValidator(
            hosts=["contoso.com"],
            include_default_microsoft_hosts=False,
        )

        assert validator.enabled is True
        assert validator.is_allowed("https://contoso.com/api") is True
        assert validator.is_allowed("https://evil.example.com/api") is False

    @pytest.mark.parametrize(
        "url",
        [
            "https://smba.trafficmanager.net/teams/",
            "https://graph.microsoft.com/v1.0/me",
            "https://foo.svc.ms/download",
            "https://webchat.botframework.com/callback",
        ],
    )
    def test_enabled_allows_first_party_microsoft_hosts(self, url):
        validator = OutboundHostValidator(enabled=True)

        assert validator.is_allowed(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.example.com/relay",
            "https://contoso.sharepoint.com/file",
            "https://account.blob.core.windows.net/container/blob",
            "https://169.254.169.254/latest/meta-data",
            "https://internal-test.local:8443/secret",
            "http://localhost/admin",
            "http://graph.microsoft.com/v1.0/me",
            "https://localhost/admin",
            "https://evil.trafficmanager.net/relay",
            "https:///file",
            "https://user@graph.microsoft.com/file",
            "https://graph.microsoft.com:invalid/file",
            "ftp://graph.microsoft.com/file",
            None,
        ],
    )
    def test_enabled_denies_unknown_or_invalid_urls(self, url):
        """Reject malformed URLs, disallowed schemes, and unknown hosts when enabled."""
        validator = OutboundHostValidator(enabled=True)

        assert validator.is_allowed(url) is False

    @pytest.mark.parametrize(
        "host, other_tenant",
        [
            ("contoso.sharepoint.com", "other.sharepoint.com"),
            ("account.blob.core.windows.net", "other.blob.core.windows.net"),
        ],
    )
    def test_customer_storage_hosts_require_explicit_opt_in(self, host, other_tenant):
        validator = OutboundHostValidator(hosts=[host])

        assert validator.is_allowed(f"https://{host}/file") is True
        assert validator.is_allowed(f"https://{other_tenant}/file") is False

    @pytest.mark.parametrize(
        "configured_host",
        [
            "https://contoso.com",
            "https://contoso.com/some/path",
            "contoso.com:8443",
            "contoso.com/path",
            "*.contoso.com",
        ],
    )
    def test_normalizes_configured_host(self, configured_host):
        validator = OutboundHostValidator(
            hosts=[configured_host],
            include_default_microsoft_hosts=False,
        )

        assert validator.is_allowed("https://contoso.com/api") is True
        assert validator.is_allowed("https://files.contoso.com/api") is True

    def test_allows_configured_host_exact_and_subdomain(self):
        validator = OutboundHostValidator(
            hosts=["contoso.com"],
            include_default_microsoft_hosts=False,
        )

        assert validator.is_allowed("https://contoso.com/api") is True
        assert validator.is_allowed("https://files.contoso.com/api") is True
        assert validator.is_allowed("https://notcontoso.com/api") is False
        assert validator.is_allowed("https://contoso.com.evil.com/api") is False

    def test_can_exclude_default_microsoft_hosts(self):
        validator = OutboundHostValidator(
            hosts=["contoso.com"],
            include_default_microsoft_hosts=False,
        )

        assert validator.is_allowed("https://graph.microsoft.com/v1.0/me") is False
        assert validator.is_allowed("https://contoso.com/x") is True

    def test_host_match_is_case_insensitive(self):
        validator = OutboundHostValidator(enabled=True)

        assert validator.is_allowed("https://GRAPH.MICROSOFT.COM/v1.0/me") is True

    def test_accepts_url_object(self):
        validator = OutboundHostValidator(
            hosts=["example.com"],
            include_default_microsoft_hosts=False,
        )

        assert validator.is_allowed(URL("https://example.com/path")) is True

    def test_rejects_userinfo_host_confusion(self):
        validator = OutboundHostValidator(
            hosts=["example.com"],
            include_default_microsoft_hosts=False,
        )

        assert validator.is_allowed("https://example.com@evil.example/path") is False

    def test_private_ip_literal_requires_both_host_and_private_network_opt_in(self):
        validator = OutboundHostValidator(
            hosts=["10.0.0.1"],
            include_default_microsoft_hosts=False,
            allow_private_network_addresses=True,
        )

        assert validator.is_allowed("https://10.0.0.1/file") is True
        assert validator.is_allowed("https://10.0.0.2/file") is False

    @pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
    @pytest.mark.parametrize("allow_http", [False, True])
    @pytest.mark.parametrize("allow_private", [False, True])
    @pytest.mark.parametrize("allow_host", [False, True])
    def test_loopback_http_requires_transport_network_and_host_permissions(
        self, host, allow_http, allow_private, allow_host
    ):
        validator = OutboundHostValidator(
            enabled=True,
            hosts=[host] if allow_host else ["excluded.example"],
            include_default_microsoft_hosts=False,
            allow_private_network_addresses=allow_private,
            allow_http_for_loopback=allow_http,
        )

        assert validator.is_allowed(f"http://{host}:3978/file") is (
            allow_http and allow_private and allow_host
        )

    @pytest.mark.parametrize(
        "url",
        [
            "http://smba.trafficmanager.net/teams/",
            "http://graph.microsoft.com/v1.0/me",
            "http://files.contoso.com/file",
            "http://10.0.0.1/file",
            "http://localhost.contoso.com/file",
            "http://[::]/file",
            "http://user@localhost/file",
            "ftp://localhost/file",
        ],
    )
    def test_loopback_exception_does_not_relax_other_url_restrictions(self, url):
        validator = OutboundHostValidator(
            enabled=True,
            hosts=["contoso.com", "10.0.0.1", "localhost", "::"],
            allow_private_network_addresses=True,
            allow_http_for_loopback=True,
        )

        assert validator.is_allowed(url) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
    async def test_client_connects_to_explicitly_permitted_loopback(self, host):
        async def handler(request):
            return web.Response(text="loopback response")

        app = web.Application()
        app.router.add_get("/file", handler)
        validator = OutboundHostValidator(
            enabled=True,
            hosts=[host],
            include_default_microsoft_hosts=False,
            allow_private_network_addresses=True,
            allow_http_for_loopback=True,
        )

        async with TestServer(app, host="127.0.0.1") as server:
            async with validator.client() as client:
                async with client.get(
                    server.make_url("/file").with_host(host)
                ) as response:
                    assert response.status == 200
                    assert await response.text() == "loopback response"

    @pytest.mark.asyncio
    async def test_client_uses_ssrf_connector_when_enabled(self):
        validator = OutboundHostValidator(
            hosts=["example.com"],
            include_default_microsoft_hosts=False,
        )

        timeout = ClientTimeout(total=30)
        client = validator.client(
            {
                "headers": {"X-Test": "value"},
                "raise_for_status": True,
                "timeout": timeout,
            }
        )
        try:
            assert isinstance(client.connector, _SSRFConnector)
            assert client.headers["X-Test"] == "value"
            assert client.raise_for_status is True
            assert client.timeout is timeout
            assert len(client._middlewares) == 1
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_client_uses_standard_connector_when_disabled(self):
        validator = OutboundHostValidator(enabled=False)

        client = validator.client()
        try:
            assert isinstance(client.connector, TCPConnector)
            assert not isinstance(client.connector, _SSRFConnector)
            assert client._middlewares == ()
        finally:
            await client.close()

    @pytest.mark.parametrize(
        "option",
        [
            {"connector": Mock()},
            {"connector_owner": False},
            {"middlewares": []},
            {"proxy": "http://proxy.example"},
            {"proxy_auth": Mock()},
            {"trust_env": True},
            {"request_class": Mock()},
            {"loop": Mock()},
            {"unknown_option": True},
        ],
    )
    def test_client_rejects_non_allowlisted_session_options(self, option):
        validator = OutboundHostValidator(enabled=True)

        option_name = next(iter(option))
        with pytest.raises(
            ValueError,
            match=f"Unsupported ClientSession options: {option_name}",
        ):
            validator.client(option)

    def test_client_reports_all_non_allowlisted_session_options(self):
        validator = OutboundHostValidator(enabled=True)

        with pytest.raises(
            ValueError,
            match="Unsupported ClientSession options: proxy, trust_env",
        ):
            validator.client({"trust_env": True, "proxy": "http://proxy.example"})


class TestOutboundHostValidatorConfiguration:
    @pytest.mark.parametrize("nested", [False, True])
    def test_from_loaded_configuration_binds_all_options(self, nested):
        settings = {
            "Enabled": "true",
            "IncludeDefaultMicrosoftHosts": "false",
            "AllowPrivateNetworkAddresses": "true",
            "AllowHttpForLoopback": "true",
            "Hosts": ["localhost", "contoso.com"],
        }
        if nested:
            environment = {"OutboundHostValidator": settings}
        else:
            environment = {
                f"OUTBOUNDHOSTVALIDATOR__{key.upper()}": value
                for key, value in settings.items()
                if key != "Hosts"
            }
            environment["OUTBOUNDHOSTVALIDATOR__HOSTS__0"] = "localhost"
            environment["OUTBOUNDHOSTVALIDATOR__HOSTS__1"] = "contoso.com"
        config = load_configuration_from_env(environment)
        validator = OutboundHostValidator.from_config(config)

        assert validator.enabled is True
        assert validator.is_allowed("http://localhost:3978/file") is True
        assert validator.is_allowed("https://files.contoso.com/file") is True
        assert validator.is_allowed("https://graph.microsoft.com/file") is False
        assert validator.is_allowed("https://excluded.example/file") is False
        assert validator.is_allowed("http://contoso.com/file") is False

    @pytest.mark.parametrize(
        "enabled_settings",
        [
            {},
            {"OutboundHostValidator__Enabled": ""},
            {"OutboundHostValidator__Enabled": "   "},
        ],
        ids=["omitted", "empty", "whitespace"],
    )
    def test_from_loaded_configuration_enables_configured_hosts(self, enabled_settings):
        """Omitted or blank Enabled must not disable configured host restrictions."""
        validator = OutboundHostValidator.from_config(
            load_configuration_from_env(
                {
                    "OutboundHostValidator__Hosts__0": "contoso.com",
                    "OutboundHostValidator__IncludeDefaultMicrosoftHosts": "false",
                    **enabled_settings,
                }
            )
        )

        assert validator.enabled is True
        assert validator.is_allowed("https://contoso.com/file") is True
        assert validator.is_allowed("https://excluded.example/file") is False

    @pytest.mark.parametrize("enabled", [False, "false"], ids=["boolean", "string"])
    def test_from_loaded_configuration_explicit_false_overrides_hosts(self, enabled):
        """Explicit false overrides automatic enablement even with populated Hosts."""
        validator = OutboundHostValidator.from_config(
            load_configuration_from_env(
                {
                    "OutboundHostValidator__Hosts__0": "contoso.com",
                    "OutboundHostValidator__Enabled": enabled,
                    "OutboundHostValidator__IncludeDefaultMicrosoftHosts": "false",
                }
            )
        )

        assert validator.enabled is False
        assert validator.is_allowed("https://contoso.com/file") is True
        assert validator.is_allowed("https://excluded.example/file") is True

    @pytest.mark.parametrize(
        "option",
        ["AllowHttpForLoopback", "AllowPrivateNetworkAddresses"],
    )
    @pytest.mark.parametrize("value", [None, "false"])
    def test_from_loaded_configuration_requires_both_loopback_opt_ins(
        self, option, value
    ):
        environment = {
            "OutboundHostValidator__Enabled": "true",
            "OutboundHostValidator__Hosts__0": "localhost",
            "OutboundHostValidator__AllowHttpForLoopback": "true",
            "OutboundHostValidator__AllowPrivateNetworkAddresses": "true",
        }
        key = f"OutboundHostValidator__{option}"
        if value is None:
            del environment[key]
        else:
            environment[key] = value
        validator = OutboundHostValidator.from_config(
            load_configuration_from_env(environment)
        )

        assert validator.enabled is True
        assert validator.is_allowed("http://localhost:3978/file") is False

    def test_from_loaded_configuration_preserves_default_microsoft_hosts(self):
        validator = OutboundHostValidator.from_config(
            load_configuration_from_env({"OutboundHostValidator__Enabled": "true"})
        )

        assert validator.is_allowed("https://graph.microsoft.com/file") is True
        assert validator.is_allowed("http://graph.microsoft.com/file") is False
        assert validator.is_allowed("https://excluded.example/file") is False

    @pytest.mark.parametrize(
        "environment", [{}, {"OutboundHostValidator__Enabled": "false"}]
    )
    def test_from_loaded_configuration_preserves_disabled_enforcement(
        self, environment
    ):
        validator = OutboundHostValidator.from_config(
            load_configuration_from_env(environment)
        )

        assert validator.enabled is False
        assert validator.is_allowed("http://excluded.example/file") is True


class TestValidatorMiddleware:
    @pytest.mark.asyncio
    async def test_calls_handler_when_url_is_allowed(self):
        validator = Mock()
        validator.is_allowed.return_value = True
        request = SimpleNamespace(url=URL("https://example.com/file"))
        response = object()
        handler = AsyncMock(return_value=response)

        result = await _validator_middleware(validator)(request, handler)

        assert result is response
        validator.is_allowed.assert_called_once_with(request.url)
        handler.assert_awaited_once_with(request)

    @pytest.mark.asyncio
    async def test_raises_ssrf_error_without_calling_handler_when_url_is_denied(self):
        validator = Mock()
        validator.is_allowed.return_value = False
        request = SimpleNamespace(url=URL("https://evil.example/file"))
        handler = AsyncMock()

        with pytest.raises(
            _SSRFError, match="URL is not allowed by the outbound host validator"
        ):
            await _validator_middleware(validator)(request, handler)

        handler.assert_not_awaited()


class TestSSRFConnector:
    @pytest.mark.asyncio
    async def test_returns_all_results_when_validator_allows_them(self, monkeypatch):
        resolved = [
            _resolve_result("8.8.8.8"),
            _resolve_result(
                "2606:4700:4700::1111",
                family=socket.AF_INET6,
            ),
        ]
        traces = [Mock()]
        resolve_host = AsyncMock(return_value=resolved)
        monkeypatch.setattr(TCPConnector, "_resolve_host", resolve_host)
        validator = Mock()
        validator.is_allowed.return_value = True
        connector = _SSRFConnector(validator)

        try:
            result = await connector._resolve_host("example.com", 443, traces)
        finally:
            await connector.close()

        assert result is resolved
        resolve_host.assert_awaited_once_with("example.com", 443, traces)
        assert validator.is_allowed.call_count == 2
        validator.is_allowed.assert_any_call(resolved[0])
        validator.is_allowed.assert_any_call(resolved[1])

    @pytest.mark.asyncio
    async def test_raises_when_any_resolved_result_is_denied(self, monkeypatch):
        resolved = [
            _resolve_result("8.8.8.8"),
            _resolve_result("127.0.0.1"),
        ]
        monkeypatch.setattr(
            TCPConnector,
            "_resolve_host",
            AsyncMock(return_value=resolved),
        )
        validator = Mock()
        validator.is_allowed.side_effect = [True, False]
        connector = _SSRFConnector(validator)

        try:
            with pytest.raises(_SSRFError, match="127.0.0.1"):
                await connector._resolve_host("example.com", 443)
        finally:
            await connector.close()

        assert validator.is_allowed.call_count == 2

    @pytest.mark.asyncio
    async def test_returns_empty_result_without_validation(self, monkeypatch):
        monkeypatch.setattr(
            TCPConnector,
            "_resolve_host",
            AsyncMock(return_value=[]),
        )
        validator = Mock()
        connector = _SSRFConnector(validator)

        try:
            assert await connector._resolve_host("example.com", 443) == []
        finally:
            await connector.close()

        validator.is_allowed.assert_not_called()
