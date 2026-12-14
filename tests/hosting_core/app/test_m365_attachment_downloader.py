# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import json
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from aiohttp import ClientConnectionError, ClientResponse, ClientSession
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

from microsoft_agents.activity import (
    Activity,
    Attachment,
    ChannelAccount,
    ConversationAccount,
)
from microsoft_agents.hosting.core import (
    AccessTokenProviderBase,
    ClaimsIdentity,
    Connections,
    TurnContext,
)
from microsoft_agents.hosting.core.app._input.m365_attachment_downloader import (
    M365AttachmentDownloader,
)
from microsoft_agents.hosting.core.security import OutboundHostValidator, _SSRFError


class _FakeTokenProvider(AccessTokenProviderBase):
    def __init__(self, name: str):
        self.name = name
        self.requested: tuple[str, list[str]] | None = None
        self.request_count = 0

    @property
    def configuration(self):
        return None

    async def get_access_token(
        self, resource_url: str, scopes: list[str], force_refresh: bool = False
    ) -> str:
        self.requested = (resource_url, scopes)
        self.request_count += 1
        return f"{self.name}-token"

    def get_token_credential(self):
        raise NotImplementedError()

    async def acquire_token_on_behalf_of(
        self, scopes: list[str], user_assertion: str
    ) -> str:
        return f"{self.name}-obo-token"


class _FakeConnections(Connections):
    def __init__(self, provider: AccessTokenProviderBase | None):
        self._provider = provider

    def get_connection(self, connection_name: str) -> AccessTokenProviderBase:
        if self._provider is None:
            raise ValueError("no connection configured")
        return self._provider

    def get_default_connection(self) -> AccessTokenProviderBase:
        return self._provider

    def get_token_provider(
        self, claims_identity, service_url
    ) -> AccessTokenProviderBase:
        return self._provider

    def get_token_provider_from_activity(
        self, claims_identity, activity
    ) -> AccessTokenProviderBase:
        return self._provider

    def get_default_connection_configuration(self):
        return None


def _make_claims_identity() -> ClaimsIdentity:
    return ClaimsIdentity(claims={"aud": "test-audience"}, authentication_type="test")


def _make_context(
    channel_id: str = "msteams",
    attachments: list[Attachment] | None = None,
    identity: ClaimsIdentity | None = None,
) -> TurnContext:
    kwargs = {}
    if attachments is not None:
        kwargs["attachments"] = attachments
    activity = Activity(
        type="message",
        id="1234",
        channel_id=channel_id,
        from_property=ChannelAccount(id="user", name="User Name"),
        recipient=ChannelAccount(id="bot", name="Bot Name"),
        conversation=ConversationAccount(id="convo", name="Convo Name"),
        service_url="https://example.org",
        **kwargs,
    )
    return TurnContext(
        MagicMock(),
        activity,
        identity=identity if identity is not None else _make_claims_identity(),
    )


class _FakeResponse:
    def __init__(self, status: int, content: bytes, content_type: str):
        self.status = status
        self._content = content
        self.headers = {"Content-Type": content_type}
        self.request_headers: dict | None = None

    async def read(self) -> bytes:
        return self._content

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *args) -> bool:
        return False


class _FakeSession:
    def __init__(
        self,
        response: _FakeResponse,
        validator: OutboundHostValidator | None = None,
    ):
        self._response = response
        self._validator = validator
        self.requested_urls: list[str] = []
        self.request_headers: list[dict[str, str]] = []

    def get(self, url: str, headers=None, **kwargs) -> _FakeResponse:
        if self._validator and not self._validator.is_allowed(url):
            raise _SSRFError(f"URL '{url}' is not allowed")
        self.requested_urls.append(url)
        self.request_headers.append(dict(headers or {}))
        self._response.request_headers = headers
        return self._response

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *args) -> bool:
        return False


def _patch_client_session(monkeypatch, session: _FakeSession) -> None:
    monkeypatch.setattr(
        "microsoft_agents.hosting.core.app._input._utils.aiohttp.ClientSession",
        lambda **kwargs: session,
    )


class TestM365AttachmentDownloaderSessionCredentials:
    @pytest.mark.parametrize(
        "headers_factory",
        [
            pytest.param(list, id="list"),
            pytest.param(tuple, id="tuple"),
            pytest.param(iter, id="iterator"),
            pytest.param(CIMultiDict, id="multidict"),
            pytest.param(
                lambda pairs: CIMultiDictProxy(CIMultiDict(pairs)),
                id="multidict-proxy",
            ),
        ],
    )
    def test_rejects_authorization_in_iterable_headers(self, headers_factory):
        headers = headers_factory(
            [
                ("X-Custom", "first"),
                ("aUtHoRiZaTiOn", "Bearer default-token"),
                ("X-Custom", "second"),
            ]
        )

        with pytest.raises(
            ValueError, match="Session-default authentication is not supported"
        ):
            M365AttachmentDownloader(
                connections=_FakeConnections(None),
                client_session_kwargs={"headers": headers},
            )

    @pytest.mark.parametrize(
        "headers_factory",
        [
            pytest.param(list, id="list"),
            pytest.param(tuple, id="tuple"),
            pytest.param(lambda pairs: (pair for pair in pairs), id="generator"),
            pytest.param(CIMultiDict, id="multidict"),
            pytest.param(
                lambda pairs: CIMultiDictProxy(CIMultiDict(pairs)),
                id="multidict-proxy",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_preserves_duplicate_headers_across_batches(
        self, monkeypatch, headers_factory
    ):
        expected_headers = [("X-Custom", "first"), ("X-Custom", "second")]
        received_headers = []
        session = _FakeSession(
            _FakeResponse(status=200, content=b"file", content_type="text/plain")
        )

        def create_session(**kwargs):
            received_headers.append(list(CIMultiDict(kwargs["headers"]).items()))
            return session

        monkeypatch.setattr(
            "microsoft_agents.hosting.core.app._input._utils.aiohttp.ClientSession",
            create_session,
        )
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(None),
            use_anonymous=True,
            client_session_kwargs={"headers": headers_factory(expected_headers)},
        )
        context = _make_context(
            attachments=[
                Attachment(
                    content_type="text/plain", content_url="https://example.org/file"
                )
            ]
        )

        assert len(await downloader.download_files(context)) == 1
        assert len(await downloader.download_files(context)) == 1
        assert received_headers == [expected_headers, expected_headers]

    def test_accepts_none_headers(self):
        M365AttachmentDownloader(
            connections=_FakeConnections(None),
            client_session_kwargs={"headers": None},
        )

    @pytest.mark.parametrize("use_anonymous", [False, True])
    @pytest.mark.parametrize(
        "session_kwargs",
        [
            {"headers": {"Authorization": "Bearer default-token"}},
            {"headers": {"authorization": "Bearer default-token"}},
            {"headers": {"aUtHoRiZaTiOn": "Bearer default-token"}},
            {"auth": object()},
        ],
    )
    def test_rejects_session_default_credentials(self, use_anonymous, session_kwargs):
        with pytest.raises(
            ValueError, match="Session-default authentication is not supported"
        ):
            M365AttachmentDownloader(
                connections=_FakeConnections(None),
                use_anonymous=use_anonymous,
                client_session_kwargs=session_kwargs,
            )

    @pytest.mark.asyncio
    async def test_preserves_non_auth_session_options(self, monkeypatch):
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        create_session = Mock(return_value=session)
        monkeypatch.setattr(
            "microsoft_agents.hosting.core.app._input._utils.aiohttp.ClientSession",
            create_session,
        )
        session_kwargs = {"headers": {"X-Custom": "value"}, "auth": None}
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(None),
            use_anonymous=True,
            client_session_kwargs=session_kwargs,
        )
        context = _make_context(
            attachments=[
                Attachment(
                    content_type="text/plain", content_url="https://example.org/file"
                )
            ]
        )

        assert len(await downloader.download_files(context)) == 1
        create_session.assert_called_once_with(**session_kwargs)
        assert session.request_headers == [{}]


class TestM365AttachmentDownloaderChannelAndValidation:
    @pytest.mark.asyncio
    async def test_raises_when_context_has_no_identity(self):
        downloader = M365AttachmentDownloader(connections=_FakeConnections(None))
        activity = Activity(
            type="message",
            id="1234",
            channel_id="msteams",
            from_property=ChannelAccount(id="user", name="User Name"),
            recipient=ChannelAccount(id="bot", name="Bot Name"),
            conversation=ConversationAccount(id="convo", name="Convo Name"),
            service_url="https://example.org",
            attachments=[
                Attachment(
                    content_type="text/plain",
                    content_url="https://example.org/file.txt",
                )
            ],
        )
        context = TurnContext(MagicMock(), activity, identity=None)

        with pytest.raises(ValueError):
            await downloader.download_files(context)

    @pytest.mark.asyncio
    async def test_returns_empty_list_for_non_m365_channel_without_identity(self):
        downloader = M365AttachmentDownloader(connections=_FakeConnections(None))
        activity = Activity(
            type="message",
            channel_id="webchat",
            attachments=[
                Attachment(
                    content_type="text/plain",
                    content_url="https://example.org/file.txt",
                )
            ],
        )
        context = TurnContext(MagicMock(), activity, identity=None)

        assert await downloader.download_files(context) == []

    @pytest.mark.asyncio
    async def test_returns_empty_list_for_no_attachments_without_identity(self):
        downloader = M365AttachmentDownloader(connections=_FakeConnections(None))
        activity = Activity(type="message", channel_id="msteams")
        context = TurnContext(MagicMock(), activity, identity=None)

        assert await downloader.download_files(context) == []

    @pytest.mark.asyncio
    async def test_returns_empty_list_for_non_teams_channel(self):
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p"))
        )
        context = _make_context(
            channel_id="webchat",
            attachments=[
                Attachment(
                    content_type="image/png", content_url="https://example.org/a.png"
                )
            ],
        )

        assert await downloader.download_files(context) == []

    @pytest.mark.asyncio
    async def test_allows_m365_copilot_channel(self, monkeypatch):
        response = _FakeResponse(
            status=200, content=b"bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
        )
        context = _make_context(
            channel_id="msteams:COPILOT",
            attachments=[
                Attachment(
                    content_type="text/plain", content_url="https://example.org/a.txt"
                )
            ],
        )

        files = await downloader.download_files(context)

        assert len(files) == 1

    @pytest.mark.asyncio
    async def test_returns_empty_list_when_no_attachments(self):
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p"))
        )
        context = _make_context(attachments=None)

        assert await downloader.download_files(context) == []

    @pytest.mark.asyncio
    async def test_filters_out_html_attachments(self):
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p"))
        )
        context = _make_context(
            attachments=[Attachment(content_type="text/html", content="<p>hi</p>")]
        )

        assert await downloader.download_files(context) == []


class TestM365AttachmentDownloaderInlineContent:
    @pytest.mark.asyncio
    async def test_downloads_inline_content_as_json_bytes(self):
        connections = Mock(spec=Connections)
        downloader = M365AttachmentDownloader(connections=connections)
        attachment = Attachment(
            content_type="application/vnd.custom",
            content={"foo": "bar"},
            name="data.json",
        )
        context = _make_context(attachments=[attachment])
        context = TurnContext(context.adapter, context.activity, identity=None)

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == bytes(json.dumps({"foo": "bar"}), "utf-8")
        assert files[0].filename == "data.json"
        connections.get_token_provider_from_activity.assert_not_called()
        connections.get_connection.assert_not_called()


class TestM365AttachmentDownloaderRemoteContent:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("pre_authorized", [False, True])
    @pytest.mark.parametrize("validation_enabled", [False, True])
    @pytest.mark.parametrize("redirect_status", [302, 307, 308])
    @pytest.mark.parametrize(
        "cdn_url",
        [
            "https://cdn.example.org/file.txt",
            "https://files.example.org:8443/file.txt",
        ],
        ids=["different-host", "different-port"],
    )
    async def test_redirects_do_not_add_or_restore_bearer_credentials(
        self, monkeypatch, pre_authorized, validation_enabled, redirect_status, cdn_url
    ):
        """Drive aiohttp redirects with synthetic responses, with or without policy.

        Cross-host/port hops strip bearers, including when returning to the
        initial origin. Preauthorized requests remain unauthenticated throughout.
        """
        initial_url = "https://files.example.org/file.txt"
        final_url = "https://files.example.org/final.txt"
        responses = []
        for url, location in [(initial_url, cdn_url), (cdn_url, final_url)]:
            response = MagicMock(spec=ClientResponse)
            response.status = redirect_status
            response.method = "GET"
            response.url = URL(url)
            response.headers = {"Location": location}
            response.cookies = {}
            response._raw_cookie_headers = ()
            responses.append(response)

        final_response = MagicMock(spec=ClientResponse)
        final_response.status = 200
        final_response.headers = {"Content-Type": "text/plain"}
        final_response.cookies = {}
        final_response._raw_cookie_headers = ()
        final_response.connection = None
        final_response.read = AsyncMock(return_value=b"redirected-file")
        final_response.__aenter__.return_value = final_response
        final_response.__aexit__.return_value = False
        responses.append(final_response)
        transport = AsyncMock(side_effect=responses)

        def create_client(**kwargs):
            middlewares = (*kwargs.pop("middlewares", ()), transport)
            return ClientSession(middlewares=middlewares, **kwargs)

        session_module = (
            "microsoft_agents.hosting.core.security.outbound_host_validator"
            if validation_enabled
            else "microsoft_agents.hosting.core.app._input._utils.aiohttp"
        )
        monkeypatch.setattr(f"{session_module}.ClientSession", create_client)
        provider = _FakeTokenProvider("p")
        connections = _FakeConnections(provider)
        validator = (
            OutboundHostValidator(
                enabled=True,
                hosts=["example.org"],
                include_default_microsoft_hosts=False,
            )
            if validation_enabled
            else None
        )
        downloader = M365AttachmentDownloader(
            connections=connections, host_validator=validator
        )
        attachment = Attachment(
            content_type="text/plain",
            content_url=initial_url,
            content={"downloadUrl": initial_url} if pre_authorized else None,
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == b"redirected-file"
        requests = [call.args[0] for call in transport.await_args_list]
        assert [str(request.url) for request in requests] == [
            initial_url,
            cdn_url,
            final_url,
        ]
        assert [request.headers.get("Authorization") for request in requests] == [
            None if pre_authorized else "Bearer p-token",
            None,
            None,
        ]
        assert provider.request_count == (0 if pre_authorized else 1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use_anonymous", [False, True])
    async def test_signed_download_needs_neither_identity_nor_connection(
        self, monkeypatch, use_anonymous
    ):
        session = _FakeSession(
            _FakeResponse(status=200, content=b"signed-file", content_type="text/plain")
        )
        _patch_client_session(monkeypatch, session)
        connections = Mock(spec=Connections)
        downloader = M365AttachmentDownloader(
            connections=connections,
            token_provider_name="unused-connection",
            use_anonymous=use_anonymous,
        )
        attachment = Attachment(
            content_type="application/vnd.microsoft.teams.file.download.info",
            content={"downloadUrl": "https://example.org/signed"},
            name="file.txt",
        )
        context = _make_context(attachments=[attachment])
        context = TurnContext(context.adapter, context.activity, identity=None)

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == b"signed-file"
        assert files[0].filename == "file.txt"
        assert session.requested_urls == ["https://example.org/signed"]
        assert session.request_headers == [{}]
        connections.get_connection.assert_not_called()
        connections.get_token_provider_from_activity.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("signed_first", [False, True])
    async def test_mixed_batches_isolate_headers_and_cache_token_per_batch(
        self, monkeypatch, signed_first
    ):
        session = _FakeSession(
            _FakeResponse(status=200, content=b"file-bytes", content_type="text/plain")
        )
        _patch_client_session(monkeypatch, session)
        provider = _FakeTokenProvider("p")
        downloader = M365AttachmentDownloader(connections=_FakeConnections(provider))
        signed = Attachment(
            content_type="text/plain",
            content={"downloadUrl": "https://example.org/signed"},
        )
        authenticated = Attachment(
            content_type="text/plain", content_url="https://example.org/authenticated"
        )
        attachments = (
            [signed, authenticated, authenticated]
            if signed_first
            else [authenticated, authenticated, signed]
        )
        context = _make_context(attachments=attachments)
        bearer = {"Authorization": "Bearer p-token"}
        expected_headers = (
            [{}, bearer, bearer] if signed_first else [bearer, bearer, {}]
        )
        expected_urls = (
            ["https://example.org/signed"] + ["https://example.org/authenticated"] * 2
            if signed_first
            else ["https://example.org/authenticated"] * 2
            + ["https://example.org/signed"]
        )

        assert len(await downloader.download_files(context)) == 3
        assert provider.request_count == 1
        assert session.request_headers == expected_headers
        assert session.requested_urls == expected_urls

        assert len(await downloader.download_files(context)) == 3
        assert provider.request_count == 2
        assert session.request_headers == expected_headers * 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403, 404, 500])
    async def test_failed_signed_download_does_not_retry_content_url(
        self, monkeypatch, status
    ):
        """HTTP failures on a signed URL never retry the authenticated content_url."""
        session = _FakeSession(
            _FakeResponse(status=status, content=b"", content_type="text/plain")
        )
        _patch_client_session(monkeypatch, session)
        connections = Mock(spec=Connections)
        downloader = M365AttachmentDownloader(connections=connections)
        context = _make_context(
            attachments=[
                Attachment(
                    content_type="text/plain",
                    content_url="https://example.org/fallback",
                    content={"downloadUrl": "https://example.org/expired"},
                )
            ]
        )

        assert await downloader.download_files(context) == []
        assert session.requested_urls == ["https://example.org/expired"]
        assert session.request_headers == [{}]
        connections.get_token_provider_from_activity.assert_not_called()

    @pytest.mark.asyncio
    async def test_signed_transport_error_propagates_without_authenticated_retry(
        self, monkeypatch
    ):
        """Propagate signed-download connection errors without acquiring credentials."""
        session = _FakeSession(
            _FakeResponse(status=200, content=b"", content_type="text/plain")
        )
        get = Mock(side_effect=ClientConnectionError("download disconnected"))
        monkeypatch.setattr(session, "get", get)
        _patch_client_session(monkeypatch, session)
        provider = _FakeTokenProvider("p")
        downloader = M365AttachmentDownloader(connections=_FakeConnections(provider))
        context = _make_context(
            attachments=[
                Attachment(
                    content_type="text/plain",
                    content_url="https://example.org/fallback",
                    content={"downloadUrl": "https://example.org/signed"},
                )
            ]
        )

        with pytest.raises(ClientConnectionError, match="download disconnected"):
            await downloader.download_files(context)

        get.assert_called_once_with("https://example.org/signed", headers={})
        assert provider.request_count == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("validation_enabled", [False, True])
    @pytest.mark.parametrize(
        "download_url",
        [
            "https://example.org/real-download",
            "https://external-tenant.blob.core.windows.net/file.txt",
            "https://external-tenant.sharepoint.com/file.txt",
        ],
        ids=["arbitrary-https", "azure-blob", "sharepoint"],
    )
    async def test_downloads_remote_file_using_download_url_from_content(
        self, monkeypatch, download_url, validation_enabled
    ):
        """Prefer signed URLs without acquiring or attaching a bearer token.

        Cover arbitrary HTTPS and explicitly allowed customer storage hosts
        with host validation both enabled and omitted.
        """
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        validator = (
            OutboundHostValidator(enabled=True, hosts=[URL(download_url).host])
            if validation_enabled
            else None
        )
        session = _FakeSession(response, validator=validator)
        if validator is not None:
            monkeypatch.setattr(validator, "client", lambda kwargs: session)
        else:
            _patch_client_session(monkeypatch, session)
        token_provider = _FakeTokenProvider("p")
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(token_provider), host_validator=validator
        )
        attachment = Attachment(
            content_type="text/plain",
            content_url="https://example.org/file.txt",
            content={"downloadUrl": download_url},
            name="file.txt",
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == b"file-bytes"
        assert files[0].content_url == "https://example.org/file.txt"
        assert session.requested_urls == [download_url]
        assert session.request_headers == [{}]
        assert token_provider.request_count == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pre_authorized", [False, True])
    @pytest.mark.parametrize(
        "download_url",
        [
            "https://external-tenant.blob.core.windows.net/file.txt",
            "https://external-tenant.sharepoint.com/file.txt",
        ],
        ids=["azure-blob", "sharepoint"],
    )
    async def test_default_host_policy_rejects_customer_storage_downloads(
        self, monkeypatch, download_url, pre_authorized
    ):
        validator = OutboundHostValidator(enabled=True)
        session = _FakeSession(
            _FakeResponse(status=200, content=b"file", content_type="text/plain"),
            validator=validator,
        )
        monkeypatch.setattr(validator, "client", lambda kwargs: session)
        provider = _FakeTokenProvider("p")
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(provider), host_validator=validator
        )
        attachment = Attachment(
            content_type="text/plain",
            content_url=(
                "https://graph.microsoft.com/fallback"
                if pre_authorized
                else download_url
            ),
            content={"downloadUrl": download_url} if pre_authorized else None,
        )

        assert (
            await downloader.download_files(_make_context(attachments=[attachment]))
            == []
        )
        assert session.requested_urls == []
        assert session.request_headers == []
        if pre_authorized:
            assert provider.request_count == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content",
        [
            {"someOtherKey": "value"},
            {"downloadUrl": ""},
            {"downloadUrl": None},
            {"downloadUrl": 42},
            {"downloadUrl": []},
        ],
        ids=["missing", "empty", "null", "number", "list"],
    )
    async def test_falls_back_to_content_url_when_download_url_missing(
        self, monkeypatch, content
    ):
        """Missing, empty, or non-string downloadUrl uses authenticated content_url."""
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
        )
        attachment = Attachment(
            content_type="text/plain",
            content_url="https://example.org/file.txt",
            content=content,
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert session.requested_urls == ["https://example.org/file.txt"]
        assert session.request_headers == [{"Authorization": "Bearer p-token"}]

    @pytest.mark.asyncio
    async def test_allows_http_localhost_content_urls(self, monkeypatch):
        response = _FakeResponse(
            status=200, content=b"local-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
        )
        attachment = Attachment(
            content_type="text/plain",
            content_url="http://localhost:3000/file.txt",
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert session.requested_urls == ["http://localhost:3000/file.txt"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "download_url",
        [
            "http://example.org/file.txt",
            "http://localhost:3000/file.txt",
            "ftp://example.org/file.txt",
            "/relative/file.txt",
            "https:///file.txt",
            "https://[invalid/file.txt",
            "https://example.org:invalid/file.txt",
            "https://localhost@evil.example/file.txt",
            "https://user:password@example.org/file.txt",
        ],
    )
    async def test_rejects_invalid_pre_authorized_urls_without_fallback(
        self, monkeypatch, download_url, caplog
    ):
        """Non-HTTPS, malformed, or userinfo-bearing signed URLs never fall back."""
        response = _FakeResponse(
            status=200, content=b"remote-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
        )
        content = {"downloadUrl": download_url, "source": "inline"}
        attachment = Attachment(
            content_type="application/vnd.custom",
            content_url="https://example.org/file.txt",
            content=content,
            name="data.json",
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert files == []
        assert session.requested_urls == []
        assert "invalid pre-authorized download URL" in caplog.text

    @pytest.mark.asyncio
    async def test_forwards_download_urls_without_a_host_validator(self, monkeypatch):
        download_url = "https://localhost.evil.example/file.txt"
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
        )
        attachment = Attachment(
            content_type="text/plain",
            content_url="https://example.org/file.txt",
            content={"downloadUrl": download_url},
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert session.requested_urls == [download_url]

    @pytest.mark.asyncio
    async def test_accepts_partial_content_response(self, monkeypatch):
        response = _FakeResponse(
            status=206, content=b"partial-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
        )
        context = _make_context(
            attachments=[
                Attachment(
                    content_type="text/plain",
                    content_url="https://example.org/file.txt",
                )
            ]
        )

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == b"partial-bytes"

    @pytest.mark.asyncio
    async def test_normalizes_image_content_type_to_png(self, monkeypatch):
        response = _FakeResponse(
            status=200, content=b"\x89PNG", content_type="image/jpeg"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
        )
        attachment = Attachment(
            content_type="image/jpeg", content_url="https://example.org/pic.jpg"
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert files[0].content_type == "image/png"

    @pytest.mark.asyncio
    async def test_returns_none_entry_for_failed_status(self, monkeypatch):
        response = _FakeResponse(status=404, content=b"", content_type="text/plain")
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
        )
        attachment = Attachment(
            content_type="text/plain", content_url="https://example.org/missing.txt"
        )
        context = _make_context(attachments=[attachment])

        assert await downloader.download_files(context) == []

    @pytest.mark.asyncio
    async def test_skips_disallowed_hosts_when_host_validator_enabled(
        self, monkeypatch
    ):
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        host_validator = OutboundHostValidator(enabled=True, hosts=["contoso.com"])
        session = _FakeSession(response, validator=host_validator)
        monkeypatch.setattr(host_validator, "client", lambda kwargs: session)
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(_FakeTokenProvider("p")),
            host_validator=host_validator,
        )
        attachment = Attachment(
            content_type="text/plain",
            content_url="https://example.org/file.txt",
            content={"downloadUrl": "https://evil.example.com/relay"},
        )
        context = _make_context(attachments=[attachment])

        assert await downloader.download_files(context) == []
        assert session.requested_urls == []

    @pytest.mark.asyncio
    async def test_uses_anonymous_mode_without_requesting_token(self, monkeypatch):
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        token_provider = _FakeTokenProvider("p")
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(token_provider),
            use_anonymous=True,
        )
        attachment = Attachment(
            content_type="text/plain", content_url="https://example.org/file.txt"
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert token_provider.requested is None
        assert session.request_headers == [{}]

    @pytest.mark.asyncio
    async def test_uses_named_token_provider_when_configured(self, monkeypatch):
        named_provider = _FakeTokenProvider("named")
        session = _FakeSession(
            _FakeResponse(status=200, content=b"bytes", content_type="text/plain")
        )
        _patch_client_session(monkeypatch, session)
        scopes = ["configured-scope"]
        downloader = M365AttachmentDownloader(
            connections=_FakeConnections(named_provider),
            token_provider_name="named-connection",
            scopes=scopes,
        )
        attachment = Attachment(
            content_type="text/plain", content_url="https://example.org/file.txt"
        )
        context = _make_context(attachments=[attachment])

        await downloader.download_files(context)

        assert named_provider.requested == ("https://api.botframework.com", scopes)
        assert session.request_headers == [{"Authorization": "Bearer named-token"}]

    @pytest.mark.asyncio
    async def test_missing_named_provider_falls_back_to_activity_provider(
        self, monkeypatch
    ):
        """An unresolved named connection falls back to the activity token provider."""
        provider = _FakeTokenProvider("p")
        connections = Mock(spec=Connections)
        connections.get_connection.side_effect = ValueError("unknown connection")
        connections.get_token_provider_from_activity.return_value = provider
        session = _FakeSession(
            _FakeResponse(status=200, content=b"file", content_type="text/plain")
        )
        _patch_client_session(monkeypatch, session)
        downloader = M365AttachmentDownloader(
            connections=connections, token_provider_name="missing"
        )
        context = _make_context(
            attachments=[
                Attachment(
                    content_type="text/plain", content_url="https://example.org/file"
                )
            ]
        )

        assert len(await downloader.download_files(context)) == 1
        connections.get_connection.assert_called_once_with("missing")
        connections.get_token_provider_from_activity.assert_called_once_with(
            context.identity, context.activity
        )
        assert provider.request_count == 1
        assert session.request_headers == [{"Authorization": "Bearer p-token"}]

    @pytest.mark.asyncio
    async def test_raises_when_no_token_provider_can_be_resolved(self):
        downloader = M365AttachmentDownloader(connections=_FakeConnections(None))
        attachment = Attachment(
            content_type="text/plain", content_url="https://example.org/file.txt"
        )
        context = _make_context(attachments=[attachment])

        with pytest.raises(RuntimeError):
            await downloader.download_files(context)
