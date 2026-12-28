"""Data-fetching layer for Coway IoCare purifiers."""

import asyncio
import logging
from dataclasses import replace
from time import monotonic
from typing import TYPE_CHECKING, Any

from pycoway.account.maintenance import CowayMaintenanceClient
from pycoway.constants import (
    CATEGORY_NAME,
    DEFAULT_REGION,
    DEVICE_OFFLINE,
    TIMEOUT,
    Endpoint,
    Header,
)
from pycoway.devices.capabilities import capabilities_for
from pycoway.devices.models import CowayPurifier, DeviceAttributes, PurifierData
from pycoway.devices.parser import (
    build_filter_dict,
    build_purifier,
    extract_parsed_info,
    parse_light_sensor,
    parse_mcu_version,
)
from pycoway.exceptions import (
    AuthError,
    CowayError,
    NoPurifiers,
    RateLimited,
    ServerMaintenance,
)
from pycoway.transport.http import ResultCodeError, dict_rows, response_data

if TYPE_CHECKING:
    from collections.abc import Awaitable, Sequence

    from aiohttp import ClientSession

    from pycoway.account.auth import TokenProvider, TokenRejectedCallback

LOGGER = logging.getLogger(__name__)

ACCOUNT_ERRORS = (AuthError, RateLimited, ServerMaintenance)
FILTER_CACHE_SECONDS = 600
FIRMWARE_CACHE_SECONDS = 6 * 3600
FIRMWARE_RETRY_SECONDS = 600


def _unwrap_results[T](results: Sequence[T | BaseException], labels: Sequence[str]) -> list[T]:
    """Return the successful results of ``gather(..., return_exceptions=True)``.

    The first failure is raised. Every other failure is logged first, so a
    second device (or place) failing for a different reason does not vanish
    silently behind the exception that propagates.
    """

    values: list[T] = []
    failures: list[tuple[str, BaseException]] = []
    for label, result in zip(labels, results, strict=True):
        if isinstance(result, BaseException):
            failures.append((label, result))
        else:
            values.append(result)

    if failures:
        first_label, first_exc = failures[0]
        for label, exc in failures[1:]:
            LOGGER.warning(
                "%s also failed (%s); raising the error for %s",
                label,
                type(exc).__name__,
                first_label,
            )
        raise first_exc
    return values


class CowayDataClient(CowayMaintenanceClient):
    """Fetches purifier inventories, filter status, and timer data."""

    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        session: ClientSession | None = None,
        timeout: int = TIMEOUT,
        timezone: str | None = None,
        on_token_rejected: TokenRejectedCallback | None = None,
    ) -> None:
        super().__init__(
            token_provider,
            session=session,
            timeout=timeout,
            timezone=timezone,
            on_token_rejected=on_token_rejected,
        )
        self._filters: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
        # Monotonic time of the next read, and the last known version.
        self._firmware: dict[tuple[str, str], tuple[float, str | None]] = {}

    async def _fetch_place_devices(
        self, place: dict[str, Any], headers: dict[str, str], params: dict[str, str]
    ) -> list[dict[str, Any]]:
        """Fetch the purifiers registered at a single place."""

        url = f"{Endpoint.BASE_URI}{Endpoint.PLACES}/{place['placeId']}/devices"

        response = await self._get_endpoint(url, headers, params)
        if "error" in response:
            raise CowayError(
                f"Failed to get devices for Place ID: {place.get('placeId')} "
                f"Response: {response['error']}"
            )

        devices = dict_rows(response_data(response).get("content"))
        purifiers = [d for d in devices if d.get("categoryName") == CATEGORY_NAME]
        for device in purifiers:
            # Device requests are sent to the region of the device's place.
            device.setdefault("placeId", place.get("placeId"))
            device["region"] = place.get("region") or DEFAULT_REGION
        return purifiers

    async def _get_purifiers(self) -> list[dict[str, Any]]:
        """Get all purifiers linked to Coway account."""

        if not self.places:
            LOGGER.debug("No places loaded. Doing initial login")
            await self.login()

        params = {"pageIndex": "0", "pageSize": "100"}
        headers = await self._create_endpoint_header()

        places = []
        for place in self.places or []:
            if place.get("deviceCnt"):
                places.append(place)

        # A rejected token propagates as TokenRejected: the public entry
        # points wrap this in _with_token_recovery, which renews the token once.
        results = await asyncio.gather(
            *(self._fetch_place_devices(place, headers, params) for place in places),
            return_exceptions=True,
        )

        labels = [f"place {n}" for n in range(1, len(places) + 1)]
        purifiers: list[dict[str, Any]] = []
        for devices in _unwrap_results(results, labels):
            purifiers.extend(devices)
        return purifiers

    async def _discover(self) -> list[dict[str, Any]]:
        """List the account's purifiers for both the batch and device interfaces."""

        LOGGER.debug("Getting purifiers data")
        purifiers = await self._get_purifiers()
        if not purifiers:
            raise NoPurifiers(
                "No purifiers found for any IoCare+ places associated with the account."
            )
        return purifiers

    async def _get_purifiers_data(self) -> PurifierData:
        """Poll all devices in one account snapshot."""
        purifiers = await self._discover()
        # The notice is informational: a failure to fetch or parse it must
        # not fail the purifier update. Token and maintenance errors still
        # propagate, since every other request would hit them too.
        try:
            await self.async_server_maintenance_notice()
        except ACCOUNT_ERRORS:
            raise
        except CowayError:
            LOGGER.warning("Could not fetch the Coway maintenance notice")

        # All per-device fetches are independent, so build every purifier
        # concurrently. Token checks are serialised by the auth lock, and the
        # provider decides whether a refresh is due.
        results = await asyncio.gather(
            *(self._build_purifier_from_device(self._build_device_attr(dev)) for dev in purifiers),
            return_exceptions=True,
        )
        # A local failure should only mark that purifier unavailable. Auth,
        # maintenance, cancellation and unexpected exceptions affect the batch.
        device_data: dict[str, CowayPurifier] = {}
        failed: list[str] = []
        for dev, result in zip(purifiers, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, CowayError) or isinstance(result, ACCOUNT_ERRORS):
                    raise result
                serial = dev.get("deviceSerial") or dev.get("barcode")
                if not serial:
                    raise result
                failed.append(serial)
            elif result.device_attr.device_id:
                device_data[result.device_attr.device_id] = result
        if not device_data:
            _unwrap_results(results, [f"purifier {n}" for n in range(1, len(results) + 1)])
            raise NoPurifiers("No identified purifiers returned")
        if failed:
            LOGGER.warning("Could not update %d purifier(s)", len(failed))
        return PurifierData(purifiers=device_data, failed_device_ids=tuple(failed))

    async def _optional[T](self, request: Awaitable[T], fallback: T) -> T:
        """Isolate an unavailable supplemental endpoint from core device status."""
        try:
            return await request
        except ACCOUNT_ERRORS:
            raise
        except CowayError:
            LOGGER.debug("Optional purifier data unavailable")
            return fallback

    async def _filter_snapshot(self, place: str, serial: str, name: str) -> list[dict[str, Any]]:
        key = (place, serial)
        cached = self._filters.get(key)
        if cached and monotonic() - cached[0] < FILTER_CACHE_SECONDS:
            return cached[1]
        rows = await self._fetch_filter_status(place, serial, name)
        if rows:
            self._filters[key] = (monotonic(), rows)
        return rows

    async def _firmware_snapshot(self, attr: DeviceAttributes) -> str | None:
        """Return the main board version, which only changes with an update."""
        key = (str(attr.place_id or ""), str(attr.device_id))
        due, version = self._firmware.get(key, (0.0, None))
        if key in self._firmware and monotonic() < due:
            return version
        data = await self._optional(self._get_firmware(attr), None)
        found = parse_mcu_version(data) if data else None
        delay = FIRMWARE_CACHE_SECONDS if found else FIRMWARE_RETRY_SECONDS
        version = found or version
        self._firmware[key] = (monotonic() + delay, version)
        return version

    async def _build_purifier_from_device(self, attr: DeviceAttributes) -> CowayPurifier:
        """Read one device from the documented endpoints and build it."""
        nick = attr.name
        serial = attr.device_id
        if not serial:
            raise CowayError(f"Purifier {nick} has neither a serial number nor a barcode.")
        place_id = str(attr.place_id or "")

        # Coway asks to check the connection first: an offline device
        # answers the other endpoints with stale values or an error code.
        connected = await self._optional(self._get_connection(attr), None)
        if connected is False:
            cached = self._filters.get((place_id, serial))
            filter_info = cached[1] if cached else []
            parsed_info = extract_parsed_info({}, {}, False)
            parsed_info["mcu_version"] = self._firmware.get((place_id, serial), (0.0, None))[1]
        else:
            # Models that only report a grade carry it in the status, so
            # their air quality endpoint is not read at all.
            capabilities = capabilities_for(attr)
            grade_only = capabilities.particle_grade_only
            # Drain all requests before token recovery so no stale work
            # remains in flight when the next attempt starts.
            results = await asyncio.gather(
                self._get_status(attr),
                _nothing() if grade_only else self._optional(self._get_air_quality(attr), {}),
                self._optional(self._filter_snapshot(place_id, serial, nick or serial), []),
                self._optional(self._get_timer(attr), {}),
                self._optional(self._get_sensor(attr), {})
                if capabilities.light_sensor
                else _nothing(),
                self._firmware_snapshot(attr),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, ACCOUNT_ERRORS):
                    raise result
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            status_data, air_data, filter_info, timer_data, light_data, mcu_version = results
            if air_data is None:
                # The air quality endpoint reported the device offline.
                connected, air_data = False, {}
            parsed_info = extract_parsed_info(status_data, air_data, connected, timer_data)
            parsed_info["light_sensor"] = parse_light_sensor(light_data)
            parsed_info["mcu_version"] = mcu_version

        parsed_info["filter_info"] = build_filter_dict(filter_info)
        return build_purifier(replace(attr), parsed_info, raw_filters=filter_info)

    async def _fetch_filter_status(
        self, place_id: str, serial: str, name: str
    ) -> list[dict[str, Any]]:
        """Fetch Pre-filter and MAX2 filter states."""

        await self._check_token()

        url = f"{Endpoint.BASE_URI}{Endpoint.PLACES}/{place_id}/devices/{serial}/supplies"
        headers = self._build_auth_header(region=self._place_region(place_id))
        params = {
            "membershipYn": "N",
            "langCd": Header.ACCEPT_LANG,
        }
        response = await self._get_endpoint(url, headers, params)
        if "error" in response:
            raise CowayError(
                f"Failed to get filter status for purifier {name}: {response['error']}"
            )
        supplies = dict_rows(response_data(response).get("suppliesList"))
        return [
            row for row in supplies if row.get("filterRemainStatus") not in ("NONE", "UNAVAILABLE")
        ]

    def _place_region(self, place_id: str) -> str:
        """Return the region of a place, as the places list reported it."""
        for place in self.places or []:
            if str(place.get("placeId")) == place_id and place.get("region"):
                return str(place["region"])
        return DEFAULT_REGION

    @staticmethod
    def _build_device_attr(dev: dict[str, Any]) -> DeviceAttributes:
        """Build a DeviceAttributes from a row of the place's device list."""
        return DeviceAttributes(
            device_id=dev.get("deviceSerial") or dev.get("barcode"),
            model=None,
            model_code=dev.get("productModel") or dev.get("dvcModel"),
            code=dev.get("modelCode") or dev.get("prodType"),
            name=dev.get("dvcNick"),
            place_id=dev.get("placeId"),
            region=dev.get("region"),
        )

    async def _get_device(
        self, attr: DeviceAttributes, base: str, leaf: str, **params: str
    ) -> dict[str, Any]:
        """GET one documented device endpoint and return its ``data``."""
        url = f"{Endpoint.BASE_URI}{base}/{attr.device_id}/{leaf}"
        return await self._get_device_url(attr, url, leaf, **params)

    async def _get_device_url(
        self, attr: DeviceAttributes, url: str, leaf: str, **params: str
    ) -> dict[str, Any]:
        """GET a device URL in the region of the device's place."""

        await self._check_token()
        headers = self._build_auth_header(region=attr.region or DEFAULT_REGION)
        response = await self._get_endpoint(url, headers, params or None)
        if "error" in response:
            raise CowayError(f"Could not read {leaf} for a purifier: {response['error']}")
        return response_data(response)

    async def _get_connection(self, attr: DeviceAttributes) -> bool | None:
        """Return whether the device is connected to the Coway server."""
        connected = (await self._get_device(attr, Endpoint.DEVICES, "connection")).get(
            "isConnection"
        )
        return connected if isinstance(connected, bool) else None

    async def _get_status(self, attr: DeviceAttributes) -> dict[str, Any]:
        """Fetch power, mode, fan speed and the air quality grade."""
        return await self._get_device(attr, Endpoint.DEVICES, "status")

    async def _get_air_quality(self, attr: DeviceAttributes) -> dict[str, Any] | None:
        """Fetch the sensor readings, or None when Coway reports the device offline."""
        region = attr.region or DEFAULT_REGION
        try:
            return await self._get_device(attr, Endpoint.AIR_DEVICES, "iaq-info", region=region)
        except ResultCodeError as err:
            if err.code == DEVICE_OFFLINE:
                return None
            raise

    async def _get_timer(self, attr: DeviceAttributes) -> dict[str, Any]:
        """Fetch the off timer."""
        return await self._get_device(attr, Endpoint.AIR_DEVICES, "timer")

    async def _get_sensor(self, attr: DeviceAttributes) -> dict[str, Any]:
        """Fetch the raw sensor readings, of which only the light is documented."""
        return await self._get_device(attr, Endpoint.DEVICES, "sensor")

    async def _get_firmware(self, attr: DeviceAttributes) -> dict[str, Any]:
        """Fetch the installed firmware versions."""
        url = f"{Endpoint.FIRMWARE}/{attr.place_id}/devices/{attr.device_id}"
        return await self._get_device_url(attr, url, "firmware")


async def _nothing() -> dict[str, Any]:
    """Stand in for a request that is not sent."""
    return {}
