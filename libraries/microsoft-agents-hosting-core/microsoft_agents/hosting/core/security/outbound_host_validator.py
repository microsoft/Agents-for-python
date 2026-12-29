# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

from __future__ import annotations

import logging

from typing import Self

from aiohttp import ClientSession
from aiohttp.abc import ResolveResult

from yarl import URL

from microsoft_agents.activity.config import (
    Configuration,
    _RootConfigurable,
    _netpath,
)


from ._connector import _ResolveResultValidator, _SSRFConnector
from ._validator import (
    _OutboundHostValidator,
    _ResolvedHostValidator,
    _UnresolvedHostValidator,
)
from ._middleware import _validator_middleware

logger = logging.getLogger(__name__)

_ALLOWED_CLIENT_SESSION_KWARGS = frozenset(
    {
        "auth",
        "auto_decompress",
        "base_url",
        "cookie_jar",
        "cookies",
        "fallback_charset_resolver",
        "headers",
        "json_serialize",
        "max_field_size",
        "max_line_size",
        "raise_for_status",
        "read_bufsize",
        "requote_redirect_url",
        "response_class",
        "skip_auto_headers",
        "timeout",
        "trace_configs",
        "version",
        "ws_response_class",
    }
)

class _BasicResolveResultValidator(_ResolveResultValidator):
    """Validates resolved network addresses used by the SSRF-safe connector."""

    def __init__(
        self,
        *,
        allow_private_network_addresses: bool = False,
    ):
        self._validator = _ResolvedHostValidator(
            allow_private_network_addresses=allow_private_network_addresses
        )

    def is_allowed(self, resolved: ResolveResult) -> bool:
        """Checks if the resolved network address is allowed.

        :param resolved: The resolved network address result.
        :return: True if the address is allowed, False otherwise.
        """
        return self._validator.is_allowed(resolved.get("host"))


class OutboundHostValidator(_UnresolvedHostValidator, _OutboundHostValidator, _RootConfigurable):
    """Outbound host validator that checks if URLs are allowed based on configured hosts and network address rules."""

    def __init__(
        self,
        hosts: list[str] | None = None,
        *,
        enabled: bool | None = None,
        include_default_microsoft_hosts: bool = True,
        allow_private_network_addresses: bool = False,
        allow_http_for_loopback: bool = False,
    ):
        """
        Initializes the outbound host validator.

        :param hosts: A list of allowed hosts. If None, only the default Microsoft hosts will be considered (if included).
        :param enabled: Whether the validator is enabled. If None, it will be automatically enabled if hosts are provided.
        :param include_default_microsoft_hosts: Whether to include the default Microsoft hosts in the allowed list.
        :param allow_private_network_addresses: Whether to allow private network addresses.
        :param allow_http_for_loopback: Whether to allow HTTP for loopback addresses.
        """
        self._validator = _UnresolvedHostValidator(
            hosts=hosts,
            enabled=enabled,
            include_default_microsoft_hosts=include_default_microsoft_hosts,
            allow_private_network_addresses=allow_private_network_addresses,
            allow_http_for_loopback=allow_http_for_loopback,
        )

        self._resolved_validator = _BasicResolveResultValidator(
            allow_private_network_addresses=self._allow_private_network_addresses
        )

    @classmethod
    def _from_scoped_configuration(cls, config: Configuration) -> Self:
        return cls(
            enabled=config._get_booln(_netpath("Enabled")),
            include_default_microsoft_hosts=config.get_bool(
                _netpath("IncludeDefaultMicrosoftHosts"), True
            ),
            allow_private_network_addresses=config.get_bool(
                _netpath("AllowPrivateNetworkAddresses"), False
            ),
            allow_http_for_loopback=config.get_bool(
                _netpath("AllowHttpForLoopback"), False
            ),
            hosts=config.get_str_list(_netpath("Hosts")),
        )

    @classmethod
    def _from_root_configuration(cls, config: Configuration) -> Self:
        return cls._from_scoped_configuration(
            config.get_section(
                _netpath("OutboundHostValidator"), default=Configuration()
            )
        )

    @property
    def enabled(self) -> bool:
        """Indicates whether the outbound host validator is enabled."""
        return self._enabled

    def client(self, client_session_kwargs: dict | None = None) -> ClientSession:
        """Creates a new client session with the outbound host validator applied.

        :param client_session_kwargs: Optional allowlisted keyword arguments to pass
            to the ClientSession constructor.
        :return: A new client session with the outbound host validator applied.
        """

        kwargs = client_session_kwargs or {}
        unsupported_options = set(kwargs) - _ALLOWED_CLIENT_SESSION_KWARGS
        if unsupported_options:
            options = ", ".join(sorted(unsupported_options))
            raise ValueError(f"Unsupported ClientSession options: {options}.")

        middleware = [_validator_middleware(self)]

        if not self._enabled:
            return ClientSession(**kwargs)

        return ClientSession(
            connector=_SSRFConnector(self._resolved_validator),
            connector_owner=True,
            middlewares=middleware,
            **kwargs,
        )

    def is_allowed(self, url: str | URL) -> bool:
        return self._validator.is_allowed(url)