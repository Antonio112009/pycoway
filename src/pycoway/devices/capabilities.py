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
    inverted_lux: bool = False


def capabilities_for(device: DeviceAttributes) -> DeviceCapabilities:
    """Match both model codes and regional product labels."""
    for name in (device.model, device.model_code, device.product_name, device.prod_name_full):
        if not name:
            continue
        model = name.casefold()
        if "1512" in model:
            return DeviceCapabilities(modes=("auto", "eco"))
        if "250" in model or "ap-1720g" in model:
            return DeviceCapabilities(
                modes=("auto", "night", "rapid"),
                light_modes=("on", "off", "aqi_off"),
                inverted_lux=True,
            )
        if "icon" in model:
            return DeviceCapabilities(light_modes=("on", "off", "aqi_off", "half_off"))
    return DeviceCapabilities()
