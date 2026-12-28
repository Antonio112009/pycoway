"""Data classes for Coway IoCare Purifiers."""

from dataclasses import dataclass

from .capabilities import DeviceCapabilities, capabilities_for


@dataclass(slots=True)
class DeviceAttributes:
    """Device identification attributes for a Coway purifier."""

    device_id: str | None
    model: str | None
    model_code: str | None
    code: str | None
    name: str | None
    place_id: str | None
    # Region of the place the device is registered at (NUS, EUR or GBR).
    region: str | None = None


@dataclass(slots=True)
class FilterInfo:
    """Detailed information about a single purifier filter/supply."""

    name: str | None
    filter_remain: int | None
    filter_remain_status: str | None
    replace_cycle: int | None
    replace_cycle_unit: str | None
    last_date: str | None
    next_date: str | None
    pollutants: list[str]
    description: str | None
    pre_filter: bool
    server_reset: bool


@dataclass(slots=True)
class PurifierData:
    """Dataclass for Purifier Data"""

    purifiers: dict[str, CowayPurifier]
    failed_device_ids: tuple[str, ...] = ()


@dataclass(slots=True, kw_only=True)
class CowayPurifier:
    """Dataclass for Coway IoCare Purifier"""

    device_attr: DeviceAttributes
    network_status: bool | None
    # Main board firmware. The format differs by model: treat it as opaque.
    mcu_version: str | None
    is_on: bool | None
    auto_mode: bool | None
    eco_mode: bool | None
    night_mode: bool | None
    rapid_mode: bool | None
    fan_speed: int | None
    light_on: bool | None
    light_mode: int | None
    button_lock: int | None
    timer: int | None
    timer_remaining: int | None
    pre_filter_pct: int | None
    max2_pct: int | None
    odor_filter_pct: int | None
    aq_grade: int | None
    particulate_matter_2_5: int | None
    particulate_matter_10: int | None
    carbon_dioxide: int | None
    # Raw reading of the light sensor, 0 to 1023. Not lux.
    light_sensor: int | None
    pre_filter_change_frequency: int | None
    smart_mode_sensitivity: int | None
    filters: list[FilterInfo] | None

    @property
    def capabilities(self) -> DeviceCapabilities:
        """Return the model profile even when live readings are missing."""
        return capabilities_for(self.device_attr)
