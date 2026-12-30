"""Parsing logic for building CowayPurifier objects from raw API data."""

import logging
from typing import Any

from bs4 import BeautifulSoup

from pycoway.constants import LIGHT_SENSOR, CommandCode, StatusCode
from pycoway.devices.capabilities import capabilities_for
from pycoway.devices.models import CowayPurifier, DeviceAttributes, FilterInfo

LOGGER = logging.getLogger(__name__)


def build_filter_dict(filter_info: list[dict[str, Any]]) -> dict[str, Any]:
    """Organise raw filter list into a dict keyed by filter type."""

    result: dict[str, Any] = {}
    for dev_filter in filter_info:
        filter_name = str(dev_filter.get("supplyNm", "")).casefold()
        if filter_name == "pre-filter":
            result["pre-filter"] = dev_filter
        elif filter_name == "max2 filter" or filter_name == "max2":
            result["max2"] = dev_filter
        elif filter_name in ("deodor filter", "odor filter", "deodorization filter"):
            result["odor-filter"] = dev_filter

    # Coway names the main filter differently on some models. Take it when it
    # is the only filter left, so an unknown name does not hide its reading.
    if "max2" not in result:
        unnamed = [
            row
            for row in filter_info
            if row not in result.values()
            and row.get("preFilterYn") != "Y"
            and not any(
                word in str(row.get("supplyNm", "")).casefold()
                for word in ("pre-filter", "odor", "charcoal", "carbon")
            )
        ]
        if len(unnamed) == 1:
            result["max2"] = unnamed[0]
    return result


def _parse_supply_description(html_content: str) -> str | None:
    """Extract plain text from the supply HTML content snippet."""
    if not html_content:
        return None
    soup = BeautifulSoup(html_content, "html.parser")
    text = soup.get_text(strip=True)
    return text or None


def build_filter_info_list(filter_info: list[dict[str, Any]]) -> list[FilterInfo]:
    """Build a list of FilterInfo objects from raw supply data."""

    result: list[FilterInfo] = []
    for supply in filter_info:
        pollutants = [
            p.get("pollutionNm", "") for p in supply.get("pollutions", []) if p.get("pollutionNm")
        ]
        result.append(
            FilterInfo(
                name=supply.get("supplyNm"),
                filter_remain=supply.get("filterRemain"),
                filter_remain_status=supply.get("filterRemainStatus"),
                replace_cycle=supply.get("replaceCycle"),
                replace_cycle_unit=supply.get("replaceCycleUnit"),
                last_date=supply.get("lastDate") or None,
                next_date=supply.get("nextDate") or None,
                pollutants=pollutants,
                description=_parse_supply_description(supply.get("supplyContent", "")),
                pre_filter=supply.get("preFilterYn") == "Y",
                server_reset=supply.get("serverResetFilterYn") == "Y",
            )
        )
    return result


def _online(value: object) -> bool | None:
    """Coway uses flags, numbers and nested status records across its APIs."""
    if isinstance(value, dict):
        value = value.get("isOnline", value.get("netStatus"))
    if isinstance(value, str):
        value = value.strip().casefold()
    if value in (True, "1", "true", "online", "y"):
        return True
    if value in (False, "0", "false", "offline", "n"):
        return False
    return None


_CONCENTRATIONS = {"pm25": "pm_2_5", "pm10": "pm_10", "co2": "co2"}


def _grade(value: object) -> int | None:
    """Return a 1-4 grade. Zero and a missing key mean no grade."""
    grade = _safe_int(value)
    return grade if grade else None


def parse_light_sensor(data: dict[str, Any]) -> int | None:
    """Return the raw light reading from the ``data`` of the sensor endpoint."""
    sensor_info = data.get("sensorInfo")
    attributes = sensor_info.get("attributes") if isinstance(sensor_info, dict) else None
    return _safe_int(attributes.get(LIGHT_SENSOR)) if isinstance(attributes, dict) else None


def parse_mcu_version(data: dict[str, Any]) -> str | None:
    """Return the main board version from the ``data`` of the firmware endpoint."""
    versions = data.get("versions")
    for entry in versions if isinstance(versions, list) else []:
        if isinstance(entry, dict) and entry.get("type") == "MCU":
            return str(entry["currentVersion"]) if entry.get("currentVersion") else None
    return None


def extract_parsed_info(
    status_data: dict[str, Any],
    iaq_data: dict[str, Any],
    connected: bool | None,
    timer_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the parsed-info dict from the documented device endpoints.

    ``status_data`` is the ``data`` of the status endpoint, ``iaq_data``
    the ``data`` of the air quality endpoint (empty on models that only
    report a grade) and ``timer_data`` the ``data`` of the timer endpoint.
    The returned dict has the shape :func:`build_purifier` expects.
    """

    status_info = status_data.get("statusInfo")
    raw_status = status_info.get("attributes") if isinstance(status_info, dict) else None
    status_attrs: dict[str, Any] = {}
    for key, value in (raw_status if isinstance(raw_status, dict) else {}).items():
        converted = _safe_int(value)
        status_attrs[key] = converted if converted is not None else value

    # The overall reading and the per-sensor list share one shape.
    sensor_info: dict[str, int] = {}
    others = iaq_data.get("iaqList")
    readings = [iaq_data, *(others if isinstance(others, list) else [])]
    for reading in readings:
        if not isinstance(reading, dict):
            continue
        field = _CONCENTRATIONS.get(str(reading.get("pmType") or "").casefold())
        value = _safe_int(reading.get("iaqValue"))
        if field and value is not None:
            sensor_info.setdefault(field, value)

    # The purifier's own grade drives its indicator light. PM10 wins when
    # both are present; the air quality endpoint is the fallback.
    aq_grade = (
        _grade(status_attrs.get(StatusCode.PM10_GRADE))
        or _grade(status_attrs.get(StatusCode.PM25_GRADE))
        or _grade(iaq_data.get("iaqGrade"))
    )

    timer = _safe_int((timer_data or {}).get("offTimer"))

    return {
        "connected": connected,
        "sensor_info": sensor_info,
        "status_info": status_attrs,
        "aq_grade": aq_grade,
        "filter_info": {},
        "timer_info": timer,
    }


def build_purifier(
    device_attr: DeviceAttributes,
    parsed_info: dict[str, Any],
    raw_filters: list[dict[str, Any]] | None = None,
) -> CowayPurifier:
    """Construct a CowayPurifier dataclass from parsed API data."""

    status = parsed_info["status_info"]
    sensor = parsed_info["sensor_info"]
    filters = parsed_info["filter_info"]

    def remaining(key: str) -> int | None:
        value: int | None = filters[key].get("filterRemain") if key in filters else None
        return value

    mode_value = status.get(CommandCode.MODE)
    light = status.get(CommandCode.LIGHT)

    return CowayPurifier(
        device_attr=device_attr,
        network_status=parsed_info["connected"],
        mcu_version=parsed_info.get("mcu_version"),
        is_on=_online(status.get(CommandCode.POWER)),
        auto_mode=mode_value == 1 if mode_value is not None else None,
        eco_mode=mode_value == 6 if mode_value is not None else None,
        night_mode=mode_value == 2 if mode_value is not None else None,
        rapid_mode=mode_value == 5 if mode_value is not None else None,
        fan_speed=status.get(CommandCode.FAN_SPEED),
        # "0007" semantics are model-dependent: basic models report 2 for
        # on; multi-mode models (250S/IconS) invert this — consumers with
        # those models should compare light_mode against LightMode instead
        # (LightMode is an IntEnum, so it compares equal to this int).
        light_on=light == 2 if light is not None else None,
        light_mode=light,
        button_lock=(
            status.get(CommandCode.BUTTON_LOCK)
            if capabilities_for(device_attr).button_lock
            else None
        ),
        timer=parsed_info["timer_info"],
        timer_remaining=status.get(CommandCode.TIMER),
        pre_filter_pct=remaining("pre-filter"),
        max2_pct=remaining("max2"),
        odor_filter_pct=remaining("odor-filter"),
        aq_grade=parsed_info["aq_grade"],
        particulate_matter_2_5=sensor.get("pm_2_5"),
        particulate_matter_10=sensor.get("pm_10"),
        carbon_dioxide=sensor.get("co2"),
        light_sensor=parsed_info.get("light_sensor"),
        pre_filter_change_frequency=(
            filters["pre-filter"].get("replaceCycle") if "pre-filter" in filters else None
        ),
        smart_mode_sensitivity=status.get(CommandCode.SMART_SENSITIVITY),
        filters=build_filter_info_list(raw_filters) if raw_filters else None,
    )


def _safe_int(value: Any) -> int | None:
    """Convert a value to int if possible, otherwise return None."""
    if value is None or value == "":
        return None
    try:
        return int(value)
    except ValueError, TypeError:
        return None
