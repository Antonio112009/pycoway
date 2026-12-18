"""Coway ID sign-in with the OAuth 2.0 device flow (RFC 8628).

The user approves the sign-in on their phone or in a browser, so no Coway
password ever reaches this library:

1. :meth:`CowayDeviceFlow.request_authorization` asks Coway for a short code
   and a link. Show both to the user (the complete link works as a QR code).
2. :meth:`CowayDeviceFlow.wait_for_tokens` polls until the user approves.
3. :class:`DeviceFlowAuth` keeps the tokens fresh and plugs into
   :meth:`pycoway.CowayClient.from_device_flow`.

The library stores nothing. The host saves :meth:`DeviceFlowTokens.as_dict`
and is told about every change through ``on_tokens_updated``. Coway rotates
the refresh token, so the newest value must always be the one that is saved.
"""

import asyncio
import base64
import binascii
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, Self

from pycoway.constants import TIMEOUT
from pycoway.exceptions import (
    AuthorizationDenied,
    AuthorizationExpired,
    CowayConnectionError,
    DeviceFlowError,
    RateLimited,
    SessionExpired,
)
from pycoway.transport.http import CowayHttpClient

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiohttp import ClientSession

LOGGER = logging.getLogger(__name__)

DISCOVERY_URL = "https://id.coway.com/r2/authorization/.well-known/openid-configuration"
SCOPE = "openid offline_access device"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"

DEFAULT_CODE_LIFETIME = 600  # seconds a user code stays valid when Coway omits expires_in
DEFAULT_POLL_INTERVAL = 5  # seconds between polls when Coway omits interval
SLOW_DOWN_STEP = 5  # seconds added to the interval on slow_down (RFC 8628 section 3.5)
DEFAULT_TOKEN_LIFETIME = 3600  # seconds, used when Coway omits expires_in
TOKEN_REFRESH_MARGIN = 300  # seconds before expiry at which the access token is refreshed

_DEVICE_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_DEVICE_NAME_MAX = 64
_DESCRIPTION_MAX = 200


def _positive_int(value: Any, default: int) -> int:
    """Read a positive number of seconds, falling back to ``default``."""
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except TypeError, ValueError:
        return default
    return number if number > 0 else default


def _jwt_claims(token: str | None) -> dict[str, Any]:
    """Decode a JWT payload without verifying it; an unreadable token is empty.

    Only used to read the account identifier from an ID token that came
    straight from Coway's token endpoint over TLS.
    """
    if not token:
        return {}
    try:
        payload = token.split(".")[1]
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(decoded)
    except IndexError, ValueError, binascii.Error:
        return {}
    return claims if isinstance(claims, dict) else {}


@dataclass(frozen=True, slots=True)
class DeviceAuthorization:
    """A pending sign-in: what to show the user and how to poll for it."""

    device_code: str = field(repr=False)
    user_code: str
    verification_uri: str
    verification_uri_complete: str | None
    expires_in: int
    interval: int


@dataclass(frozen=True, slots=True)
class DeviceFlowTokens:
    """Tokens issued by Coway ID. Times are wall-clock epoch seconds.

    The token values are hidden from ``repr`` so they do not end up in logs.
    """

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: float
    refresh_expires_at: float | None = None
    id_token: str | None = field(default=None, repr=False)

    @property
    def subject(self) -> str | None:
        """Stable Coway account identifier (the ``sub`` claim of the ID token)."""
        subject = _jwt_claims(self.id_token).get("sub")
        return subject if isinstance(subject, str) and subject else None

    def as_dict(self) -> dict[str, Any]:
        """Serialise for the host's storage. The result contains secrets."""
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "refresh_expires_at": self.refresh_expires_at,
            "id_token": self.id_token,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """Restore tokens saved with :meth:`as_dict`.

        Only the refresh token is required: a missing access token is
        treated as expired and replaced on first use.
        """
        refresh_token = data.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            raise ValueError("Stored Coway tokens have no refresh token")
        access_token = data.get("access_token")
        expires_at = data.get("expires_at")
        refresh_expires_at = data.get("refresh_expires_at")
        id_token = data.get("id_token")
        has_access = isinstance(access_token, str) and bool(access_token)
        return cls(
            access_token=access_token if has_access else "",  # type: ignore[arg-type]
            refresh_token=refresh_token,
            expires_at=float(expires_at)
            if has_access and isinstance(expires_at, int | float)
            else 0.0,
            refresh_expires_at=float(refresh_expires_at)
            if isinstance(refresh_expires_at, int | float)
            else None,
            id_token=id_token if isinstance(id_token, str) and id_token else None,
        )


class TokensUpdatedCallback(Protocol):
    """Told about every new set of tokens, so the host can save them."""

    async def __call__(self, tokens: DeviceFlowTokens) -> None: ...


class CowayDeviceFlow:
    """Talks to Coway ID: request a code, wait for approval, refresh, revoke.

    ``client_id`` is issued by Coway per application and is not part of this
    library. ``device_id`` is a stable identifier of this installation (a
    UUID is fine): sending the same one again updates the existing sign-in
    instead of using up another of the account's five slots. ``device_name``
    is shown to the user on the approval screen.
    """

    def __init__(
        self,
        client_id: str,
        *,
        session: ClientSession | None = None,
        device_id: str | None = None,
        device_name: str | None = None,
        timeout: int = TIMEOUT,
        discovery_url: str = DISCOVERY_URL,
    ) -> None:
        if not isinstance(client_id, str) or not client_id.strip():
            raise ValueError("A Coway client_id is required for the device flow")
        if device_id is not None and not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("device_id must be 1-128 characters from letters, digits and '._:-'")
        if device_name is not None and not 0 < len(device_name) <= _DEVICE_NAME_MAX:
            raise ValueError(f"device_name must be 1-{_DEVICE_NAME_MAX} characters")
        self.client_id = client_id.strip()
        self.device_id = device_id
        self.device_name = device_name
        self._discovery_url = discovery_url
        self._http = CowayHttpClient(session=session, timeout=timeout)
        self._config: dict[str, str] | None = None
        self._config_lock = asyncio.Lock()

    async def close(self) -> None:
        """Close the HTTP session if this object created it."""
        await self._http.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    async def _read(self, method: str, url: str, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        """Send a request and return its status and JSON object body.

        Server errors count as connection failures: they are temporary and
        must never look like a rejected sign-in.
        """
        headers = {"accept": "application/json"}
        async with self._http._request(  # noqa: SLF001 - shared transport
            "get" if method == "get" else "post", url, headers=headers, **kwargs
        ) as resp:
            status = resp.status
            text = await resp.text()
        if status >= 500:
            raise CowayConnectionError(f"Coway ID is unavailable (HTTP {status})")
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            if status == 200:
                raise DeviceFlowError("Coway ID returned an unreadable answer")
            body = {}
        return status, body

    async def _endpoints(self) -> dict[str, str]:
        """Load and cache the endpoints from Coway ID's discovery document."""
        async with self._config_lock:
            if self._config is not None:
                return self._config
            status, document = await self._read("get", self._discovery_url)
            if status != 200:
                raise DeviceFlowError(f"Coway ID discovery failed (HTTP {status})")
            grants = document.get("grant_types_supported")
            if not isinstance(grants, list) or DEVICE_GRANT not in grants:
                raise DeviceFlowError("Coway ID does not offer the device flow")
            config: dict[str, str] = {}
            for name, required in (
                ("device_authorization_endpoint", True),
                ("token_endpoint", True),
                ("revocation_endpoint", False),
            ):
                url = document.get(name)
                if isinstance(url, str) and url.startswith("https://"):
                    config[name] = url
                elif required:
                    raise DeviceFlowError(f"Coway ID discovery has no usable {name}")
            self._config = config
            return config

    @staticmethod
    def _error(status: int, body: dict[str, Any]) -> tuple[str, str]:
        """Return the OAuth error code and a readable message for a failed call."""
        code = body.get("error")
        code = code if isinstance(code, str) and code else f"http_{status}"
        description = body.get("error_description")
        message = f"Coway ID error: {code}"
        if isinstance(description, str) and description:
            message = f"{message} ({description[:_DESCRIPTION_MAX]})"
        return code, message

    @staticmethod
    def _tokens(body: dict[str, Any], previous: DeviceFlowTokens | None) -> DeviceFlowTokens:
        """Build tokens from a token-endpoint answer.

        A refresh answer may leave out the refresh token (no rotation this
        time) or the ID token; the previous values then stay in force.
        """
        access_token = body.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise DeviceFlowError("Coway ID did not return an access token")
        now = time.time()
        refresh_token = body.get("refresh_token")
        refresh_expires_at: float | None
        if isinstance(refresh_token, str) and refresh_token:
            lifetime = _positive_int(body.get("refresh_expires_in"), 0)
            refresh_expires_at = now + lifetime if lifetime else None
            if refresh_expires_at is None and previous is not None:
                refresh_expires_at = previous.refresh_expires_at
        elif previous is not None:
            refresh_token = previous.refresh_token
            refresh_expires_at = previous.refresh_expires_at
        else:
            raise DeviceFlowError("Coway ID did not return a refresh token")
        id_token = body.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            id_token = previous.id_token if previous is not None else None
        return DeviceFlowTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=now + _positive_int(body.get("expires_in"), DEFAULT_TOKEN_LIFETIME),
            refresh_expires_at=refresh_expires_at,
            id_token=id_token,
        )

    # ------------------------------------------------------------------
    # Sign-in
    # ------------------------------------------------------------------

    async def request_authorization(self) -> DeviceAuthorization:
        """Ask Coway for a user code and a link to show to the user."""
        endpoints = await self._endpoints()
        form = {"client_id": self.client_id, "scope": SCOPE}
        if self.device_id:
            form["device_id"] = self.device_id
        if self.device_name:
            form["device_name"] = self.device_name
        status, body = await self._read(
            "post", endpoints["device_authorization_endpoint"], data=form
        )
        if status != 200:
            code, message = self._error(status, body)
            raise DeviceFlowError(message, error=code)
        device_code = body.get("device_code")
        user_code = body.get("user_code")
        verification_uri = body.get("verification_uri")
        if not all(
            isinstance(value, str) and value for value in (device_code, user_code, verification_uri)
        ):
            raise DeviceFlowError("Coway ID returned an incomplete device authorization")
        complete = body.get("verification_uri_complete")
        return DeviceAuthorization(
            device_code=str(device_code),
            user_code=str(user_code),
            verification_uri=str(verification_uri),
            verification_uri_complete=complete if isinstance(complete, str) and complete else None,
            expires_in=_positive_int(body.get("expires_in"), DEFAULT_CODE_LIFETIME),
            interval=_positive_int(body.get("interval"), DEFAULT_POLL_INTERVAL),
        )

    async def wait_for_tokens(
        self,
        authorization: DeviceAuthorization,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> DeviceFlowTokens:
        """Poll until the user approves the sign-in, then return the tokens.

        Raises ``AuthorizationDenied`` when the user declines and
        ``AuthorizationExpired`` when the code runs out first. Cancelling
        the task stops the polling. A network failure in between does not
        end the wait: the next poll simply tries again, and a rate limit
        slows the polling down like ``slow_down`` does.
        """
        endpoints = await self._endpoints()
        form = {
            "grant_type": DEVICE_GRANT,
            "device_code": authorization.device_code,
            "client_id": self.client_id,
        }
        loop = asyncio.get_running_loop()
        deadline = loop.time() + authorization.expires_in
        interval = authorization.interval
        while True:
            if loop.time() + interval > deadline:
                raise AuthorizationExpired(
                    "The Coway sign-in code expired before it was approved",
                    error="expired_token",
                )
            await sleep(interval)
            try:
                status, body = await self._read("post", endpoints["token_endpoint"], data=form)
            except CowayConnectionError as exc:
                LOGGER.debug("Coway ID poll failed (%s); trying again", exc)
                continue
            except RateLimited:
                # Same meaning as slow_down: keep waiting, but poll less often.
                interval += SLOW_DOWN_STEP
                continue
            if status == 200:
                return self._tokens(body, None)
            code, message = self._error(status, body)
            if code == "authorization_pending":
                continue
            if code == "slow_down":
                interval += SLOW_DOWN_STEP
                continue
            if code == "access_denied":
                raise AuthorizationDenied("The Coway sign-in was declined", error=code)
            if code == "expired_token":
                raise AuthorizationExpired(
                    "The Coway sign-in code expired before it was approved", error=code
                )
            raise DeviceFlowError(message, error=code)

    # ------------------------------------------------------------------
    # Token upkeep
    # ------------------------------------------------------------------

    async def refresh(self, tokens: DeviceFlowTokens) -> DeviceFlowTokens:
        """Trade the refresh token for new tokens.

        Raises ``SessionExpired`` when Coway no longer accepts the refresh
        token: the user has to sign in again. Other failures leave the
        session intact and are safe to retry.
        """
        endpoints = await self._endpoints()
        form = {
            "grant_type": "refresh_token",
            "refresh_token": tokens.refresh_token,
            "client_id": self.client_id,
        }
        status, body = await self._read("post", endpoints["token_endpoint"], data=form)
        if status == 200:
            return self._tokens(body, tokens)
        code, message = self._error(status, body)
        if code == "invalid_grant":
            raise SessionExpired("The Coway sign-in is no longer valid. Sign in again.")
        raise DeviceFlowError(message, error=code)

    async def revoke(self, tokens: DeviceFlowTokens) -> bool:
        """Sign out by revoking the refresh token. Never raises.

        Returns whether Coway confirmed it. A failure only means the
        sign-in stays listed on the account until it expires.
        """
        try:
            endpoints = await self._endpoints()
            url = endpoints.get("revocation_endpoint")
            if url is None:
                return False
            form = {
                "token": tokens.refresh_token,
                "token_type_hint": "refresh_token",
                "client_id": self.client_id,
            }
            async with self._http._request("post", url, data=form) as resp:  # noqa: SLF001
                status = resp.status
        except Exception as exc:  # noqa: BLE001 - sign-out is best effort
            LOGGER.debug("Coway ID revocation failed: %s", type(exc).__name__)
            return False
        return status == 200


class DeviceFlowAuth:
    """Keeps device-flow tokens fresh and hands out a valid access token.

    An instance is a :class:`~pycoway.account.auth.TokenProvider`, and
    :meth:`token_rejected` is a matching
    :class:`~pycoway.account.auth.TokenRejectedCallback`. Use
    :meth:`pycoway.CowayClient.from_device_flow` to wire both.

    ``on_tokens_updated`` is awaited with every new set of tokens before the
    new access token is handed out, so a rotated refresh token is saved
    before it is relied on.
    """

    def __init__(
        self,
        flow: CowayDeviceFlow,
        tokens: DeviceFlowTokens,
        *,
        on_tokens_updated: TokensUpdatedCallback | None = None,
        refresh_margin: int = TOKEN_REFRESH_MARGIN,
    ) -> None:
        self._flow = flow
        self._tokens = tokens
        self._on_tokens_updated = on_tokens_updated
        self._refresh_margin = refresh_margin
        # One refresh at a time: two racing on a rotating refresh token
        # would invalidate each other and end the session.
        self._lock = asyncio.Lock()

    @property
    def tokens(self) -> DeviceFlowTokens:
        """The current tokens."""
        return self._tokens

    @property
    def subject(self) -> str | None:
        """Stable Coway account identifier, when the ID token is known."""
        return self._tokens.subject

    async def __call__(self) -> str:
        """Return a valid access token, refreshing it when it is about to expire."""
        async with self._lock:
            tokens = self._tokens
            remaining = tokens.expires_at - time.time()
            if tokens.access_token and remaining > self._refresh_margin:
                return tokens.access_token
            try:
                return (await self._refresh_locked()).access_token
            except CowayConnectionError, RateLimited:
                # Coway ID cannot answer now, but the token has not run out yet.
                if tokens.access_token and remaining > 0:
                    LOGGER.debug("Coway ID refresh failed; using the token that is still valid")
                    return tokens.access_token
                raise

    async def token_rejected(self, token: str) -> None:
        """Replace a token the API refused, unless it was replaced already."""
        async with self._lock:
            if token == self._tokens.access_token:
                await self._refresh_locked()

    async def refresh(self) -> DeviceFlowTokens:
        """Refresh now, whatever the expiry time says."""
        async with self._lock:
            return await self._refresh_locked()

    async def revoke(self) -> bool:
        """Sign out. Best effort, never raises."""
        async with self._lock:
            return await self._flow.revoke(self._tokens)

    async def _refresh_locked(self) -> DeviceFlowTokens:
        tokens = await self._flow.refresh(self._tokens)
        self._tokens = tokens
        if self._on_tokens_updated is not None:
            await self._on_tokens_updated(tokens)
        return tokens
