"""Exceptions for Coway IoCare."""


class CowayError(Exception):
    """Error from Coway api."""


class CowayConnectionError(CowayError):
    """Network-level failure while talking to the Coway API.

    Wraps aiohttp connection errors, timeouts and truncated payloads so
    callers only need to handle the ``CowayError`` hierarchy. The
    original aiohttp exception is available as ``__cause__``.
    """


class AuthError(CowayError):
    """Authentication issue from Coway api."""


class TokenRejected(AuthError):
    """Coway rejected the access token (expired or failed verification).

    The client recovers from this on its own by logging in again and
    retrying once, so callers normally never see it. It subclasses
    ``AuthError`` for code that calls the low-level request helpers.
    ``token`` is the rejected access token when the request carried one.
    """

    def __init__(self, message: str = "Coway rejected the access token") -> None:
        super().__init__(message)
        self.token: str | None = None


class SessionExpired(AuthError):
    """Coway no longer accepts the stored device-flow sign-in.

    The refresh token has expired, was revoked, or was pushed out by a
    newer sign-in. Only a new device-flow sign-in by the user fixes it.
    """


class DeviceFlowError(CowayError):
    """The Coway ID device flow failed.

    ``error`` is the OAuth error code from Coway ID when it sent one, for
    example ``invalid_client`` for an unknown client id.
    """

    def __init__(self, message: str, *, error: str | None = None) -> None:
        super().__init__(message)
        self.error = error


class AuthorizationDenied(DeviceFlowError):
    """The user declined the sign-in on the approval screen."""


class AuthorizationExpired(DeviceFlowError):
    """The sign-in code ran out before the user approved it."""


class PasswordExpired(CowayError):
    """Coway API indicating password has expired."""


class ServerMaintenance(CowayError):
    """Coway API indicating servers are undergoing maintenance."""


class RateLimited(CowayError):
    """Coway API indicating account has been rate-limited."""

    def __init__(
        self, message: str = "Coway rate limit reached", *, retry_after: int | None = None
    ):
        super().__init__(message)
        self.retry_after = retry_after


class NoPlaces(CowayError):
    """Coway API indicating account has no places defined."""


class NoPurifiers(CowayError):
    """Coway API indicating account has no purifiers."""
