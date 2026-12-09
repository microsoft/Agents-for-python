# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

from typing import Protocol, runtime_checkable, Self
from aiohttp import ClientSession

class _ClientSessionFactory(Protocol):
    def __call__(self, constructor_args: dict | None = None, /) -> ClientSession: ...

@runtime_checkable
class _FromClientSession(Protocol):

    @classmethod
    def from_client_session(cls, session: ClientSession) -> Self: ...
