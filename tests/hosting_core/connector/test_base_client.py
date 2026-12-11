# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

# pylint: disable=missing-class-docstring,missing-function-docstring,protected-access,too-few-public-methods

"""Tests for connector base client header propagation."""

from typing import cast

import pytest
from aiohttp import ClientSession
from yarl import URL

from microsoft_agents.hosting.core.connector.client._base_client import (
    _BaseClient,
    _ClientSessionWrapper,
)
from microsoft_agents.hosting.core.header_propagation import (
    HeaderPropagationContext,
    HeaderValueProvider,
)


class _HeaderProvider(HeaderValueProvider):
    def __init__(self, headers: dict[str, str]):
        self.headers = headers

    def get_headers(self) -> dict[str, str]:
        return dict(self.headers)


class _FakeSession:
    def __init__(self):
        self._base_url = "https://example.test/"
        self.marker = "fake-session"
        self.calls = []

    def get(self, *args, **kwargs):
        self.calls.append(("GET", args, kwargs))
        return "get-result"

    def post(self, *args, **kwargs):
        self.calls.append(("POST", args, kwargs))
        return "post-result"


@pytest.fixture(autouse=True)
def reset_header_propagation_context():
    HeaderPropagationContext.reset()
    yield
    HeaderPropagationContext.reset()


class TestClientSessionWrapper:
    def test_merges_propagated_headers_with_request_headers(self):
        fake_session = _FakeSession()
        wrapper = _ClientSessionWrapper(cast(ClientSession, fake_session))
        HeaderPropagationContext.register(
            _HeaderProvider(
                {
                    "X-Propagated": "propagated-value",
                    "X-Override": "propagated-value",
                }
            )
        )

        result = wrapper.get(
            "v3/conversations",
            headers={
                "X-Request": "request-value",
                "X-Override": "request-value",
            },
        )

        assert result == "get-result"
        _, args, kwargs = fake_session.calls[0]
        assert args == ("v3/conversations",)
        assert kwargs["headers"] == {
            "X-Request": "request-value",
            "X-Override": "request-value",
            "X-Propagated": "propagated-value",
        }

    def test_collects_headers_for_each_request(self):
        fake_session = _FakeSession()
        wrapper = _ClientSessionWrapper(cast(ClientSession, fake_session))
        provider = _HeaderProvider({"X-Turn": "first"})
        HeaderPropagationContext.register(provider)

        wrapper.get("first")
        provider.headers = {"X-Turn": "second"}
        wrapper.post("second")

        assert fake_session.calls[0][2]["headers"]["X-Turn"] == "first"
        assert fake_session.calls[1][2]["headers"]["X-Turn"] == "second"

    def test_delegates_unknown_attributes_to_wrapped_session(self):
        wrapper = _ClientSessionWrapper(cast(ClientSession, _FakeSession()))

        assert wrapper.marker == "fake-session"


class TestBaseClient:
    def test_wrapped_client_returns_header_propagating_wrapper(self, mocker):
        session = mocker.Mock(spec=ClientSession)
        session.get.return_value = "get-result"
        client = _BaseClient(session, owns_client=False)
        HeaderPropagationContext.register(_HeaderProvider({"X-Propagated": "value"}))

        result = client._wrapped_client().get("path")

        assert result == "get-result"
        session.get.assert_called_once_with("path", headers={"X-Propagated": "value"})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source", ["supplied", "default", "factory"])
    @pytest.mark.parametrize("owns_client", [False, True])
    @pytest.mark.parametrize("fails", [False, True], ids=["success", "failure"])
    async def test_context_exit_closes_only_owned_sessions(
        self, mocker, source, owns_client, fails
    ):
        """Cover session ownership on both successful and exceptional context exits.

        Only externally supplied, unowned sessions must survive the context.
        Default and factory-created sessions are owned regardless of the flag.
        """
        factory = mocker.Mock(side_effect=lambda args=None: ClientSession())
        supplied = ClientSession() if source == "supplied" else None
        argument = factory if source == "factory" else supplied
        client = _BaseClient(argument, owns_client=owns_client)
        try:
            if fails:
                with pytest.raises(RuntimeError, match="turn failed"):
                    async with client:
                        assert not client._client.closed
                        raise RuntimeError("turn failed")
            else:
                async with client:
                    assert not client._client.closed

            assert client._client.closed is (source != "supplied" or owns_client)
            if source == "factory":
                factory.assert_called_once_with(None)
        finally:
            await client._client.close()

    @pytest.mark.asyncio
    async def test_create_session_passes_endpoint_and_merges_required_headers(
        self, mocker
    ):
        factory = mocker.Mock(side_effect=lambda args: ClientSession(**args))
        arguments = {
            "base_url": "https://example.test/api/",
            "headers": {"X-Custom": "retained", "Accept": "text/plain"},
        }
        session = _BaseClient._create_session(
            factory,
            arguments,
            ensure_headers={"Accept": "application/json"},
        )
        try:
            assert str(session._base_url.join(URL("resource"))) == (
                "https://example.test/api/resource"
            )
            assert session.headers["X-Custom"] == "retained"
            assert session.headers["Accept"] == "application/json"
            assert arguments["headers"]["Accept"] == "text/plain"
            factory.assert_called_once_with(arguments)
        finally:
            await session.close()

    @pytest.mark.asyncio
    async def test_create_session_reuses_supplied_session_without_reconfiguring_base_url(
        self,
    ):
        async with ClientSession(base_url="https://existing.example/") as session:
            result = _BaseClient._create_session(
                session,
                {"base_url": "https://ignored.example/"},
                ensure_headers={"X-Required": "value"},
            )

            assert result is session
            assert str(result._base_url) == "https://existing.example/"
            assert result.headers["X-Required"] == "value"

    def test_factory_error_propagates_without_falling_back_to_another_session(
        self, mocker
    ):
        factory = mocker.Mock(side_effect=ValueError("unsupported session options"))

        with pytest.raises(ValueError, match="unsupported session options"):
            _BaseClient(factory)

        factory.assert_called_once_with(None)
