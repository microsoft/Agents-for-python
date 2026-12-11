# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import ipaddress
import ssl
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import TCPConnector, web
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
    TurnContext,
)
from microsoft_agents.hosting.core.app import M365AttachmentDownloader


class _LocalTokenProvider(AnonymousTokenProvider):
    def __init__(self):
        self.request_count = 0

    async def get_access_token(
        self, resource_url: str, scopes: list[str], force_refresh: bool = False
    ) -> str:
        self.request_count += 1
        return "TEST_ACCESS_TOKEN"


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
@pytest.mark.parametrize("pre_authorized", [False, True])
@pytest.mark.parametrize("redirect_status", [302, 307, 308])
@pytest.mark.parametrize("cross_origin_host", ["localhost", "127.0.0.1"])
async def test_real_https_redirects_strip_bearer_without_restoring_it(
    redirect_ssl_contexts, pre_authorized, redirect_status, cross_origin_host
):
    server_context, client_context = redirect_ssl_contexts
    requests: list[tuple[str, str | None]] = []
    initial_app = web.Application()
    other_app = web.Application()
    initial_server = TestServer(initial_app, host="localhost", scheme="https")
    other_server = TestServer(other_app, host=cross_origin_host, scheme="https")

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
    other_app.router.add_get("/cross-origin", redirect)

    async with AsyncExitStack() as stack:
        for server in (initial_server, other_server):
            stack.push_async_callback(server.close)
            await server.start_server(ssl=server_context)

        provider = _LocalTokenProvider()
        connections = ConnectionManager(
            provider_factory=lambda config: provider,
            config=Configuration(
                {"connections": {"SERVICE_CONNECTION": {"settings": {}}}}
            ),
        )
        initial_url = str(initial_server.make_url("/start"))
        attachment = Attachment(
            content_type="text/plain",
            content_url=initial_url,
            content={"downloadUrl": initial_url} if pre_authorized else None,
            name="file.txt",
        )
        context = TurnContext(
            CloudAdapter(connection_manager=connections),
            Activity(
                type="message",
                channel_id=Channels.ms_teams,
                attachments=[attachment],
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

        files = await downloader.download_files(context)

        assert len(files) == 1
        assert files[0].content == b"redirected-file"
        assert files[0].filename == "file.txt"
        bearer = None if pre_authorized else "Bearer TEST_ACCESS_TOKEN"
        assert requests == [
            (initial_url, bearer),
            (str(initial_server.make_url("/same-origin")), bearer),
            (str(other_server.make_url("/cross-origin")), None),
            (str(initial_server.make_url("/final")), None),
        ]
        assert provider.request_count == (0 if pre_authorized else 1)
