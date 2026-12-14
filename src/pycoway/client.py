"""Public client and optional host-managed authentication."""

from functools import cached_property
from typing import TYPE_CHECKING, Self

from pycoway.devices.collection import DeviceCollection
from pycoway.devices.control import CowayControlClient

if TYPE_CHECKING:
    from aiohttp import ClientSession

    from pycoway.account.auth import TokenProvider


class CowayClient(CowayControlClient):
    """Coway IoCare API client with a backwards-compatible password constructor."""

    @cached_property
    def devices(self) -> DeviceCollection:
        """Inventory and per-device commands sharing this client's session."""
        return DeviceCollection(self)

    @classmethod
    def from_token_provider(
        cls,
        provider: TokenProvider,
        *,
        session: ClientSession | None = None,
        timezone: str | None = None,
    ) -> Self:
        """Use a host-managed access token without submitting a password."""
        client = cls("", "", session=session, timezone=timezone)
        client._token_provider = provider
        return client
