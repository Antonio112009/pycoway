"""Public client and optional host-managed authentication."""

from functools import cached_property
from typing import TYPE_CHECKING, Self

from pycoway.devices.collection import DeviceCollection
from pycoway.devices.control import CowayControlClient

if TYPE_CHECKING:
    from aiohttp import ClientSession

    from pycoway.account.auth import TokenProvider, TokenRejectedCallback


class CowayClient(CowayControlClient):
    """Coway IoCare API client with a device collection."""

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
        on_token_rejected: TokenRejectedCallback | None = None,
    ) -> Self:
        """Use a host-managed access token without submitting a password.

        When Coway refuses a provider token, ``on_token_rejected`` receives
        it before the provider is asked again, so the host can force a
        refresh instead of handing back the same cached token.
        """
        client = cls("", "", session=session, timezone=timezone)
        client._token_provider = provider
        client._on_token_rejected = on_token_rejected
        return client
