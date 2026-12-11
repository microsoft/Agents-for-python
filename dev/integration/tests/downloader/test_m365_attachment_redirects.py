# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import ipaddress
import ssl
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import (
    NonHttpUrlRedirectClientError,
    TCPConnector,
    TooManyRedirects,
    web,
)
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from microsoft_agents.activity import Activity, Attachment, Channels
from microsoft_agents.activity.config import Configuration
from microsoft_agents.hosting.aiohttp import CloudAdapter
from microsoft_agents.hosting.core import (
    AnonymousTokenProvider,
    ClaimsIdentity,
    ConnectionManager,
    OutboundHostValidator,
    TurnContext,
)
from microsoft_agents.hosting.core.app import (
    AttachmentDownloader,
    M365AttachmentDownloader,
)
from microsoft_agents.hosting.core.connector.client._base_client import _BaseClient
from microsoft_agents.hosting.core.header_propagation import (
    HeaderPropagationContext,
    HeaderValueProvider,
)
from microsoft_agents.hosting.core.security import _SSRFError


class _LocalTokenProvider(AnonymousTokenProvider):
    def __init__(self):
        self.request_count = 0

    async def get_access_token(
        self, resource_url: str, scopes: list[str], force_refresh: bool = False
    ) -> str:
        self.request_count += 1
        return "TEST_ACCESS_TOKEN"


class _LocalHeaderProvider(HeaderValueProvider):
    def __init__(self):
        self.turn = "first"

    def get_headers(self) -> dict[str, str]:
        return {"X-Turn": self.turn, "X-Override": "propagated"}


@pytest.fixture
def local_connections():
    provider = _LocalTokenProvider()
    connections = ConnectionManager(
        provider_factory=lambda config: provider,
        config=Configuration({"connections": {"SERVICE_CONNECTION": {"settings": {}}}}),
    )
    return connections, provider


@pytest.fixture(scope="module")
def redirect_ssl_contexts(tmp_path_factory):
    directory = tmp_path_factory.mktemp("attachment-redirect-tls")
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    certificate_path = directory / "localhost.pem"
    key_path = directory / "localhost-key.pem"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(certificate_path, key_path)
    client_context = ssl.create_default_context(cafile=str(certificate_path))
    return server_context, client_context


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credential_mode", ["authenticated", "anonymous", "preauthorized"]
)
@pytest.mark.parametrize("redirect_status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    ("cross_origin_host", "cross_origin_scheme"),
    [
        ("localhost", "https"),
        ("127.0.0.1", "https"),
        ("localhost", "http"),
    ],
    ids=["different-port", "different-host", "https-to-http"],
)
async def test_real_https_redirects_strip_bearer_without_restoring_it(
    redirect_ssl_contexts,
    local_connections,
    credential_mode,
    redirect_status,
    cross_origin_host,
    cross_origin_scheme,
):
    """Exercise real redirects across statuses, credential modes, and origins.

    Bearers survive same-origin hops but never return within a redirect chain
    after crossing origins. A fresh request still authenticates independently;
    anonymous and preauthorized downloads never acquire a token.
    """
    server_context, client_context = redirect_ssl_contexts
    requests: list[tuple[str, str | None]] = []
    initial_app = web.Application()
    other_app = web.Application()
    initial_server = TestServer(initial_app, host="localhost", scheme="https")
    other_server = TestServer(
        other_app, host=cross_origin_host, scheme=cross_origin_scheme
    )

    async def redirect(request: web.Request) -> web.Response:
        requests.append((str(request.url), request.headers.get("Authorization")))
        if request.path == "/start":
            location = "/same-origin"
        elif request.path == "/same-origin":
            location = str(other_server.make_url("/cross-origin"))
        else:
            location = str(initial_server.make_url("/final"))
        return web.Response(status=redirect_status, headers={"Location": location})

    async def download(request: web.Request) -> web.Response:
        requests.append((str(request.url), request.headers.get("Authorization")))
        return web.Response(body=b"redirected-file", content_type="text/plain")

    initial_app.router.add_get("/start", redirect)
    initial_app.router.add_get("/same-origin", redirect)
    initial_app.router.add_get("/final", download)
    initial_app.router.add_get("/fresh", download)
    other_app.router.add_get("/cross-origin", redirect)

    async with AsyncExitStack() as stack:
        for server in (initial_server, other_server):
            stack.push_async_callback(server.close)
            await server.start_server(
                ssl=(
                    server_context
                    if server is initial_server or cross_origin_scheme == "https"
                    else None
                )
            )

        connections, provider = local_connections
        initial_url = str(initial_server.make_url("/start"))
        attachment = Attachment(
            content_type="text/plain",
            content_url=initial_url,
            content=(
                {"downloadUrl": initial_url}
                if credential_mode == "preauthorized"
                else None
            ),
            name="file.txt",
        )
        fresh_url = str(initial_server.make_url("/fresh"))
        fresh_attachment = Attachment(
            content_type="text/plain",
            content_url=fresh_url,
            content=(
                {"downloadUrl": fresh_url}
                if credential_mode == "preauthorized"
                else None
            ),
            name="fresh.txt",
        )
        context = TurnContext(
            CloudAdapter(connection_manager=connections),
            Activity(
                type="message",
                channel_id=Channels.ms_teams,
                attachments=[attachment, fresh_attachment],
            ),
            identity=ClaimsIdentity(
                claims={"aud": "test-audience"}, authentication_type="test"
            ),
        )
        downloader = M365AttachmentDownloader(
            connections=connections,
            token_provider_name="SERVICE_CONNECTION",
            use_anonymous=credential_mode == "anonymous",
            client_session_kwargs={"connector": TCPConnector(ssl=client_context)},
        )

        files = await downloader.download_files(context)

        assert [file.content for file in files] == [
            b"redirected-file",
            b"redirected-file",
        ]
        assert [file.filename for file in files] == ["file.txt", "fresh.txt"]
        authenticated = credential_mode == "authenticated"
        bearer = "Bearer TEST_ACCESS_TOKEN" if authenticated else None
        assert requests == [
            (initial_url, bearer),
            (str(initial_server.make_url("/same-origin")), bearer),
            (str(other_server.make_url("/cross-origin")), None),
            (str(initial_server.make_url("/final")), None),
            (fresh_url, bearer),
        ]
        assert provider.request_count == (1 if authenticated else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ("missing-location", None),
        ("loop", TooManyRedirects),
        ("invalid-scheme", NonHttpUrlRedirectClientError),
    ],
)
async def test_failed_signed_redirect_never_retries_with_credentials(
    redirect_ssl_contexts, local_connections, failure, error
):
    """Failed signed redirects must not fall back to authenticated content_url.

    Cover missing Location headers, redirect loops, and non-HTTP targets using
    real servers, and verify that none of these paths requests a bearer token.
    """
    server_context, client_context = redirect_ssl_contexts
    connections, provider = local_connections
    requests: list[tuple[str, str | None]] = []
    app = web.Application()

    async def handler(request: web.Request) -> web.Response:
        requests.append((request.path, request.headers.get("Authorization")))
        if request.path == "/fallback":
            return web.Response(body=b"unexpected", content_type="text/plain")
        locations = {"loop": "/signed", "invalid-scheme": "ftp://localhost/file"}
        location = locations.get(failure)
        return web.Response(
            status=302, headers={"Location": location} if location else {}
        )

    app.router.add_get("/{path:.*}", handler)
    server = TestServer(app, host="localhost", scheme="https")
    await server.start_server(ssl=server_context)
    try:
        context = TurnContext(
            CloudAdapter(connection_manager=connections),
            Activity(
                type="message",
                channel_id=Channels.ms_teams,
                attachments=[
                    Attachment(
                        content_type="text/plain",
                        content_url=str(server.make_url("/fallback")),
                        content={"downloadUrl": str(server.make_url("/signed"))},
                    )
                ],
            ),
            identity=ClaimsIdentity(
                claims={"aud": "test-audience"}, authentication_type="test"
            ),
        )
        downloader = M365AttachmentDownloader(
            connections=connections,
            token_provider_name="SERVICE_CONNECTION",
            client_session_kwargs={"connector": TCPConnector(ssl=client_context)},
        )

        if error is not None:
            with pytest.raises(error):
                await downloader.download_files(context)
        else:
            assert await downloader.download_files(context) == []

        assert requests
        assert all(path == "/signed" and auth is None for path, auth in requests)
        assert provider.request_count == 0
    finally:
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("m365", [False, True], ids=["generic", "m365"])
@pytest.mark.parametrize("allow_target", [False, True], ids=["blocked", "allowed"])
async def test_downloaders_enforce_real_redirect_host_policy(
    local_connections, m365, allow_target, caplog
):
    """Both downloaders must validate the host of each real redirect hop.

    A blocked destination receives no request; an allowed cross-origin target
    receives the download request without the original bearer.
    """
    connections, provider = local_connections
    requests: list[tuple[str, str | None]] = []
    app = web.Application()
    server = TestServer(app, host="127.0.0.1")

    async def handler(request: web.Request) -> web.Response:
        requests.append((request.path, request.headers.get("Authorization")))
        if request.path == "/start":
            raise web.HTTPFound(location="/same-origin")
        if request.path == "/same-origin":
            raise web.HTTPFound(location=str(server.make_url("/target")))
        return web.Response(body=b"validated-file", content_type="text/plain")

    app.router.add_get("/{path:.*}", handler)
    validator = OutboundHostValidator(
        enabled=True,
        hosts=["localhost", "127.0.0.1"] if allow_target else ["localhost"],
        include_default_microsoft_hosts=False,
        allow_private_network_addresses=True,
        allow_http_for_loopback=True,
    )
    downloader = (
        M365AttachmentDownloader(connections=connections, host_validator=validator)
        if m365
        else AttachmentDownloader(host_validator=validator)
    )
    async with server:
        context = TurnContext(
            CloudAdapter(connection_manager=connections),
            Activity(
                type="message",
                channel_id=Channels.ms_teams if m365 else Channels.webchat,
                service_url=str(server.make_url("/")),
                attachments=[
                    Attachment(
                        content_type="text/plain",
                        content_url=str(
                            server.make_url("/start").with_host("localhost")
                        ),
                    )
                ],
            ),
            identity=ClaimsIdentity(
                claims={"aud": "test-audience"}, authentication_type="test"
            ),
        )

        files = await downloader.download_files(context)

        bearer = "Bearer TEST_ACCESS_TOKEN" if m365 else None
        expected_requests = [("/start", bearer), ("/same-origin", bearer)]
        if allow_target:
            assert len(files) == 1
            assert files[0].content == b"validated-file"
            expected_requests.append(("/target", None))
        else:
            assert files == []
            assert "Outbound host validation failed" in caplog.text
        assert requests == expected_requests
        assert provider.request_count == (1 if m365 else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_private", [False, True])
async def test_allowed_hostname_still_requires_network_address_permission(
    redirect_ssl_contexts, allow_private
):
    """An allowed hostname does not implicitly authorize its private address.

    Real DNS and TLS exercise both network rejection and explicit loopback
    opt-in, including whether the server actually receives a request.
    """
    server_context, client_context = redirect_ssl_contexts
    requests: list[str] = []
    app = web.Application()

    async def handler(request: web.Request) -> web.Response:
        requests.append(request.path)
        return web.Response(text="network-validated")

    app.router.add_get("/file", handler)
    server = TestServer(app, host="localhost", scheme="https")
    await server.start_server(ssl=server_context)
    validator = OutboundHostValidator(
        enabled=True,
        hosts=["localhost"],
        include_default_microsoft_hosts=False,
        allow_private_network_addresses=allow_private,
    )
    try:
        async with _BaseClient(validator.client) as client:
            request = client._wrapped_client().get(
                server.make_url("/file"), ssl=client_context
            )
            if allow_private:
                async with request as response:
                    assert response.status == 200
                    assert await response.text() == "network-validated"
            else:
                with pytest.raises(_SSRFError, match="Invalid resolved result"):
                    async with request:
                        pytest.fail("A forbidden network address must not be reached")
        assert requests == (["/file"] if allow_private else [])
        assert client._client.closed
    finally:
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["request", "get", "post", "put", "delete", "patch"])
async def test_base_client_preserves_policy_and_per_request_headers(method):
    """Exercise every wrapped HTTP method against an actual local server.

    Propagated headers are refreshed per request, explicit headers take
    precedence, and redirect policy blocks the target before it is contacted.
    The owning base client must also close its session.
    """
    requests: list[tuple[str, str, str | None, str | None, str | None]] = []
    app = web.Application()
    server = TestServer(app, host="127.0.0.1")

    async def handler(request: web.Request) -> web.Response:
        requests.append(
            (
                request.method,
                request.path,
                request.headers.get("X-Turn"),
                request.headers.get("X-Override"),
                request.headers.get("Authorization"),
            )
        )
        if request.path == "/redirect":
            raise web.HTTPTemporaryRedirect(
                location=str(server.make_url("/forbidden").with_host("localhost"))
            )
        return web.Response(text="validated-response")

    app.router.add_route("*", "/{path:.*}", handler)
    validator = OutboundHostValidator(
        enabled=True,
        hosts=["127.0.0.1"],
        include_default_microsoft_hosts=False,
        allow_private_network_addresses=True,
        allow_http_for_loopback=True,
    )
    provider = _LocalHeaderProvider()
    HeaderPropagationContext.reset()
    try:
        async with server:
            async with _BaseClient(validator.client) as client:
                wrapped = client._wrapped_client()
                HeaderPropagationContext.register(provider)
                send = getattr(wrapped, method)
                headers = {
                    "X-Override": "explicit",
                    "Authorization": "Bearer TEST_ACCESS_TOKEN",
                }
                for path in ("/allowed", "/redirect"):
                    url = server.make_url(path)
                    args = ("GET", url) if method == "request" else (url,)
                    if path == "/redirect":
                        provider.turn = "second"
                        with pytest.raises(_SSRFError, match="URL is not allowed"):
                            async with send(*args, headers=headers):
                                pytest.fail("A forbidden redirect must not succeed")
                    else:
                        async with send(*args, headers=headers) as response:
                            assert response.status == 200
                            assert await response.text() == "validated-response"

            assert client._client.closed
        verb = "GET" if method == "request" else method.upper()
        assert requests == [
            (verb, "/allowed", "first", "explicit", "Bearer TEST_ACCESS_TOKEN"),
            (verb, "/redirect", "second", "explicit", "Bearer TEST_ACCESS_TOKEN"),
        ]
    finally:
        HeaderPropagationContext.reset()
