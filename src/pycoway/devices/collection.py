"""Device-centric interface sharing the client's discovery, auth and transport."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from .capabilities import DeviceCapabilities, capabilities_for

if TYPE_CHECKING:
    from .control import CowayControlClient
    from .models import CowayPurifier, DeviceAttributes


@dataclass(slots=True)
class PurifierDevice:
    """A discovered purifier. Readings are updated only on explicit refresh."""

    _client: CowayControlClient = field(repr=False)
    _record: dict[str, Any] = field(repr=False)
    attributes: DeviceAttributes = field(repr=False)
    state: CowayPurifier | None = field(default=None, init=False, repr=False)

    @property
    def name(self) -> str | None:
        return self.attributes.name

    @property
    def capabilities(self) -> DeviceCapabilities:
        return capabilities_for(self.attributes)

    async def refresh(self) -> CowayPurifier:
        """Fetch just this device and keep the last good snapshot on failure."""
        self.state = await self._client._with_token_recovery(
            lambda: self._client._build_purifier_from_device(self._record)
        )
        return self.state

    async def set_power(self, enabled: bool) -> None:
        await self._client.async_set_power(self.attributes, enabled)

    async def set_speed(self, speed: Literal[1, 2, 3]) -> None:
        if speed not in self.capabilities.fan_speeds:
            raise ValueError("Unsupported fan speed")
        await self._client.async_set_fan_speed(self.attributes, ("1", "2", "3")[speed - 1])

    async def set_mode(self, mode: Literal["auto", "eco", "night", "rapid"]) -> None:
        """Validate model support before sending a command."""
        if mode not in self.capabilities.modes:
            raise ValueError(f"Unsupported mode: {mode}")
        commands = {
            "auto": self._client.async_set_auto_mode,
            "eco": self._client.async_set_eco_mode,
            "night": self._client.async_set_night_mode,
            "rapid": self._client.async_set_rapid_mode,
        }
        await commands[mode](self.attributes)


@dataclass(frozen=True, slots=True)
class DeviceCollection:
    """List devices without fetching all of their live measurements."""

    _client: CowayControlClient = field(repr=False)

    async def list(self) -> list[PurifierDevice]:
        records = await self._client._with_token_recovery(self._client._discover)
        devices = []
        for record in records:
            attr = self._client._build_device_attr(record)
            if attr.device_id:
                devices.append(PurifierDevice(self._client, record, attr))
        return devices
