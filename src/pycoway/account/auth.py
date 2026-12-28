"""Authentication layer for Coway IoCare API.

The client never signs in by itself. A :class:`TokenProvider` supplies the
bearer token: :class:`pycoway.DeviceFlowAuth` for the Coway ID device flow,
or any host-managed callable.
"""

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Protocol

from pycoway.constants import TIMEOUT, Endpoint, Header
from pycoway.exceptions import (
    AuthError,
    CowayError,
    NoPlaces,
    ServerMaintenance,
    TokenRejected,
)
from pycoway.transport.http import CowayHttpClient, dict_rows, response_data

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiohttp import ClientSession

LOGGER = logging.getLogger(__name__)


class TokenProvider(Protocol):
    """Supply a valid bearer token. The host owns storage and refresh."""

    async def __call__(self) -> str: ...


class TokenRejectedCallback(Protocol):
    """Told which provider token Coway refused, before the provider is asked again.

    The host should drop or force-refresh that token, so the next call to the
    ``TokenProvider`` returns a new one instead of the same cached value.
    """

    async def __call__(self, token: str) -> None: ...


class CowayAuthClient(CowayHttpClient):
    """Coway client with a token provider and account setup."""

    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        session: ClientSession | None = None,
        timeout: int = TIMEOUT,
        timezone: str | None = None,
        on_token_rejected: TokenRejectedCallback | None = None,
    ) -> None:
        if not callable(token_provider):
            raise TypeError("token_provider must be an async callable returning a token")
        super().__init__(session=session, timeout=timeout, timezone=timezone)
        self._token_provider: TokenProvider = token_provider
        self._on_token_rejected: TokenRejectedCallback | None = on_token_rejected
        self.country_code: str | None = None
        # Sign-in email of the account, when Coway reports it. For display.
        self.email: str | None = None
        self.places: list[dict[str, Any]] | None = None
        # Serialises token loading and account setup, so concurrent callers
        # (a poll and a control command, say) share one of each.
        self._token_lock = asyncio.Lock()

    async def _create_endpoint_header(self) -> dict[str, str]:
        """Build the common header for authorized endpoints."""

        await self._check_token()
        return self._build_auth_header(region="NUS")

    # ------------------------------------------------------------------
    # Token and account setup
    # ------------------------------------------------------------------

    async def login(self) -> None:
        """Load a token from the provider, then the country code and places."""

        async with self._token_lock:
            await self._do_login()

    async def _do_login(self) -> None:
        """Run the account setup. The caller must hold ``_token_lock``."""

        await self._load_token()
        self.country_code = await self._get_country_code()
        self.places = await self._get_places()

    async def _load_token(self) -> None:
        token = await self._token_provider()
        if not isinstance(token, str) or not token.strip():
            raise AuthError("Token provider did not return an access token")
        self.access_token = token

    async def _check_token(self) -> None:
        """Ask the provider for the current token before a request.

        The provider decides when to refresh. Serialised through
        ``_token_lock`` so provider calls never overlap.
        """

        async with self._token_lock:
            await self._load_token()

    async def _with_token_recovery[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        """Run an authenticated operation, fetching a new token once if Coway rejects it.

        Coway can reject a token before its stated expiry, for example when
        it revokes the session. The host is told which token was refused,
        the provider is asked for a new one and the operation runs once
        more. A token that is rejected again right away raises a plain
        ``CowayError``; an ended sign-in surfaces from the provider itself.
        """

        try:
            return await operation()
        except TokenRejected as exc:
            LOGGER.warning("Coway rejected the access token (%s); asking for a new one", exc)
            # Compare against the token the failed request carried: the
            # operation may itself have refreshed the token before sending.
            rejected_token = exc.token if exc.token is not None else self.access_token

        async with self._token_lock:
            # A concurrent caller may already have replaced the token.
            if self.access_token == rejected_token:
                if self._on_token_rejected is not None and rejected_token:
                    await self._on_token_rejected(rejected_token)
                await self._load_token()

        try:
            return await operation()
        except TokenRejected as exc:
            raise CowayError(
                f"Coway rejected the access token again right after it was renewed: {exc}"
            ) from exc

    # ------------------------------------------------------------------
    # Account data
    # ------------------------------------------------------------------

    async def _get_country_code(self) -> str:
        """Fetch the country code associated with the account."""

        endpoint = f"{Endpoint.BASE_URI}{Endpoint.USER_INFO}"
        # Part of the login flow, which runs with the token lock held and
        # a freshly issued token: build the header without a token check.
        headers = self._build_auth_header(region="NUS")
        LOGGER.debug("Getting country code")
        response = await self._get_endpoint(endpoint=endpoint, headers=headers, params=None)

        if "error" in response:
            raise CowayError(
                f"Failed to get country code associated with account. {response['error']}"
            )
        if "data" not in response:
            raise CowayError("Unexpected response getting country code.")

        data = response_data(response)
        if "maintainInfos" in data:
            raise ServerMaintenance("Coway Servers are undergoing maintenance.")
        member_info = data.get("memberInfo")
        country_code = member_info.get("countryCode") if isinstance(member_info, dict) else None
        email = member_info.get("email") if isinstance(member_info, dict) else None
        self.email = email if isinstance(email, str) and email else None
        if country_code is not None:
            return str(country_code)
        raise CowayError("Failed to get country code.")

    async def _get_places(self) -> list[dict[str, Any]]:
        """Fetch all places (homes) associated with the account."""

        endpoint = f"{Endpoint.BASE_URI}{Endpoint.PLACES}"
        params = {
            "countryCode": self.country_code,
            "langCd": Header.ACCEPT_LANG,
            "pageIndex": "1",
            "pageSize": "20",
            "timezoneId": self._timezone_id(),
        }
        # Same as _get_country_code: called from the login flow, no token check.
        headers = self._build_auth_header(region="NUS")
        LOGGER.debug("Getting places")
        response = await self._get_endpoint(endpoint=endpoint, headers=headers, params=params)

        if "error" in response:
            raise CowayError(f"Failed to get places associated with account. {response['error']}")

        places = response_data(response).get("content")
        if isinstance(places, list):
            return dict_rows(places)

        raise NoPlaces("No places found associated with the account.")
