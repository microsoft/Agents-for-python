# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import logging
from typing import Any, Callable

from aiohttp import ClientSession

from ...header_propagation import HeaderPropagationContext
from ._factory import _ClientSessionFactory

logger = logging.getLogger(__name__)


class _ClientSessionWrapper:
    """ClientSession wrapper that merges propagated headers per request."""

    def __init__(self, session: ClientSession):
        """Wrap an existing session without taking ownership of its lifetime."""
        self._session = session

    def __getattr__(self, name: str) -> Any:
        """Delegate attributes not defined by the wrapper to the session."""
        return getattr(self._session, name)

    def _separate_headers(self, **kwargs) -> tuple[dict, dict]:
        """
        Separate headers from other keyword arguments.

        :param kwargs: Keyword arguments that may contain headers.
        :return: A tuple containing the headers and the remaining keyword arguments.
        """
        headers = dict(kwargs.get("headers") or {})
        kwargs_without_headers = {k: v for k, v in kwargs.items() if k != "headers"}
        return headers, kwargs_without_headers

    def _apply_headers(self, headers: dict) -> None:
        """
        Merge propagated headers into the request headers.

        Explicit request headers take precedence over propagated values with the
        same name.

        :param headers: Mutable request headers to augment.
        """
        propagated_headers = HeaderPropagationContext.collect_headers()
        if propagated_headers:
            for key, value in propagated_headers.items():
                headers.setdefault(key, value)
            logger.debug(
                "Applying propagated headers: %s", list(propagated_headers.keys())
            )

    def _call_with_headers(self, method: Callable, *args, **kwargs):
        """
        Call the underlying session method with propagated headers merged.

        :param method: The HTTP method to call.
        :param args: Positional arguments for the method.
        :param kwargs: Keyword arguments for the method.
        :return: The result of the method call.
        """
        headers, kwargs_without_headers = self._separate_headers(**kwargs)
        self._apply_headers(headers)
        return method(*args, headers=headers, **kwargs_without_headers)

    def request(self, *args, **kwargs):
        """Make an HTTP request with the current propagated headers."""
        return self._call_with_headers(self._session.request, *args, **kwargs)

    def get(self, *args, **kwargs):
        """Make a GET request with the current propagated headers."""
        return self._call_with_headers(self._session.get, *args, **kwargs)

    def post(self, *args, **kwargs):
        """Make a POST request with the current propagated headers."""
        return self._call_with_headers(self._session.post, *args, **kwargs)

    def put(self, *args, **kwargs):
        """Make a PUT request with the current propagated headers."""
        return self._call_with_headers(self._session.put, *args, **kwargs)

    def delete(self, *args, **kwargs):
        """Make a DELETE request with the current propagated headers."""
        return self._call_with_headers(self._session.delete, *args, **kwargs)

    def patch(self, *args, **kwargs):
        """Make a PATCH request with the current propagated headers."""
        return self._call_with_headers(self._session.patch, *args, **kwargs)


class _BaseClient:
    """Share HTTP session construction, ownership, and header propagation."""

    def __init__(
        self,
        client: ClientSession | _ClientSessionFactory | None,
        *,
        owns_client: bool = True,
    ):
        """
        Resolve the HTTP session and determine responsibility for closing it.

        :param client: An existing session, a session factory, or None to create
            a default session.
        :param owns_client: Whether to close a supplied session on exit or close.
            Sessions created here, including through a factory, are always owned
            by this client regardless of this flag.
        """
        self._client = self._create_session(client)
        self._owns_client = owns_client or (self._client != client)

    async def __aenter__(self):
        """Return this client for use in an async context manager."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Close the owned session when leaving an async context manager."""
        await self.close()

    async def close(self) -> None:
        """Close the session if owned; leave a borrowed session open."""
        if self._owns_client:
            logger.debug(f"Closing {self.__class__.__name__} session")
            await self._client.close()

    def _wrapped_client(self) -> _ClientSessionWrapper:
        """
        Returns a session wrapper that merges propagated headers per request.

        :return: The wrapped ClientSession.
        """
        return _ClientSessionWrapper(self._client)

    @staticmethod
    def _create_session(
        session: ClientSession | _ClientSessionFactory | None,
        constructor_args: dict | None = None,
        *,
        ensure_headers: dict | None = None,
    ) -> ClientSession:
        """
        Resolve a session and apply any required headers.

        :param session: An existing session, a factory accepting an optional
            constructor-argument dictionary, or None to create a default session.
        :param constructor_args: Arguments for a new session. These are passed to
            the factory or ClientSession, but do not modify an existing session.
        :param ensure_headers: Headers to merge into the resolved session,
            overwriting existing values with the same names.
        :return: The supplied or newly created session.
        """
        result: ClientSession
        if isinstance(session, ClientSession):
            result = session
        elif session is None:
            result = ClientSession(**(constructor_args or {}))
        else:
            result = session(constructor_args)
        if ensure_headers:
            result.headers.update(ensure_headers)
        return result
