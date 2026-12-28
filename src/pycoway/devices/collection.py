"""Device-centric interface sharing the client's discovery, auth and transport."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pycoway.constants import CommandCode, LightMode

from .capabilities import DeviceCapabilities, capabilities_for

if TYPE_CHECKING:
    from .control import CowayControlClient
    from .models import CowayPurifier, DeviceAttributes, PurifierData


def _validate_number(value: int, choices: tuple[int, ...], label: str) -> None:
    if type(value) is not int or value not in choices:
        raise ValueError(f"Unsupported {label}")


def _check_bool(value: bool) -> None:
    if not isinstance(value, bool):
        raise ValueError("Expected a boolean")


@dataclass(slots=True)
class PurifierDevice:
    """A discovered purifier. Readings are updated only on explicit refresh."""

    _client: CowayControlClient = field(repr=False)
    attributes: DeviceAttributes = field(repr=False)
    state: CowayPurifier | None = field(default=None, repr=False)

    @property
    def name(self) -> str | None:
        return self.attributes.name

    @property
    def capabilities(self) -> DeviceCapabilities:
        return capabilities_for(self.attributes)

    async def refresh(self) -> CowayPurifier:
        """Fetch just this device and keep the last good snapshot on failure."""
        self.state = await self._client._with_token_recovery(
            lambda: self._client._build_purifier_from_device(self.attributes)
        )
        return self.state

    async def control_status(self) -> dict[str, Any]:
        """Read the device control payload without fetching air or filter data."""
        return await self._client._with_token_recovery(
            lambda: self._client._get_status(self.attributes)
        )

    async def _send(self, code: CommandCode, value: str, label: str) -> None:
        await self._client._send_control(self.attributes, code, value, label)

    async def set_power(self, enabled: bool) -> None:
        _check_bool(enabled)
        await self._send(CommandCode.POWER, "1" if enabled else "0", "power")

    async def set_speed(self, speed: Literal[1, 2, 3]) -> None:
        _validate_number(speed, self.capabilities.fan_speeds, "fan speed")
        await self._send(CommandCode.FAN_SPEED, str(speed), "fan speed")

    async def set_mode(self, mode: Literal["auto", "eco", "night", "rapid"]) -> None:
        """Select a mode the model offers.

        Some models report eco while running in auto mode but do not accept
        it as a command, so it is only listed where it can be selected.
        """
        if mode not in self.capabilities.modes:
            raise ValueError(f"Unsupported mode: {mode}")
        codes = {"auto": "1", "night": "2", "rapid": "5", "eco": "6"}
        await self._send(CommandCode.MODE, codes[mode], f"{mode} mode")

    async def set_light(self, enabled: bool) -> None:
        """Basic models use the opposite on/off codes to multi-mode models."""
        _check_bool(enabled)
        if len(self.capabilities.light_modes) > 2:
            await self.set_light_mode(LightMode.ON if enabled else LightMode.OFF)
            return
        await self._send(CommandCode.LIGHT, "2" if enabled else "0", "light")

    async def set_light_mode(self, mode: LightMode) -> None:
        modes = self.capabilities.light_modes
        if not isinstance(mode, LightMode) or len(modes) <= 2 or mode.name.lower() not in modes:
            raise ValueError(f"Unsupported light mode: {mode}")
        await self._send(CommandCode.LIGHT, str(int(mode)), "light mode")

    async def set_timer(self, minutes: Literal[0, 60, 120, 240, 480]) -> None:
        """Set the off timer in minutes, or cancel it with zero."""
        _validate_number(minutes, (0, 60, 120, 240, 480), "timer duration")
        await self._send(CommandCode.TIMER, str(minutes), "set timer")

    async def set_sensitivity(self, sensitivity: Literal[1, 2, 3]) -> None:
        _validate_number(sensitivity, (1, 2, 3), "sensitivity")
        await self._send(CommandCode.SMART_SENSITIVITY, str(sensitivity), "smart mode sensitivity")

    async def set_button_lock(self, enabled: bool) -> None:
        _check_bool(enabled)
        if not self.capabilities.button_lock:
            raise ValueError("Button lock is not supported on this model")
        await self._send(CommandCode.BUTTON_LOCK, "1" if enabled else "0", "button lock")

    async def request_status_report(self) -> None:
        """Ask the purifier to send its current status to Coway.

        A purifier reports only when a state changes, so ``timer_remaining``
        stands still in between. Read the device again afterwards. Coway asks
        to call this at most once a minute while a user is looking at the
        device, and at most once every ten minutes in the background.
        """
        await self._client._request_status_report(self.attributes)

    async def set_prefilter_cycle(self, weeks: Literal[2, 3, 4]) -> None:
        """Change the wash interval and invalidate this purifier's filter cache."""
        _validate_number(weeks, (2, 3, 4), "pre-filter wash frequency")
        if not self.capabilities.prefilter_cycle:
            raise ValueError("The pre-filter wash interval cannot be set on this model")
        await self._client._change_prefilter_setting(self.attributes, weeks)


@dataclass(frozen=True, slots=True)
class DeviceCollection:
    """List devices without fetching all of their live measurements."""

    _client: CowayControlClient = field(repr=False)

    async def refresh(self) -> PurifierData:
        """Discover and poll all purifiers with account-wide token recovery."""
        return await self._client._with_token_recovery(self._client._get_purifiers_data)

    def for_state(self, state: CowayPurifier) -> PurifierDevice:
        """Bind a snapshot from this account to a device without another request."""
        return PurifierDevice(self._client, state.device_attr, state)

    async def list(self) -> list[PurifierDevice]:
        records = await self._client._with_token_recovery(self._client._discover)
        devices = []
        for record in records:
            attr = self._client._build_device_attr(record)
            if attr.device_id:
                devices.append(PurifierDevice(self._client, attr))
        return devices
