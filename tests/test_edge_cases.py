"""Error and edge paths of the account setup and control commands."""

import asyncio

import pytest

from pycoway import PurifierDevice
from pycoway.account.auth import CowayAuthClient
from pycoway.constants import CommandCode
from pycoway.exceptions import CowayError, NoPlaces, ServerMaintenance
from tests.fakes import (
    PLACES_URL,
    USER_INFO_URL,
    FakeResponse,
    FakeTokenProvider,
    add_account_routes,
)
from tests.test_control import _mock_control_client


def _client(session) -> CowayAuthClient:
    return CowayAuthClient(FakeTokenProvider(), session=session, timezone="UTC")


class TestLoginErrors:
    @pytest.mark.parametrize(
        ("user_info", "match"),
        [
            ({"data": {"memberInfo": {}}}, "Failed to get country code"),
            ({"result": "?"}, "Unexpected response getting country code"),
        ],
    )
    async def test_country_code_errors(self, fake_session, user_info, match):
        add_account_routes(fake_session)
        fake_session.add("get", USER_INFO_URL, FakeResponse(json_data=user_info))
        with pytest.raises(CowayError, match=match):
            await asyncio.wait_for(_client(fake_session).login(), timeout=5)

    async def test_country_code_maintenance(self, fake_session):
        add_account_routes(fake_session)
        fake_session.add(
            "get", USER_INFO_URL, FakeResponse(json_data={"data": {"maintainInfos": []}})
        )
        with pytest.raises(ServerMaintenance):
            await asyncio.wait_for(_client(fake_session).login(), timeout=5)

    async def test_country_code_error_response(self, fake_session):
        add_account_routes(fake_session)
        fake_session.add("get", USER_INFO_URL, FakeResponse(status=500, json_data={"x": 1}))
        with pytest.raises(CowayError, match="Failed to get country code associated"):
            await asyncio.wait_for(_client(fake_session).login(), timeout=5)

    async def test_places_error_response(self, fake_session):
        add_account_routes(fake_session)
        fake_session.add("get", PLACES_URL, FakeResponse(status=500, json_data={"x": 1}))
        with pytest.raises(CowayError, match="Failed to get places associated"):
            await asyncio.wait_for(_client(fake_session).login(), timeout=5)

    async def test_no_places(self, fake_session):
        add_account_routes(fake_session)
        fake_session.add("get", PLACES_URL, FakeResponse(json_data={"data": {}}))
        with pytest.raises(NoPlaces):
            await asyncio.wait_for(_client(fake_session).login(), timeout=5)


class TestModeCommands:
    @pytest.mark.parametrize(
        ("method", "kwargs", "code", "value"),
        [
            ("set_power", {"enabled": True}, CommandCode.POWER, "1"),
            ("set_power", {"enabled": False}, CommandCode.POWER, "0"),
            ("set_mode", {"mode": "auto"}, CommandCode.MODE, "1"),
            ("set_mode", {"mode": "night"}, CommandCode.MODE, "2"),
            ("set_mode", {"mode": "eco"}, CommandCode.MODE, "6"),
            ("set_mode", {"mode": "rapid"}, CommandCode.MODE, "5"),
            ("set_speed", {"speed": 2}, CommandCode.FAN_SPEED, "2"),
            ("set_light", {"enabled": True}, CommandCode.LIGHT, "2"),
            ("set_timer", {"minutes": 120}, CommandCode.TIMER, "120"),
            (
                "set_sensitivity",
                {"sensitivity": 3},
                CommandCode.SMART_SENSITIVITY,
                "3",
            ),
            ("set_button_lock", {"enabled": True}, CommandCode.BUTTON_LOCK, "1"),
        ],
    )
    async def test_wire_values(self, sample_device, method, kwargs, code, value):
        client = _mock_control_client({"code": "S1000"})
        if kwargs.get("mode") == "eco":
            sample_device.model_code = "AP-1512HHS"
        if method == "set_light":
            sample_device.model_code = "400S"
        await getattr(PurifierDevice(client, sample_device), method)(**kwargs)
        client._control_purifier.assert_awaited_once_with(sample_device, code, value)

    async def test_button_lock_is_refused_on_models_without_it(self, sample_device):
        client = _mock_control_client({"code": "S1000"})
        sample_device.model_code = "AP-2015E"
        with pytest.raises(ValueError, match="Button lock"):
            await PurifierDevice(client, sample_device).set_button_lock(True)
        client._control_purifier.assert_not_awaited()

    async def test_text_response_raises(self, sample_device):
        client = _mock_control_client("Bad Gateway")
        with pytest.raises(CowayError, match="Bad Gateway"):
            await PurifierDevice(client, sample_device).set_power(enabled=True)
