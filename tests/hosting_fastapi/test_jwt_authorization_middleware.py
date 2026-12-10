# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import inspect
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from microsoft_agents.activity import load_configuration_from_env
from microsoft_agents.activity.config import Configuration
from microsoft_agents.hosting.core.authorization import (
    AgentAuthConfiguration,
    ClaimsIdentity,
)
from microsoft_agents.hosting.core.http import HttpResponse
from microsoft_agents.hosting.core.authorization.jwt import JwtTokenValidator
from microsoft_agents.hosting.fastapi.jwt_authorization_middleware import (
    JwtAuthorizationMiddleware,
    jwt_authorization_decorator,
)
from tests._common.jwt_test_utils import generate_rsa_keypair, make_signed_jwt


def _scope(
    auth_config: AgentAuthConfiguration | Configuration,
    authorization: str | None = None,
):
    headers = []
    if authorization is not None:
        headers.append((b"authorization", authorization.encode()))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "method": "GET",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
        "scheme": "http",
        "app": SimpleNamespace(state=SimpleNamespace(agent_configuration=auth_config)),
        "state": {},
    }


async def _receive():
    return {"type": "http.request", "body": b"", "more_body": False}


async def _send_ok(send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b""})


async def _record_send(messages, message):
    messages.append(message)


def _status(messages):
    return next(
        message["status"]
        for message in messages
        if message["type"] == "http.response.start"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("use_decorator", [False, True])
@pytest.mark.parametrize(
    "caller, expected_status",
    [("trusted-caller", 200), ("unlisted-caller", 401)],
)
async def test_fastapi_enforces_allowed_callers_before_calling_handler(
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
    scope = _scope(config, f"Bearer {token}")
    scope["app"] = FastAPI()
    scope["app"].state.agent_configuration = config
    handler = AsyncMock(return_value=JSONResponse({"called": True}))
    messages = []

    async def downstream(scope, receive, send):
        response = await handler(Request(scope))
        await response(scope, receive, send)

    if use_decorator:
        response = await jwt_authorization_decorator(handler)(Request(scope))
        status = response.status_code
    else:
        await JwtAuthorizationMiddleware(downstream)(
            scope, _receive, lambda message: _record_send(messages, message)
        )
        status = _status(messages)

    assert status == expected_status
    get_signing_key.assert_awaited_once()
    if expected_status == 200:
        handler.assert_awaited_once()
        assert scope["state"]["claims_identity"].claims["azp"] == caller
    else:
        handler.assert_not_awaited()
        assert "claims_identity" not in scope["state"]


@pytest.mark.asyncio
async def test_fastapi_middleware_stores_claims_and_calls_downstream_app():
    auth_config = AgentAuthConfiguration()
    claims = ClaimsIdentity({"aud": "app-id"}, authentication_type="Bearer")
    messages = []
    downstream_called = False

    async def downstream(scope, receive, send):
        nonlocal downstream_called
        downstream_called = True
        assert scope["state"]["claims_identity"] is claims
        await _send_ok(send)

    middleware = JwtAuthorizationMiddleware(downstream)
    with patch(
        "microsoft_agents.hosting.fastapi.jwt_authorization_middleware._authorize_request",
        new=AsyncMock(return_value=claims),
    ) as authorize:
        scope = _scope(auth_config, "Bearer token")
        await middleware(
            scope, _receive, lambda message: _record_send(messages, message)
        )

    assert downstream_called is True
    assert _status(messages) == 200
    authorize.assert_awaited_once_with(
        "Bearer token", auth_config, cache_key=scope["app"]
    )


@pytest.mark.asyncio
async def test_fastapi_middleware_converts_http_response_without_calling_downstream_app():
    auth_config = AgentAuthConfiguration()
    messages = []
    downstream = AsyncMock()
    middleware = JwtAuthorizationMiddleware(downstream)
    scope = _scope(auth_config, "Bearer bad")

    with patch(
        "microsoft_agents.hosting.fastapi.jwt_authorization_middleware._authorize_request",
        new=AsyncMock(
            return_value=HttpResponse(
                body={"error": "Invalid token or authentication failed."},
                status_code=401,
            )
        ),
    ) as authorize:
        await middleware(
            scope,
            _receive,
            lambda message: _record_send(messages, message),
        )

    assert _status(messages) == 401
    downstream.assert_not_awaited()
    authorize.assert_awaited_once_with(
        "Bearer bad", auth_config, cache_key=scope["app"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["app", "state"])
async def test_fastapi_middleware_returns_configuration_error_without_app_or_state(
    missing,
):
    scope = _scope(AgentAuthConfiguration())
    if missing == "app":
        del scope["app"]
    else:
        app = FastAPI()
        del app.state
        scope["app"] = app
    messages = []
    downstream = AsyncMock()

    await JwtAuthorizationMiddleware(downstream)(
        scope, _receive, lambda message: _record_send(messages, message)
    )

    assert _status(messages) == 500
    body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    assert body == b'{"error":"Agent Authentication configuration not found"}'
    downstream.assert_not_awaited()


@pytest.mark.asyncio
async def test_fastapi_decorator_stores_claims_and_calls_handler():
    auth_config = AgentAuthConfiguration()
    claims = ClaimsIdentity({"aud": "decorator-app"}, authentication_type="Bearer")

    @jwt_authorization_decorator
    async def route(request: Request):
        return {"aud": request.state.claims_identity.claims["aud"]}

    scope = _scope(auth_config, "Bearer token")
    with patch(
        "microsoft_agents.hosting.fastapi.jwt_authorization_middleware._authorize_request",
        new=AsyncMock(return_value=claims),
    ) as authorize:
        response = await route(Request(scope))

    assert response == {"aud": "decorator-app"}
    authorize.assert_awaited_once_with(
        "Bearer token", auth_config, cache_key=scope["app"]
    )


@pytest.mark.asyncio
async def test_fastapi_decorator_converts_http_response():
    auth_config = AgentAuthConfiguration()

    @jwt_authorization_decorator
    async def route(request: Request):
        return {"called": True}

    scope = _scope(auth_config)
    with patch(
        "microsoft_agents.hosting.fastapi.jwt_authorization_middleware._authorize_request",
        new=AsyncMock(
            return_value=HttpResponse(
                body={"error": "Authorization header not found"},
                status_code=401,
            )
        ),
    ) as authorize:
        response = await route(Request(scope))

    assert response.status_code == 401
    assert response.body == b'{"error":"Authorization header not found"}'
    authorize.assert_awaited_once_with(None, auth_config, cache_key=scope["app"])


def test_fastapi_decorator_preserves_route_signature():
    async def route(
        request: Request,
        conversation_id: str,
        include_history: bool = False,
    ) -> dict:
        return {}

    decorated = jwt_authorization_decorator(route)

    assert inspect.signature(decorated, follow_wrapped=False) == inspect.signature(
        route
    )


def test_fastapi_decorator_preserves_route_signature_with_dependencies():
    def get_user_id() -> str:
        return "user-id"

    async def route(
        request: Request,
        user_id: str = Depends(get_user_id),
    ) -> dict:
        return {}

    decorated = jwt_authorization_decorator(route)

    assert inspect.signature(decorated, follow_wrapped=False) == inspect.signature(
        route
    )


def test_fastapi_decorator_does_not_change_original_route_signature():
    async def route(
        request: Request,
        conversation_id: str,
        user_id: str = Depends(lambda: "user-id"),
    ) -> dict:
        return {}

    original_signature = inspect.signature(route)

    jwt_authorization_decorator(route)

    assert inspect.signature(route) == original_signature
