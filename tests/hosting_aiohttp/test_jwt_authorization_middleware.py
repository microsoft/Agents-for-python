# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import importlib
import json
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web

from microsoft_agents.activity import load_configuration_from_env
from microsoft_agents.activity.config import Configuration
from microsoft_agents.hosting.aiohttp.jwt_authorization_middleware import (
    jwt_authorization_decorator,
)
from microsoft_agents.hosting.core.authorization import (
    AgentAuthConfiguration,
    ClaimsIdentity,
)
from microsoft_agents.hosting.core.http import HttpResponse
from microsoft_agents.hosting.core.authorization.jwt import JwtTokenValidator
from tests._common.jwt_test_utils import generate_rsa_keypair, make_signed_jwt

_jwt_middleware_module = importlib.import_module(
    "microsoft_agents.hosting.aiohttp.jwt_authorization_middleware"
)


class _RequestStub:
    def __init__(
        self,
        auth_config: AgentAuthConfiguration | Configuration,
        authorization: str | None = None,
    ):
        self.app = {"agent_configuration": auth_config}
        self.headers = {}
        if authorization is not None:
            self.headers["Authorization"] = authorization
        self._items = {}

    def __getitem__(self, key):
        return self._items[key]

    def __setitem__(self, key, value):
        self._items[key] = value


def _response_json(response):
    return json.loads(response.body.decode())


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
@pytest.mark.parametrize("use_decorator", [False, True])
@pytest.mark.parametrize(
    "caller, expected_status",
    [("trusted-caller", 200), ("unlisted-caller", 401)],
)
async def test_aiohttp_enforces_allowed_callers_before_calling_handler(
    monkeypatch, use_decorator, caller, expected_status
):
    config = load_configuration_from_env(
        {
            "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID": "agent-client",
            "TOKENVALIDATION__ALLOWEDCALLERS": "TRUSTED-CALLER",
        }
    )
    private_key, public_key = generate_rsa_keypair()
    get_signing_key = AsyncMock(return_value=public_key)
    monkeypatch.setattr(
        JwtTokenValidator._jwk_client_manager, "get_signing_key", get_signing_key
    )
    token = make_signed_jwt(
        private_key,
        {
            "aud": "agent-client",
            "iss": "https://login.microsoftonline.com/tenant/v2.0",
            "azp": caller,
        },
    )
    request = _RequestStub(config, f"Bearer {token}")
    request.app = web.Application()
    request.app["agent_configuration"] = config
    handler = AsyncMock(return_value=web.json_response({"called": True}))

    if use_decorator:
        response = await jwt_authorization_decorator(handler)(request)
    else:
        response = await _jwt_middleware_module._jwt_authorization_middleware(
            request, handler
        )

    assert response.status == expected_status
    get_signing_key.assert_awaited_once()
    if expected_status == 200:
        handler.assert_awaited_once_with(request)
        assert request["claims_identity"].claims["azp"] == caller
    else:
        handler.assert_not_awaited()
        assert "claims_identity" not in request._items
        assert _response_json(response) == {
            "error": "Invalid token or authentication failed."
        }


@pytest.mark.asyncio
async def test_aiohttp_middleware_stores_claims_and_calls_handler():
    auth_config = AgentAuthConfiguration()
    claims = ClaimsIdentity({"aud": "app-id"}, authentication_type="Bearer")

    async def handler(request):
        return web.json_response({"aud": request["claims_identity"].claims["aud"]})

    with patch.object(
        _jwt_middleware_module,
        "_authorize_request",
        new=AsyncMock(return_value=claims),
    ) as authorize:
        request = _RequestStub(auth_config, "Bearer token")
        response = await _jwt_middleware_module._jwt_authorization_middleware(
            request, handler
        )

    assert response.status == 200
    assert _response_json(response) == {"aud": "app-id"}
    authorize.assert_awaited_once_with(
        "Bearer token", auth_config, cache_key=request.app
    )


@pytest.mark.asyncio
async def test_aiohttp_middleware_converts_http_response():
    auth_config = AgentAuthConfiguration()
    handler = AsyncMock(return_value=web.json_response({"called": True}))

    with patch.object(
        _jwt_middleware_module,
        "_authorize_request",
        new=AsyncMock(
            return_value=HttpResponse(
                body={"error": "Invalid token or authentication failed."},
                status_code=401,
            )
        ),
    ) as authorize:
        request = _RequestStub(auth_config, "Bearer token")
        response = await _jwt_middleware_module._jwt_authorization_middleware(
            request, handler
        )

    assert response.status == 401
    assert _response_json(response) == {
        "error": "Invalid token or authentication failed."
    }
    handler.assert_not_awaited()
    authorize.assert_awaited_once_with(
        "Bearer token", auth_config, cache_key=request.app
    )


@pytest.mark.asyncio
async def test_aiohttp_decorator_uses_authorization_helper():
    auth_config = AgentAuthConfiguration()
    claims = ClaimsIdentity({"aud": "decorator-app"}, authentication_type="Bearer")

    @jwt_authorization_decorator
    async def handler(request):
        return web.json_response({"aud": request["claims_identity"].claims["aud"]})

    with patch.object(
        _jwt_middleware_module,
        "_authorize_request",
        new=AsyncMock(return_value=claims),
    ) as authorize:
        request = _RequestStub(auth_config, "Bearer token")
        response = await handler(request)

    assert response.status == 200
    assert _response_json(response) == {"aud": "decorator-app"}
    authorize.assert_awaited_once_with(
        "Bearer token", auth_config, cache_key=request.app
    )


@pytest.mark.asyncio
async def test_aiohttp_decorator_converts_http_response():
    auth_config = AgentAuthConfiguration()

    @jwt_authorization_decorator
    async def handler(request):
        return web.json_response({"called": True})

    with patch.object(
        _jwt_middleware_module,
        "_authorize_request",
        new=AsyncMock(
            return_value=HttpResponse(
                body={"error": "Authorization header not found"},
                status_code=401,
            )
        ),
    ) as authorize:
        request = _RequestStub(auth_config)
        response = await handler(request)

    assert response.status == 401
    assert _response_json(response) == {"error": "Authorization header not found"}
    authorize.assert_awaited_once_with(None, auth_config, cache_key=request.app)
