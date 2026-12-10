# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

"""Shared content-type parsing, URL selection, and session creation for input files."""

from email.message import Message
from urllib.parse import urlparse

import aiohttp
from yarl import URL

from microsoft_agents.hosting.core.security import OutboundHostValidator

_CONTENT_TYPE = "Content-Type"


def _parse_content_type(content_type: str) -> tuple[str, dict[str, str]] | None:
    """Parse a Content-Type header using the standard email header parser.

    :param content_type: The content type string to parse.
    :return: The main type and parameters, or None if no parameters can be parsed.
        This parses metadata; it does not inspect the downloaded bytes.
    """
    email = Message()
    email[_CONTENT_TYPE] = content_type
    params = email.get_params()
    if params is None:
        return None
    # the first param is the mime-type
    # the later ones are the attributes like "charset"
    return params[0][0], dict(params[1:])


def _basic_url_check(url: str | URL) -> bool:
    """Check whether a locator selects the existing remote-download path.

    :param url: The URL string or yarl.URL instance to check.
    :return: True for HTTPS or HTTP with the exact host ``localhost``.
        This is a scheme/localhost check, not full URL, host, or DNS validation.
        Outbound host restrictions are handled separately by the session.
    """
    if isinstance(url, URL):
        return url.scheme == "https" or (
            url.scheme == "http" and url.host == "localhost"
        )
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme == "https" or (
        parsed.scheme == "http" and parsed.hostname == "localhost"
    )


def _create_client(
    validator: OutboundHostValidator | None,
    client_session_kwargs: dict,
) -> aiohttp.ClientSession:
    """Create an HTTP session that the caller must close.

    :param validator: Optional session factory applying outbound policy when
        enabled. A disabled validator supplies an ordinary aiohttp session.
    :param client_session_kwargs: Session options, subject to the validator's
        allowlist when a validator is supplied.
    :return: A new session; use it as an async context manager. Redirects are
        handled by aiohttp, with per-hop URL checks when validation is enabled.
    """
    if validator is not None:
        return validator.client(client_session_kwargs)
    else:
        return aiohttp.ClientSession(**client_session_kwargs)
