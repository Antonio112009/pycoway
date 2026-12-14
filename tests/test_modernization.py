"""Cross-version regressions for the API boundary."""

from unittest.mock import AsyncMock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from pycoway import AuthError, CowayClient, RateLimited, capabilities_for
from pycoway.devices.parser import build_purifier, extract_iot_parsed_info
from tests.fakes import USER_INFO_URL, FakeResponse, add_login_routes


@pytest.mark.parametrize("flag", [0, False, "0", "false", "offline", {"isOnline": "N"}])
def test_offline_flags(flag):
    info = extract_iot_parsed_info({"netStatus": flag}, {}, {})
    assert info["network_info"]["wifiConnected"] is False


@given(
    st.text().filter(
        lambda value: (
            value.strip().casefold()
            not in {"0", "1", "online", "offline", "true", "false", "y", "n"}
        )
    )
)
def test_unknown_flags_remain_unknown(value):
    assert extract_iot_parsed_info({"netStatus": value}, {}, {})["network_info"] == {}


def test_missing_status_and_model_capabilities(sample_device):
    purifier = build_purifier(sample_device, extract_iot_parsed_info({}, {}, {}))
    assert purifier.is_on is None
    assert purifier.auto_mode is None
    assert purifier.light_on is None
    sample_device.model_code = "AP-1720G"
    assert purifier.capabilities.inverted_lux
    sample_device.model_code = "Airmega 250S (BT Available)"
    assert "rapid" in capabilities_for(sample_device).modes


async def test_external_provider_rotates_without_password(fake_session):
    add_login_routes(fake_session)
    provider = AsyncMock(side_effect=["first", "second"])
    client = CowayClient.from_token_provider(provider, session=fake_session, timezone="UTC")
    await client.login()
    assert (
        fake_session.requests("get", USER_INFO_URL)[0]["headers"]["authorization"] == "Bearer first"
    )
    assert (await client._create_endpoint_header())["authorization"] == "Bearer second"
    assert await client._fetch_html_supplements(None, "s", "m", "p") is None


async def test_empty_external_token_never_falls_back_to_password(fake_session):
    client = CowayClient.from_token_provider(AsyncMock(return_value=""), session=fake_session)
    with pytest.raises(AuthError):
        await client.login()
    assert not fake_session.calls


async def test_rate_limit_has_retry_hint(fake_session):
    response = FakeResponse(status=429)
    response.headers = {"Retry-After": "120"}
    fake_session.add("get", USER_INFO_URL, response)
    client = CowayClient("user", "pass", session=fake_session)
    with pytest.raises(RateLimited) as exc:
        await client._get_endpoint(USER_INFO_URL, {}, None)
    assert exc.value.retry_after == 120


async def test_device_interface_discovers_once_and_refreshes_only_one():
    client = CowayClient("user", "password")
    client._get_purifiers = AsyncMock(
        return_value=[
            {"deviceSerial": "a", "placeId": "p", "productModel": "AP-1720G"},
            {"deviceSerial": "b", "placeId": "p"},
        ]
    )
    client._get_iot_user_devices = AsyncMock(return_value=[])
    client._send_control = AsyncMock()
    client._build_purifier_from_device = AsyncMock()
    first, other = await client.devices.list()
    client._build_purifier_from_device.assert_not_awaited()
    assert await first.refresh() is first.state
    assert other.state is None
    client._build_purifier_from_device.assert_awaited_once()
    await first.set_mode("rapid")
    await first.set_speed(2)
    assert [call.args[:3] for call in client._send_control.await_args_list] == [
        (first.attributes, "0002", "5"),
        (first.attributes, "0003", "2"),
    ]
    with pytest.raises(ValueError):
        await other.set_mode("rapid")
    assert client._send_control.await_count == 2


async def test_filter_response_without_list_keeps_fallback():
    client = CowayClient("user", "password")
    client._check_token = AsyncMock()
    client._get_endpoint = AsyncMock(return_value={"data": None})
    assert await client._fetch_filter_status("place", "device", "name") == []


async def test_transport_message_omits_session_data(fake_session):
    from aiohttp import ClientConnectionError

    from pycoway import CowayConnectionError

    client = CowayClient("user", "pass", session=fake_session)
    url = "https://example.test/auth?session=private-value"
    fake_session.add("get", url, ClientConnectionError(url))
    with pytest.raises(CowayConnectionError) as error:
        await client._get_endpoint(url, {}, None)
    assert "private-value" not in str(error.value)


def test_device_operations_are_not_on_client():
    removed = (
        "async_set_",
        "async_get_purifiers",
        "async_get_iot_",
        "async_fetch_filter_status",
        "async_control_purifier",
        "async_change_prefilter_setting",
    )
    assert not any(name.startswith(removed) for name in dir(CowayClient))


@pytest.mark.parametrize(
    ("method", "value"),
    [("set_speed", "1"), ("set_speed", True), ("set_sensitivity", 4), ("set_timer", 10)],
)
async def test_invalid_command_never_sent(sample_device, method, value):
    from pycoway import PurifierDevice

    client = CowayClient("user", "password")
    client._send_control = AsyncMock()
    with pytest.raises(ValueError):
        await getattr(PurifierDevice(client, sample_device), method)(value)
    client._send_control.assert_not_awaited()
