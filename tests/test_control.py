"""Tests for purifier control commands."""

import json
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientConnectionError

from pycoway import PurifierDevice
from pycoway.client import CowayClient
from pycoway.constants import CommandCode, Endpoint, LightMode
from pycoway.devices.control import CowayControlClient
from pycoway.exceptions import CowayConnectionError, CowayError
from tests.fakes import FakeResponse, FakeTokenProvider


def _mock_control_client(response) -> CowayControlClient:
    """Create a CowayControlClient with a mocked _control_purifier."""
    client = CowayControlClient.__new__(CowayControlClient)
    client._control_purifier = AsyncMock(return_value=response)
    return client


class TestSetLightMode:
    async def test_sends_string_wire_value(self, sample_device):
        client = _mock_control_client({"header": {}})
        await PurifierDevice(client, sample_device).set_light_mode(LightMode.OFF)
        client._control_purifier.assert_awaited_once_with(sample_device, CommandCode.LIGHT, "2")

    async def test_rejects_icon_only_mode_on_250s(self, sample_device):
        client = _mock_control_client({"header": {}})
        with pytest.raises(ValueError):
            await PurifierDevice(client, sample_device).set_light_mode(LightMode.HALF_OFF)
        client._control_purifier.assert_not_awaited()

    async def test_error_response_raises(self, sample_device):
        client = _mock_control_client({"header": {"error_code": "E1", "error_text": "bad"}})
        with pytest.raises(CowayError, match="light mode"):
            await PurifierDevice(client, sample_device).set_light_mode(LightMode.ON)

    async def test_result_code_success_code_accepted(self, sample_device):
        client = _mock_control_client({"code": "S1000", "message": "OK", "data": {}})
        await PurifierDevice(client, sample_device).set_light_mode(LightMode.OFF)

    async def test_result_code_error_code_raises(self, sample_device):
        client = _mock_control_client({"code": "E4000", "message": "invalid attribute"})
        with pytest.raises(CowayError, match="E4000"):
            await PurifierDevice(client, sample_device).set_light_mode(LightMode.OFF)


class TestSetLight:
    async def test_multi_mode_light_inverts_wire_values(self, sample_device):
        client = _mock_control_client({"header": {}})
        device = PurifierDevice(client, sample_device)
        await device.set_light(True)
        client._control_purifier.assert_awaited_with(sample_device, CommandCode.LIGHT, "0")
        await device.set_light(False)
        client._control_purifier.assert_awaited_with(sample_device, CommandCode.LIGHT, "2")

    async def test_on_off_wire_values(self, sample_device):
        client = _mock_control_client({"header": {}})
        sample_device.model_code = "400S"
        await PurifierDevice(client, sample_device).set_light(True)
        client._control_purifier.assert_awaited_with(sample_device, CommandCode.LIGHT, "2")
        await PurifierDevice(client, sample_device).set_light(False)
        client._control_purifier.assert_awaited_with(sample_device, CommandCode.LIGHT, "0")


class TestSetFanSpeed:
    async def test_invalid_speed_raises(self, sample_device):
        client = _mock_control_client({"header": {}})
        with pytest.raises(ValueError, match="Unsupported fan speed"):
            await PurifierDevice(client, sample_device).set_speed(5)
        client._control_purifier.assert_not_awaited()


class TestControlTransport:
    """Control commands through the real request path with a fake session."""

    def _client(self, fake_session) -> CowayClient:
        return CowayClient(FakeTokenProvider("acc"), session=fake_session)

    async def test_power_command_posts_expected_body(self, fake_session, sample_device):
        url = f"{Endpoint.BASE_URI}{Endpoint.PLACES}/place-001/devices/ABC123/control-status"
        fake_session.add("post", url, FakeResponse(json_data={"code": "S1000", "message": "OK"}))
        client = self._client(fake_session)

        await PurifierDevice(client, sample_device).set_power(True)

        (call,) = fake_session.requests("post", url)
        assert json.loads(call["data"]) == {
            "attributes": {"0001": "1"},
            "refreshFlag": False,
        }
        assert call["headers"]["authorization"] == "Bearer acc"
        assert call["headers"]["region"] == "NUS"

    async def test_commands_carry_the_region_of_the_place(self, fake_session, sample_device):
        sample_device.region = "EUR"
        base = f"{Endpoint.BASE_URI}{Endpoint.PLACES}/place-001/devices/ABC123"
        for leaf in ("control-status", "control-param"):
            fake_session.add("post", f"{base}/{leaf}", FakeResponse(json_data={"code": "S1000"}))
        device = PurifierDevice(self._client(fake_session), sample_device)

        await device.set_power(True)
        await device.set_prefilter_cycle(2)

        for leaf in ("control-status", "control-param"):
            (call,) = fake_session.requests("post", f"{base}/{leaf}")
            assert call["headers"]["region"] == "EUR"

    async def test_status_report_request(self, fake_session, sample_device):
        url = f"{Endpoint.BASE_URI}{Endpoint.PLACES}/place-001/devices/ABC123/control-status"
        fake_session.add("post", url, FakeResponse(json_data={"code": "S1000"}))

        await PurifierDevice(self._client(fake_session), sample_device).request_status_report()

        (call,) = fake_session.requests("post", url)
        assert json.loads(call["data"]) == {"refreshFlag": True}

    async def test_status_report_refused_while_offline(self, fake_session, sample_device):
        url = f"{Endpoint.BASE_URI}{Endpoint.PLACES}/place-001/devices/ABC123/control-status"
        fake_session.add("post", url, FakeResponse(json_data={"code": "F1014"}))
        with pytest.raises(CowayError, match="F1014"):
            await PurifierDevice(self._client(fake_session), sample_device).request_status_report()

    async def test_connection_failure_raises_coway_connection_error(
        self, fake_session, sample_device
    ):
        url = f"{Endpoint.BASE_URI}{Endpoint.PLACES}/place-001/devices/ABC123/control-status"
        fake_session.add("post", url, ClientConnectionError("boom"))
        client = self._client(fake_session)

        with pytest.raises(CowayConnectionError):
            await PurifierDevice(client, sample_device).set_power(False)

    async def test_prefilter_cycle_is_refused_on_the_450s(self, fake_session, sample_device):
        sample_device.model = None
        sample_device.model_code = "AP-2524C"
        client = self._client(fake_session)

        with pytest.raises(ValueError, match="pre-filter wash interval"):
            await PurifierDevice(client, sample_device).set_prefilter_cycle(2)

        assert fake_session.calls == []

    async def test_prefilter_command_posts_cycle(self, fake_session, sample_device):
        url = f"{Endpoint.BASE_URI}{Endpoint.PLACES}/place-001/devices/ABC123/control-param"
        fake_session.add("post", url, FakeResponse(json_data={"header": {}}))
        client = self._client(fake_session)

        await PurifierDevice(client, sample_device).set_prefilter_cycle(3)

        (call,) = fake_session.requests("post", url)
        assert json.loads(call["data"]) == {
            "attributes": {"0001": "168"},
            "refreshFlag": False,
        }
