"""Purifier control commands for Coway IoCare API."""

import json
import logging
from typing import TYPE_CHECKING, Any, Literal

from pycoway.constants import (
    PREFILTER_CYCLE,
    Endpoint,
    ParamCode,
)
from pycoway.devices.data import CowayDataClient
from pycoway.exceptions import CowayError

if TYPE_CHECKING:
    from pycoway.devices.models import DeviceAttributes

LOGGER = logging.getLogger(__name__)


class CowayControlClient(CowayDataClient):
    """Sends control commands to Coway purifiers."""

    def _validate_control_response(self, response: dict[str, Any] | str, command_name: str) -> None:
        """Validate a control-command response.

        Handles both response shapes seen in the wild: the legacy
        ``{"header": {"error_code": ...}}`` and the current
        ``{"code": "S1000", "message": "OK"}`` (S1000 = success).
        """

        if isinstance(response, dict):
            if "error" in response:
                raise CowayError(f"Coway rejected {command_name} command")
            header = response.get("header") or {}
            if "error_code" in header:
                raise CowayError(
                    f"Failed to execute {command_name} command. "
                    f"Error code: {header['error_code']}, "
                    f"Error message: {header.get('error_text', 'unknown')}"
                )
            code = response.get("code")
            if code is not None and code != "S1000":
                raise CowayError(
                    f"Failed to execute {command_name} command. "
                    f"Code: {code}, Message: {response.get('message', 'unknown')}"
                )
        else:
            raise CowayError(f"Failed to execute {command_name} command. Response: {response}")

    async def _send_control(
        self,
        device_attr: DeviceAttributes,
        command: str,
        value: Any,
        command_name: str,
    ) -> None:
        """Send a control command and validate the response."""

        response = await self._control_purifier(device_attr, command, value)
        LOGGER.debug("Sent %s command", command_name)
        self._validate_control_response(response, command_name)

    async def _control_purifier(
        self, device_attr: DeviceAttributes, command: str, value: Any
    ) -> dict[str, Any] | str:
        """Execute an individual purifier control command."""

        return await self._with_token_recovery(
            lambda: self._post_control(
                device_attr, {"refreshFlag": False, "attributes": {command: value}}
            )
        )

    async def _request_status_report(self, device_attr: DeviceAttributes) -> None:
        """Make the purifier send its status; see ``request_status_report``."""

        response = await self._with_token_recovery(
            lambda: self._post_control(device_attr, {"refreshFlag": True})
        )
        self._validate_control_response(response, "status report")

    async def _post_control(
        self, device_attr: DeviceAttributes, data: dict[str, Any]
    ) -> dict[str, Any] | str:
        """POST one request to the control endpoint."""

        await self._check_token()
        url = (
            f"{Endpoint.BASE_URI}{Endpoint.PLACES}/"
            f"{device_attr.place_id}/devices/"
            f"{device_attr.device_id}/control-status"
        )
        headers = self._construct_control_header(device_attr.region)

        async with self._request("post", url, headers=headers, data=json.dumps(data)) as resp:
            return await self._control_command_response(resp)

    async def _change_prefilter_setting(
        self, device_attr: DeviceAttributes, value: Literal[2, 3, 4]
    ) -> None:
        """Change pre-filter wash frequency. Value can be 2, 3, or 4."""

        if value not in PREFILTER_CYCLE:
            raise CowayError(
                f"Invalid prefilter value '{value}'. Must be one of {list(PREFILTER_CYCLE)}."
            )
        response = await self._with_token_recovery(
            lambda: self._post_prefilter(device_attr, PREFILTER_CYCLE[value])
        )
        self._validate_control_response(response, "prefilter")
        self._filters.pop((str(device_attr.place_id), str(device_attr.device_id)), None)

    async def _post_prefilter(
        self, device_attr: DeviceAttributes, cycle: str
    ) -> dict[str, Any] | str:
        """POST the pre-filter cycle; see ``_change_prefilter_setting``."""

        await self._check_token()
        url = (
            f"{Endpoint.BASE_URI}{Endpoint.PLACES}/"
            f"{device_attr.place_id}/devices/"
            f"{device_attr.device_id}/control-param"
        )
        headers = self._construct_control_header(device_attr.region)
        data = {
            "attributes": {ParamCode.PREFILTER: cycle},
            "deviceSerial": device_attr.device_id,
            "placeId": str(device_attr.place_id),
            "refreshFlag": False,
        }

        async with self._request("post", url, headers=headers, data=json.dumps(data)) as resp:
            return await self._control_command_response(resp)
