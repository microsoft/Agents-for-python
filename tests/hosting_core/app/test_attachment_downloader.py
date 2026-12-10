# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import json
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from aiohttp import ClientResponse, ClientSession
from yarl import URL

from microsoft_agents.activity import (
    Activity,
    Attachment,
    ChannelAccount,
    ConversationAccount,
)
from microsoft_agents.hosting.core import TurnContext
from microsoft_agents.hosting.core.app._input.attachment_downloader import (
    AttachmentDownloader,
)
from microsoft_agents.hosting.core.app._input.m365_attachment_downloader import (
    M365AttachmentDownloader,
)
from microsoft_agents.hosting.core.security import OutboundHostValidator, _SSRFError


def _make_context(
    channel_id: str = "test", attachments: list[Attachment] | None = None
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
    return TurnContext(MagicMock(), activity)


class _FakeResponse:
    def __init__(self, status: int, content: bytes, content_type: str):
        self.status = status
        self._content = content
        self.headers = {"Content-Type": content_type}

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

    def get(self, url: str, **kwargs) -> _FakeResponse:
        if self._validator and not self._validator.is_allowed(url):
            raise _SSRFError(f"URL '{url}' is not allowed")
        self.requested_urls.append(url)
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


class TestAttachmentDownloaderChannelAndEmptyCases:
    @pytest.mark.asyncio
    async def test_returns_empty_list_for_teams_channel(self):
        downloader = AttachmentDownloader()
        context = _make_context(
            channel_id="msteams",
            attachments=[
                Attachment(
                    content_type="image/png", content_url="https://example.org/a.png"
                )
            ],
        )

        assert await downloader.download_files(context) == []

    @pytest.mark.asyncio
    async def test_returns_empty_list_when_no_attachments(self):
        downloader = AttachmentDownloader()
        context = _make_context(channel_id="test", attachments=None)

        assert await downloader.download_files(context) == []


class TestAttachmentDownloaderInlineContent:
    @pytest.mark.asyncio
    async def test_downloads_inline_content_as_json_bytes(self):
        downloader = AttachmentDownloader()
        attachment = Attachment(
            content_type="application/vnd.custom",
            content={"foo": "bar"},
            name="data.json",
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == bytes(json.dumps({"foo": "bar"}), "utf-8")
        assert files[0].content_type == "application/vnd.custom"
        assert files[0].filename == "data.json"


@pytest.mark.asyncio
@pytest.mark.parametrize("m365", [False, True])
@pytest.mark.parametrize(
    "redirect_url",
    ["http://localhost/file.txt", "https://excluded.example/file.txt"],
)
async def test_downloaders_reject_redirect_before_requesting_disallowed_target(
    monkeypatch, m365, redirect_url, caplog
):
    initial_url = "https://localhost/file.txt"
    redirect_response = Mock(spec=ClientResponse)
    redirect_response.status = 302
    redirect_response.method = "GET"
    redirect_response.headers = {"Location": redirect_url}
    redirect_response.url = URL(initial_url)
    redirect_response.cookies = {}
    redirect_response._raw_cookie_headers = ()
    transport = AsyncMock(return_value=redirect_response)

    def create_client(**kwargs):
        # Preserve real validation and redirect handling, replacing only transport.
        middlewares = (*kwargs.pop("middlewares"), transport)
        return ClientSession(middlewares=middlewares, **kwargs)

    monkeypatch.setattr(
        "microsoft_agents.hosting.core.security.outbound_host_validator.ClientSession",
        create_client,
    )
    validator = OutboundHostValidator(
        enabled=True,
        hosts=["localhost"],
        include_default_microsoft_hosts=False,
        allow_private_network_addresses=True,
    )
    if m365:
        downloader = M365AttachmentDownloader(
            connections=Mock(), host_validator=validator, use_anonymous=True
        )
    else:
        downloader = AttachmentDownloader(host_validator=validator)
    context = _make_context(
        channel_id="msteams" if m365 else "test",
        attachments=[Attachment(content_type="text/plain", content_url=initial_url)],
    )

    assert await downloader.download_files(context) == []
    transport.assert_awaited_once()
    assert transport.await_args.args[0].url == URL(initial_url)
    assert "Outbound host validation failed" in caplog.text


class TestAttachmentDownloaderRemoteContent:
    @pytest.mark.asyncio
    async def test_downloads_remote_file_and_returns_input_file(self, monkeypatch):
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = AttachmentDownloader()
        attachment = Attachment(
            content_type="text/plain",
            content_url="https://example.org/file.txt",
            name="file.txt",
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == b"file-bytes"
        assert files[0].content_type == "text/plain"
        assert files[0].content_url == "https://example.org/file.txt"
        assert files[0].filename == "file.txt"
        assert session.requested_urls == ["https://example.org/file.txt"]

    @pytest.mark.asyncio
    async def test_allows_http_localhost_urls_without_a_validator(self, monkeypatch):
        response = _FakeResponse(
            status=200, content=b"local-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = AttachmentDownloader()
        attachment = Attachment(
            content_type="text/plain", content_url="http://localhost:3000/file.txt"
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert session.requested_urls == ["http://localhost:3000/file.txt"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content_url",
        [
            "http://example.org/file.txt",
            "ftp://example.org/file.txt",
            "/relative/file.txt",
        ],
    )
    async def test_does_not_request_urls_that_fail_basic_validation(
        self, monkeypatch, content_url
    ):
        response = _FakeResponse(
            status=200, content=b"remote-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = AttachmentDownloader()
        attachment = Attachment(
            content_type="application/vnd.custom",
            content={"source": "inline"},
            content_url=content_url,
            name="data.json",
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == bytes(json.dumps({"source": "inline"}), "utf-8")
        assert session.requested_urls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content_url",
        [
            "https://localhost.evil.example/file.txt",
            "https://localhost@evil.example/file.txt",
        ],
    )
    async def test_forwards_urls_without_a_host_validator(
        self, monkeypatch, content_url
    ):
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = AttachmentDownloader()
        context = _make_context(
            attachments=[Attachment(content_type="text/plain", content_url=content_url)]
        )

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert session.requested_urls == [content_url]

    @pytest.mark.asyncio
    async def test_accepts_partial_content_response(self, monkeypatch):
        response = _FakeResponse(
            status=206, content=b"partial-bytes", content_type="text/plain"
        )
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = AttachmentDownloader()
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
        downloader = AttachmentDownloader()
        attachment = Attachment(
            content_type="image/jpeg", content_url="https://example.org/pic.jpg"
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert files[0].content_type == "image/png"

    @pytest.mark.asyncio
    async def test_returns_none_for_non_success_status(self, monkeypatch):
        response = _FakeResponse(status=404, content=b"", content_type="text/plain")
        session = _FakeSession(response)
        _patch_client_session(monkeypatch, session)
        downloader = AttachmentDownloader()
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
        downloader = AttachmentDownloader(host_validator=host_validator)
        attachment = Attachment(
            content_type="text/plain", content_url="https://evil.example.com/file.txt"
        )
        context = _make_context(attachments=[attachment])

        assert await downloader.download_files(context) == []
        assert session.requested_urls == []

    @pytest.mark.asyncio
    async def test_allows_permitted_hosts_when_host_validator_enabled(
        self, monkeypatch
    ):
        response = _FakeResponse(
            status=200, content=b"file-bytes", content_type="text/plain"
        )
        host_validator = OutboundHostValidator(enabled=True, hosts=["contoso.com"])
        session = _FakeSession(response, validator=host_validator)
        monkeypatch.setattr(host_validator, "client", lambda kwargs: session)
        downloader = AttachmentDownloader(host_validator=host_validator)
        attachment = Attachment(
            content_type="text/plain", content_url="https://contoso.com/file.txt"
        )
        context = _make_context(attachments=[attachment])

        files = await downloader.download_files(context)

        assert len(files) == 1
