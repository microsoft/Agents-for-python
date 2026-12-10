# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import ssl
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


@dataclass
class DownloadServer:
    server: TestServer
    requested_paths: list[str] = field(default_factory=list)
    client_ssl_context: ssl.SSLContext | None = None

    def url(self, path: str) -> str:
        return str(self.server.make_url(path))


@pytest.fixture
def download_app():
    requested_paths: list[str] = []

    async def download(request: web.Request) -> web.Response:
        requested_paths.append(request.path)

        if request.match_info["filename"] == "missing.txt":
            raise web.HTTPNotFound()
        if request.match_info["filename"] == "photo.jpg":
            return web.Response(body=b"image-content", content_type="image/jpeg")
        if request.match_info["filename"] == "empty-content-type.txt":
            return web.Response(
                body=b"untyped-content",
                headers={"Content-Type": ""},
            )
        return web.Response(body=b"document-content", content_type="text/plain")

    app = web.Application()
    app.router.add_get("/files/{filename}", download)
    return app, requested_paths


@pytest.fixture
async def download_server(download_app):
    app, requested_paths = download_app
    async with TestServer(app, host="localhost") as server:
        yield DownloadServer(server=server, requested_paths=requested_paths)


@pytest.fixture(scope="session")
def download_ssl_contexts(tmp_path_factory):
    directory = tmp_path_factory.mktemp("downloader-tls")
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
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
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


@pytest.fixture
async def https_download_server(download_app, download_ssl_contexts):
    app, requested_paths = download_app
    server_context, client_context = download_ssl_contexts
    server = TestServer(app, host="localhost")
    await server.start_server(ssl=server_context)
    try:
        yield DownloadServer(
            server=server,
            requested_paths=requested_paths,
            client_ssl_context=client_context,
        )
    finally:
        await server.close()
