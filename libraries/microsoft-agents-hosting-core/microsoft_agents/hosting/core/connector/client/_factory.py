# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

from typing import Protocol
from aiohttp import ClientSession


class _ClientSessionFactory(Protocol):
    """Create HTTP sessions from optional ClientSession constructor arguments."""

    def __call__(self, constructor_args: dict | None = None, /) -> ClientSession:
        """
        Create a session whose lifetime is managed by the calling client.

        :param constructor_args: Optional ClientSession keyword arguments, such
            as ``base_url`` and ``headers``.
        :return: A new aiohttp ClientSession.
        """
        ...
