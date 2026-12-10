# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import json
import logging
import warnings

from typing import Any, Awaitable, Callable

import aiohttp
from multidict import CIMultiDict

from microsoft_agents.activity import (
    Attachment,
    Channels,
)

from microsoft_agents.hosting.core.authorization import (
    AccessTokenProviderBase,
    Connections,
)
from microsoft_agents.hosting.core.turn_context import TurnContext
from microsoft_agents.hosting.core.security import (
    OutboundHostValidator,
    _SSRFError,
    _try_create_url,
)

from .input_file import InputFileDownloader, InputFile
from ._utils import (
    _basic_url_check,
    _create_client,
    _parse_content_type,
)

logger = logging.getLogger(__name__)


class M365AttachmentDownloader(InputFileDownloader):
    """Resolve Teams and M365 Copilot attachments into input files.

    Non-empty string ``content.downloadUrl`` values select pre-authorized,
    HTTPS-only downloads without acquiring or attaching a bearer token. Other
    remote downloads use the configured connection unless ``use_anonymous`` is
    enabled. The token is acquired lazily and reused within one download batch.

    HTML attachments are ignored. Attachments without a usable remote locator
    are returned as JSON-serialized inline content. A selected pre-authorized
    URL that fails validation or download is skipped without trying another URL.

    Redirect handling is provided by aiohttp. When an enabled host validator is
    supplied, its URL and resolved-address checks also apply to downloads.
    """

    def __init__(
        self,
        connections: Connections,
        host_validator: OutboundHostValidator | None = None,
        *,
        client_session_kwargs: dict[str, Any] | None = None,
        token_provider_name: str = "",
        use_anonymous: bool = False,
        scopes: list[str] | None = None,
        client_factory: Any = None,
    ):
        """Configure attachment downloads and per-request credentials.

        :param connections: Connections used to resolve authenticated downloads.
        :param host_validator: Optional outbound URL and network-address policy.
        :param client_session_kwargs: Options for the owned aiohttp session.
            Authorization headers and non-None ``auth`` are not supported;
            credentials are selected separately for each attachment. A supplied
            host validator also restricts which session options are accepted.
        :param token_provider_name: Preferred connection name; if unavailable,
            resolve the provider from the turn identity and activity.
        :param use_anonymous: Download without acquiring or attaching a bearer
            token. Pre-authorized downloads do this regardless of the setting.
        :param scopes: Scopes passed to the provider for the outgoing audience.
        :param client_factory: Deprecated and ignored; emits a warning.
        :raises ValueError: If session-default authentication is configured.
        """

        if client_factory is not None:
            warnings.warn(
                "The 'client_factory' parameter is deprecated and will be ignored.",
                DeprecationWarning,
                stacklevel=2,
            )

        self._connections = connections
        self._host_validator = host_validator
        self._client_session_kwargs = client_session_kwargs or {}

        self._token_provider_name = token_provider_name
        self._use_anonymous = use_anonymous
        self._scopes = scopes or []

        self._validate()

    def _validate(self) -> None:
        """Reject default authentication and retain reusable session headers."""
        raw_headers = self._client_session_kwargs.get("headers")
        if raw_headers is not None:
            headers = CIMultiDict(raw_headers)
            if "Authorization" in headers:
                raise ValueError("Session-default authentication is not supported")
            self._client_session_kwargs["headers"] = headers
        if self._client_session_kwargs.get("auth") is not None:
            raise ValueError("Session-default authentication is not supported")

    async def download_files(self, context: TurnContext) -> list[InputFile]:
        """Resolve non-HTML attachments using a session owned by this batch.

        :param context: The turn supplying attachments and, when needed, identity.
        :return: Successfully resolved files, in attachment order, or an empty
            list for unsupported channels or when no files are resolved.
        :raises ValueError: If an authenticated download has no usable identity.
        :raises RuntimeError: If no token provider can be resolved when needed.
        """

        if context.activity.channel_id not in (
            Channels.ms_teams,
            Channels.m365_copilot,
        ):
            return []

        attachments: list[Attachment] = context.activity.attachments or []

        attachments = [
            att for att in attachments if not att.content_type.startswith("text/html")
        ]

        if not attachments:
            return []

        token: str | None = None

        async def credential() -> str:
            nonlocal token
            if token is None:
                token = await self._get_token(context)
            return token

        async with _create_client(
            self._host_validator, self._client_session_kwargs
        ) as client:
            files: list[InputFile] = []
            for att in attachments:
                file = await self._get_file(
                    client,
                    att,
                    credential,
                )
                if file:
                    files.append(file)
        return files

    async def _get_file(
        self,
        client: aiohttp.ClientSession,
        attachment: Attachment,
        credential: Callable[[], Awaitable[str]],
    ) -> InputFile | None:
        """Select a locator and credentials, or serialize inline content.

        :param client: The batch's HTTP session.
        :param attachment: The attachment to resolve.
        :param credential: Lazy, batch-cached access-token callback, invoked only
            for authenticated content-URL downloads.
        :return: The resolved file, or None if a selected download is rejected
            or unsuccessful.
        """
        pre_auth_download_url = self._get_pre_authorized_url(attachment)
        download_url = attachment.content_url
        headers: dict = {}

        if pre_auth_download_url:
            download_url = pre_auth_download_url
            url = _try_create_url(pre_auth_download_url)

            if (
                url is None
                or url.scheme != "https"
                or not url.host
                or url.user is not None
                or url.password is not None
            ):
                logger.warning(
                    "Attachment skipped: invalid pre-authorized download URL."
                )
                return None
            headers = {}
        else:
            if attachment.content_url and _basic_url_check(attachment.content_url):
                download_url = attachment.content_url
                url = _try_create_url(download_url)
            else:
                content = bytes(json.dumps(attachment.content), "utf-8")
                return InputFile(
                    content=content,
                    content_type=attachment.content_type,
                    content_url=attachment.content_url,
                    filename=attachment.name,
                )

            if not self._use_anonymous:
                access_token = await credential()
                headers = {"Authorization": f"Bearer {access_token}"}

        return await self._download_file(
            client,
            attachment,
            download_url,
            headers,
        )

    async def _download_file(
        self,
        client: aiohttp.ClientSession,
        attachment: Attachment,
        download_url: str,
        headers: dict,
    ) -> InputFile | None:
        """Fetch a selected URL using only the supplied per-request headers.

        Session defaults still apply. The constructor rejects session-default
        authentication so signed and anonymous requests do not inherit it.
        HTTP failures, missing content types, and host-policy refusals are skipped;
        other transport errors propagate.
        """
        name = attachment.name
        try:
            async with client.get(
                download_url,
                headers=headers,
            ) as response:
                if not (200 <= response.status < 300):
                    return None
                content = await response.read()
                result = _parse_content_type(response.headers.get("Content-Type", ""))
                if result is None:
                    return None
                content_type, _ = result
                if content_type.startswith("image/"):
                    content_type = "image/png"

                return InputFile(
                    content=content,
                    content_type=content_type,
                    content_url=attachment.content_url,
                    filename=name,
                )
        except _SSRFError:
            logger.warning(
                "Outbound host validation failed for an attachment download URL."
            )
            return None

    async def _get_token(self, context: TurnContext) -> str:
        """Acquire a token for the turn's outgoing audience and configured scopes."""
        if not context.identity:
            raise ValueError("No valid context identity found.")

        outgoing_audience_claim = context.identity.get_outgoing_audience_claim()
        if not outgoing_audience_claim:
            raise ValueError("No valid outgoing App ID found.")

        token_provider = self._get_token_provider(context)
        if not token_provider:
            raise RuntimeError("No valid token provider found.")
        return await token_provider.get_access_token(
            outgoing_audience_claim, self._scopes
        )

    def _get_token_provider(
        self, context: TurnContext
    ) -> AccessTokenProviderBase | None:
        """Resolve the preferred connection, falling back to activity selection.

        :raises RuntimeError: If neither path supplies a provider.
        """
        token_provider: AccessTokenProviderBase | None = None
        if self._token_provider_name:
            try:
                token_provider = self._connections.get_connection(
                    self._token_provider_name
                )
            except ValueError:
                pass
        if not token_provider:
            token_provider = self._connections.get_token_provider_from_activity(
                context.identity, context.activity
            )
        if not token_provider:
            raise RuntimeError("No valid token provider found.")
        return token_provider

    def _get_pre_authorized_url(self, attachment: Attachment) -> str | None:
        """Read a string download locator without validating or authorizing it.

        :param attachment: The Attachment instance.
        :return: The string ``downloadUrl`` value, including an empty string, or
            None if the content is not a dictionary or its value is not a string.
        """
        if not isinstance(attachment.content, dict):
            return None

        download_url = attachment.content.get("downloadUrl", None)

        if not isinstance(download_url, str):
            return None

        return download_url
