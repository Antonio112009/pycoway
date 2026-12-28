"""Minimal stand-ins for aiohttp's ``ClientSession`` and ``ClientResponse``.

They let the real client code run end to end (device flow, account setup,
request wrapper, polls, control commands) without a network. Third-party mocking
libraries keep breaking on aiohttp's private response constructor, so the
fakes only implement the handful of attributes pycoway actually touches.
"""

import asyncio
import inspect
import json
from typing import Any

from yarl import URL

from pycoway.constants import CATEGORY_NAME, Endpoint

USER_INFO_URL = f"{Endpoint.BASE_URI}{Endpoint.USER_INFO}"
PLACES_URL = f"{Endpoint.BASE_URI}{Endpoint.PLACES}"

DEFAULT_PLACE = {"placeId": "p1", "placeName": "Home", "deviceCnt": 1}
POLL_DEVICE = {
    "categoryName": CATEGORY_NAME,
    "deviceSerial": "S1",
    "dvcNick": "Bedroom",
    "modelCode": "02EUZ",
    "placeId": "p1",
    "productModel": "AP-1234X",
}
POLL_CONNECTION_URL = f"{Endpoint.BASE_URI}{Endpoint.DEVICES}/S1/connection"
POLL_STATUS_URL = f"{Endpoint.BASE_URI}{Endpoint.DEVICES}/S1/status"
POLL_IAQ_URL = f"{Endpoint.BASE_URI}{Endpoint.AIR_DEVICES}/S1/iaq-info"
POLL_TIMER_URL = f"{Endpoint.BASE_URI}{Endpoint.AIR_DEVICES}/S1/timer"
POLL_SUPPLIES_URL = f"{PLACES_URL}/p1/devices/S1/supplies"
POLL_COMMAND_URL = f"{PLACES_URL}/p1/devices/S1/control-status"


def _route_key(method: str, url: str) -> tuple[str, str]:
    return method.lower(), str(URL(str(url)).with_query(None))


class FakeResponse:
    """Just enough of ``aiohttp.ClientResponse`` for pycoway's code paths."""

    def __init__(
        self,
        *,
        status: int = 200,
        json_data: Any = None,
        text: str = "",
        content_type: str = "application/json",
        url: str = "",
        reason: str = "OK",
        read_error: BaseException | None = None,
    ) -> None:
        self.status = status
        self.reason = reason
        self.content_type = content_type
        self.url = URL(url)
        self._json = json_data
        self._text = text if text or json_data is None else json.dumps(json_data)
        self._read_error = read_error

    async def text(self) -> str:
        if self._read_error is not None:
            raise self._read_error
        return self._text

    async def json(self) -> Any:
        if self._read_error is not None:
            raise self._read_error
        if self._json is None:
            raise ValueError("response body is not JSON")
        return self._json


class _FakeRequestContext:
    """Mimics the ``async with session.get(...) as resp`` context manager."""

    def __init__(self, session: FakeSession, method: str, url: str, kwargs: dict) -> None:
        self._session = session
        self._method = method
        self._url = url
        self._kwargs = kwargs

    async def __aenter__(self) -> FakeResponse:
        outcome = self._session._resolve(self._method, self._url)
        if callable(outcome) and not isinstance(outcome, BaseException):
            outcome = outcome(**self._kwargs)
            if inspect.isawaitable(outcome):
                outcome = await outcome
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def __aexit__(self, *exc: Any) -> None:
        return None


class FakeSession:
    """Routes ``get``/``post`` calls to canned outcomes and records every call.

    An outcome is a :class:`FakeResponse`, an exception instance (raised
    when the request is entered, like a connection failure), or a callable
    taking the request kwargs and returning either of those, optionally
    asynchronously. A queue of outcomes is consumed in order; the last one
    is reused once the queue is drained.
    """

    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], list[Any]] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.closed = False

    def add(self, method: str, url: str, *outcomes: Any) -> None:
        """Set the outcome queue for a route, replacing any previous one."""
        self._routes[_route_key(method, url)] = list(outcomes)

    def requests(self, method: str, url: str) -> list[dict[str, Any]]:
        """Return the kwargs of every recorded call to a route, in order."""
        key = _route_key(method, url)
        return [kwargs for m, u, kwargs in self.calls if _route_key(m, u) == key]

    def _resolve(self, method: str, url: str) -> Any:
        queue = self._routes.get(_route_key(method, url))
        if not queue:
            raise AssertionError(f"unexpected {method.upper()} {url}")
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def _start(self, method: str, url: str, kwargs: dict[str, Any]) -> _FakeRequestContext:
        self.calls.append((method, str(url), kwargs))
        return _FakeRequestContext(self, method, str(url), kwargs)

    def get(self, url: str, **kwargs: Any) -> _FakeRequestContext:
        return self._start("get", url, kwargs)

    def post(self, url: str, **kwargs: Any) -> _FakeRequestContext:
        return self._start("post", url, kwargs)

    async def close(self) -> None:
        self.closed = True


class FakeTokenProvider:
    """An async token provider handing out whatever ``token`` currently holds.

    ``calls`` counts how often the client asked. ``delay`` makes each call
    yield to the event loop, and ``max_in_flight`` records how many calls
    ever overlapped, which is what lets concurrency tests prove the client
    serialises them behind its token lock.
    """

    def __init__(self, token: str | None = "acc-1", *, delay: float = 0.0) -> None:
        self.token = token
        self.delay = delay
        self.calls = 0
        self.max_in_flight = 0
        self._in_flight = 0

    async def __call__(self) -> str:
        self.calls += 1
        self._in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self._in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            # Tests set ``token`` to "" or None to model a broken provider.
            return self.token  # type: ignore[return-value]
        finally:
            self._in_flight -= 1


def add_account_routes(session: FakeSession, places: list[dict[str, Any]] | None = None) -> None:
    """Register the account setup ``login()`` runs: the country code and places."""
    session.add(
        "get",
        USER_INFO_URL,
        FakeResponse(json_data={"data": {"memberInfo": {"countryCode": "US"}}}),
    )
    session.add(
        "get",
        PLACES_URL,
        FakeResponse(
            json_data={"data": {"content": [DEFAULT_PLACE] if places is None else places}}
        ),
    )


def ok(data: Any) -> FakeResponse:
    """A successful answer of a documented endpoint carrying ``data``."""
    return FakeResponse(json_data={"code": "S1000", "message": "OK", "data": data})


def result_code(code: str) -> FakeResponse:
    """A 200 answer that Coway marked with a result code other than success."""
    return FakeResponse(json_data={"code": code, "message": "rejected", "data": None})


def status_ok(attributes: dict[str, Any] | None = None) -> FakeResponse:
    """A status answer; by default the device is on, in auto mode, at speed 2."""
    attrs = {"0001": 1, "0002": 1, "0003": 2} if attributes is None else attributes
    return ok({"statusInfo": {"requestId": "000000000004E-01", "attributes": attrs}})


def firmware_ok(version: str | None) -> FakeResponse:
    """A firmware answer; the Wi-Fi module comes first to catch a wrong pick."""
    return ok(
        {
            "versions": [
                {"category": "FIRMWARE", "type": "WIFI", "currentVersion": "100132"},
                {"category": "FIRMWARE", "type": "MCU", "currentVersion": version},
            ],
            "hasUpdate": False,
        }
    )


def device_urls(serial: str, place_id: str = "p1") -> dict[str, str]:
    """The URL of every read one device's poll can send, by short name."""
    base = Endpoint.BASE_URI
    return {
        "connection": f"{base}{Endpoint.DEVICES}/{serial}/connection",
        "status": f"{base}{Endpoint.DEVICES}/{serial}/status",
        "iaq": f"{base}{Endpoint.AIR_DEVICES}/{serial}/iaq-info",
        "timer": f"{base}{Endpoint.AIR_DEVICES}/{serial}/timer",
        "supplies": f"{PLACES_URL}/{place_id}/devices/{serial}/supplies",
        "sensor": f"{base}{Endpoint.DEVICES}/{serial}/sensor",
        "firmware": f"{Endpoint.FIRMWARE}/{place_id}/devices/{serial}",
    }


def add_device_routes(
    session: FakeSession, serial: str = "S1", place_id: str = "p1", **overrides: Any
) -> dict[str, str]:
    """Register one healthy device's reads; ``overrides`` replace single ones.

    An override is one outcome or a tuple of outcomes queued in order.
    Returns the URLs by short name (see :func:`device_urls`).
    """
    urls = device_urls(serial, place_id)
    outcomes: dict[str, Any] = {
        "connection": ok({"isConnection": True}),
        "status": status_ok(),
        "iaq": ok({"pmType": "pm25", "iaqValue": 7, "iaqGrade": 1, "iaqList": []}),
        "timer": ok({"offTimer": "0"}),
        "supplies": ok({"suppliesList": []}),
        "sensor": ok({"sensorInfo": {"attributes": {"0007": 318}}}),
        "firmware": firmware_ok("V1.0.0.1"),
    }
    unknown = set(overrides) - set(outcomes)
    if unknown:
        raise AssertionError(f"unknown device route(s): {sorted(unknown)}")
    outcomes.update(overrides)
    for name, outcome in outcomes.items():
        queue = outcome if isinstance(outcome, tuple) else (outcome,)
        session.add("get", urls[name], *queue)
    return urls


def add_poll_routes(session: FakeSession) -> None:
    """Register everything one poll of ``POLL_DEVICE`` and a power command request."""
    session.add(
        "get",
        f"{PLACES_URL}/p1/devices",
        FakeResponse(json_data={"data": {"content": [POLL_DEVICE]}}),
    )
    session.add(
        "get",
        f"{Endpoint.BASE_URI}{Endpoint.NOTICES}",
        FakeResponse(json_data={"data": {"content": []}}),
    )
    add_device_routes(session)
    session.add(
        "post", POLL_COMMAND_URL, FakeResponse(json_data={"code": "S1000", "message": "OK"})
    )
