"""Model features independent of any Home Assistant UI."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import DeviceAttributes


@dataclass(frozen=True, slots=True)
class DeviceCapabilities:
    """Known controls. Unknown models use the generic IoCare profile."""

    modes: tuple[str, ...] = ("auto", "night")
    light_modes: tuple[str, ...] = ("on", "off")
    fan_speeds: tuple[int, ...] = (1, 2, 3)
    # The particulate sensor reports relative values. Coway asks integrations
    # to show the grade the purifier calculates and never the raw number.
    particle_grade_only: bool = False
    # Key "0024". Coway asks integrations not to use it on the 400S.
    button_lock: bool = False
    # The pre-filter wash interval can be set on every model but the 450S.
    prefilter_cycle: bool = True
    # Whether the ambient light sensor is worth reading. The reading is a raw
    # number from 0 to 1023, and on the 250S it falls as the room gets brighter.
    light_sensor: bool = True
    inverted_light_sensor: bool = False


# Product models whose particulate sensor reports relative values: Airmega
# 400S, 300S, Mighty S and C-Mighty, including their Bluetooth versions.
GRADE_ONLY_MODELS = ("ap-2015e", "ap-1515g", "ap-1512hhs", "ap-1519p")


def capabilities_for(device: DeviceAttributes) -> DeviceCapabilities:
    """Match the product model and, where the account supplies it, the name."""
    for name in (device.model, device.model_code):
        if not name:
            continue
        model = name.casefold()
        grade_only = any(code in model for code in GRADE_ONLY_MODELS)
        if any(code in model for code in ("1512", "ap-1519p")):
            return DeviceCapabilities(
                modes=("auto", "eco"),
                particle_grade_only=grade_only,
                light_sensor="1512" not in model,
            )
        if "250" in model or "ap-1720g" in model:
            return DeviceCapabilities(
                modes=("auto", "night", "rapid"),
                light_modes=("on", "off", "aqi_off"),
                button_lock=True,
                inverted_light_sensor=True,
            )
        if "450s" in model or "ap-2524c" in model:
            # The 450S calls its fastest mode Turbo; the code is the same.
            return DeviceCapabilities(
                modes=("auto", "night", "rapid", "eco"), prefilter_cycle=False
            )
        if "icon" in model or "ap-1022k" in model:
            return DeviceCapabilities(light_modes=("on", "off", "aqi_off", "half_off"))
        if grade_only:
            return DeviceCapabilities(
                particle_grade_only=True, light_sensor="ap-1515g" not in model
            )
    return DeviceCapabilities()
