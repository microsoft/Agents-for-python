# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import ipaddress
import logging

from functools import lru_cache
from typing import Protocol
from yarl import URL

from aiohttp import ClientSession

from ._connector import _SSRFError
from ._utils import _normalize_host, _try_create_url

logger = logging.getLogger(__name__)

_DEFAULT_MICROSOFT_HOSTS = [
    "botframework.com",  # Bot Connector / channel services URLs
    "smba.trafficmanager.net",  # Teams service URLs
    "teams.microsoft.com",
    "teams.microsoft.us",
    "graph.microsoft.com",  # Microsoft Graph
    "svc.ms",  # Teams attachment CDN
]

class _URLValidator(Protocol):
    """Protocol for URL validators."""

    def is_allowed(self, url: str | URL) -> bool:
        """Checks if the given URL is allowed.

        :param url: The URL to check.
        :return: True if the URL is allowed, False otherwise.
        """
        ...


class _OutboundHostValidator(_URLValidator, Protocol):
    """Protocol for outbound host validators."""

    def client(self, client_session_kwargs: dict | None = None) -> ClientSession:
        """Returns a client session for making outbound requests.

        :param client_session_kwargs: Optional keyword arguments to pass to the ClientSession constructor.
        :return: A ClientSession instance.
        """
        ...


def _allow_addr(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    allow_private_network_addresses: bool,
) -> bool:
    """Allows or denies an IP address based on network address rules.

    :param address: The IP address to check.
    :param allow_private_network_addresses: Whether to allow private network addresses.
    :return: True if the address is allowed, False otherwise.
    """

    if address.is_loopback and allow_private_network_addresses:
        return True

    if (
        address.is_multicast
        or address.is_link_local
        or address.is_unspecified
        or address.is_loopback
        or address.is_reserved
    ):
        return False

    if address.is_private and allow_private_network_addresses:
        return True
    if address.is_global:
        return True

    return False

class _ResolvedHostValidator(_URLValidator):

    def __init__(
        self,
        *,
        allow_private_network_addresses: bool = False,
    ):
        self._allow_private_network_addresses = allow_private_network_addresses

    def is_allowed(self, resolved_host: str) -> bool:
        """Checks if the resolved network address is allowed.

        :param resolved_host: The resolved network host.
        :return: True if the address is allowed, False otherwise.
        """
        if not resolved_host:
            return False

        try:
            address = ipaddress.ip_address(resolved_host)
            if not _allow_addr(
                address,
                self._allow_private_network_addresses,
            ):
                logger.warning("Private or loopback network address not allowed")
                return False

        except ValueError:
            logger.warning("Invalid IP address")
            return False

        return True

class _UnresolvedHostValidator(_URLValidator):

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
        Initializes the unresolved host validator. This is used to validate hosts that
        have not yet been resolved to IP addresses, ensuring they comply with the
        specified security policies.

        :param hosts: A list of allowed hosts. If None, only the default Microsoft hosts will be considered (if included).
        :param enabled: Whether the validator is enabled. If None, it will be automatically enabled if hosts are provided.
        :param include_default_microsoft_hosts: Whether to include the default Microsoft hosts in the allowed list.
        :param allow_private_network_addresses: Whether to allow private network addresses.
        :param allow_http_for_loopback: Whether to allow HTTP for loopback addresses.
        """
        self._enabled = bool(hosts) if enabled is None else enabled

        self._hosts: set[str] = set()

        for host in hosts or []:
            normalized_host = _normalize_host(host)
            if normalized_host:
                self._hosts.add(normalized_host)
            else:
                logger.warning("Failed to normalize host: %s", host)

        self._allow_private_network_addresses = allow_private_network_addresses
        self._allow_http_for_loopback = allow_http_for_loopback

        if include_default_microsoft_hosts:
            for host in _DEFAULT_MICROSOFT_HOSTS:
                normalized_host = _normalize_host(host)
                if normalized_host:
                    self._hosts.add(normalized_host)
                else:
                    logger.warning("Failed to normalize host: %s", host)

    @property
    def enabled(self) -> bool:
        """Indicates whether the outbound host validator is enabled."""
        return self._enabled

    def is_allowed(self, url: str | URL) -> bool:
        """
        Checks if the given URL is allowed based on the configured hosts and network address rules.

        :param url: The URL string or URL object to check.
        :return: True if the URL is allowed, False otherwise.
        """
        try:
            if not self._enabled:
                return True
            return self._is_allowed(url)
        except _SSRFError:
            return False

    @lru_cache
    def _is_allowed(self, _url: str | URL) -> bool:
        """
        Determines if the given URL is allowed based on the configured hosts and network address rules.

        :param _url: The URL string or URL object to check.
        :return: True if the URL is allowed, False otherwise.
        """
        url = _try_create_url(_url)
        if not url:
            logger.warning("Invalid URL: %s", _url)
            return False

        if url.host is None:
            return False

        # disallow user info in the URL (scheme://user:password@localhost)
        if url.user or url.password:
            return False

        if not url.host:
            return False

        address = None
        try:
            address = ipaddress.ip_address(url.host)
            if not _allow_addr(
                address,
                self._allow_private_network_addresses,
            ):
                return False

        except ValueError:
            pass

        is_loopback = url.host == "localhost" or (
            address is not None and address.is_loopback
        )

        allow_loopback = (
            url.scheme == "http"
            and is_loopback
            and self._allow_private_network_addresses
            and self._allow_http_for_loopback
        )
        if url.scheme != "https" and not allow_loopback:
            return False

        url_host = url.host.casefold()

        for valid_host in self._hosts:
            if url_host == valid_host or url_host.endswith("." + valid_host):
                return True
        return False