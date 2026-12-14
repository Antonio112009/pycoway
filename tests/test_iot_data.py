"""Tests for IoT JSON API data methods and extract_iot_parsed_info parser."""

import logging
from unittest.mock import AsyncMock

import pytest

from pycoway import CowayClient
from pycoway.constants import Endpoint
from pycoway.devices.data import CowayDataClient
from pycoway.devices.models import DeviceAttributes
from pycoway.devices.parser import extract_iot_parsed_info
from pycoway.exceptions import CowayError


@pytest.fixture
def iot_device_attr() -> DeviceAttributes:
    """DeviceAttributes populated with IoT API discovery fields."""
    return DeviceAttributes(
        device_id="FAKE0TEST0000000001",
        model="AIRMEGA Test",
        model_code="AP-1234X(TEST_MODEL)",
        code="02EUZ",
        name="Test Purifier",
        product_name="AIRMEGA",
        place_id=None,
        dvc_brand_cd="MG",
        dvc_type_cd="004",
        prod_name_full="AIRMEGA Test",
        order_no="ORD0TEST0001",
        sell_type_cd="1",
        admdong_cd="GB",
        station_cd="GB",
        self_manage_yn="N",
        mqtt_device=True,
    )


class TestBuildDeviceAttr:
    def test_from_legacy_device_dict(self):
        dev = {
            "deviceSerial": "ABC123",
            "productModel": "AIRMEGA-250S",
            "dvcNick": "Living Room",
            "placeId": "place-001",
        }
        attr = CowayDataClient._build_device_attr(dev)
        assert attr.device_id == "ABC123"
        assert attr.model is None
        assert attr.model_code == "AIRMEGA-250S"
        assert attr.name == "Living Room"
        assert attr.place_id == "place-001"
        assert attr.dvc_brand_cd is None
        assert attr.mqtt_device is False

    def test_from_iot_device_dict(self):
        dev = {
            "barcode": "FAKE0TEST0000000001",
            "dvcModel": "AP-1234X(TEST_MODEL)",
            "dvcNick": "Test Purifier",
            "prodType": "02EUZ",
            "prodName": "AIRMEGA",
            "prodNameFull": "AIRMEGA Test",
            "dvcBrandCd": "MG",
            "dvcTypeCd": "004",
            "ordNo": "ORD0TEST0001",
            "sellTypeCd": "1",
            "admdongCd": "GB",
            "stationCd": "GB",
            "selfManageYn": "N",
            "comType": "WIFI",
        }
        attr = CowayDataClient._build_device_attr(dev)
        assert attr.device_id == "FAKE0TEST0000000001"
        assert attr.model_code == "AP-1234X(TEST_MODEL)"
        assert attr.dvc_brand_cd == "MG"
        assert attr.dvc_type_cd == "004"
        assert attr.mqtt_device is True

    def test_prefers_device_serial_over_barcode(self):
        dev = {"deviceSerial": "SER1", "barcode": "BAR1"}
        attr = CowayDataClient._build_device_attr(dev)
        assert attr.device_id == "SER1"


class TestIOTDeviceParams:
    def test_builds_expected_params(self, iot_device_attr):
        params = CowayDataClient._iot_device_params(iot_device_attr)
        assert params["devId"] == "FAKE0TEST0000000001"
        assert params["barcode"] == "FAKE0TEST0000000001"
        assert params["mqttDevice"] == "true"
        assert params["dvcBrandCd"] == "MG"
        assert params["dvcTypeCd"] == "004"
        assert params["deviceType"] == "004"
        assert params["prodName"] == "AIRMEGA"
        assert params["orderNo"] == "ORD0TEST0001"
        assert params["membershipYn"] == "N"
        assert params["selfYn"] == "N"
        assert params["sellTypeCd"] == "1"
        assert params["admdongCd"] == "GB"
        assert params["stationCd"] == "GB"

    def test_defaults_for_minimal_attr(self):
        attr = DeviceAttributes(
            device_id="DEV1",
            model=None,
            model_code=None,
            code=None,
            name=None,
            product_name=None,
            place_id=None,
        )
        params = CowayDataClient._iot_device_params(attr)
        assert params["devId"] == "DEV1"
        assert params["barcode"] == "DEV1"
        assert params["mqttDevice"] == "false"
        assert params["dvcBrandCd"] == ""
        assert params["orderNo"] == ""
        assert params["admdongCd"] == ""
        assert params["stationCd"] == ""


def _mock_iot_client(response: dict) -> CowayDataClient:
    """Create a CowayDataClient with a mocked _get_iot_endpoint."""
    client = CowayDataClient.__new__(CowayDataClient)
    client._get_iot_endpoint = AsyncMock(return_value=response)
    client.check_token = True
    client._check_token = AsyncMock()
    return client


class TestAsyncGetIOTDeviceControl:
    async def test_returns_data(self, iot_device_attr):
        payload = {
            "controlStatus": {"0001": "1", "0002": "0", "0003": "2"},
            "netStatus": True,
        }
        client = _mock_iot_client({"data": payload})
        result = await client._get_iot_device_control(iot_device_attr)
        assert result == payload

    async def test_correct_url(self, iot_device_attr):
        client = _mock_iot_client({"data": {}})
        await client._get_iot_device_control(iot_device_attr)
        call_args = client._get_iot_endpoint.call_args
        url = call_args[0][0]
        assert url == (
            f"{Endpoint.IOT_BASE_URI}{Endpoint.IOT_DEVICE_CONTROL}/FAKE0TEST0000000001/control"
        )

    async def test_raises_on_error(self, iot_device_attr):
        client = _mock_iot_client({"error": "unauthorized"})
        with pytest.raises(CowayError, match="IoT control-status failed"):
            await client._get_iot_device_control(iot_device_attr)


class TestAsyncGetIOTAirHome:
    async def test_returns_data(self, iot_device_attr):
        payload = {
            "IAQ": {"dustpm10": "179", "dustpm25": "", "co2": "", "vocs": ""},
            "prodStatus": {"power": "1", "prodMode": "0"},
        }
        client = _mock_iot_client({"data": payload})
        result = await client._get_iot_air_home(iot_device_attr)
        assert result == payload

    async def test_correct_url(self, iot_device_attr):
        client = _mock_iot_client({"data": {}})
        await client._get_iot_air_home(iot_device_attr)
        url = client._get_iot_endpoint.call_args[0][0]
        assert url == (f"{Endpoint.IOT_BASE_URI}{Endpoint.IOT_AIR_HOME}/FAKE0TEST0000000001/home")

    async def test_raises_on_error(self, iot_device_attr):
        client = _mock_iot_client({"error": "server error"})
        with pytest.raises(CowayError, match="IoT air home failed"):
            await client._get_iot_air_home(iot_device_attr)


class TestAsyncGetIOTDeviceConn:
    async def test_returns_data(self, iot_device_attr):
        payload = {"netStatus": "online"}
        client = _mock_iot_client({"data": payload})
        result = await client._get_iot_device_conn(iot_device_attr)
        assert result == payload

    async def test_correct_url(self, iot_device_attr):
        client = _mock_iot_client({"data": {}})
        await client._get_iot_device_conn(iot_device_attr)
        url = client._get_iot_endpoint.call_args[0][0]
        assert url == f"{Endpoint.IOT_BASE_URI}{Endpoint.IOT_DEVICE_CONN}"

    async def test_raises_on_error(self, iot_device_attr):
        client = _mock_iot_client({"error": "timeout"})
        with pytest.raises(CowayError, match="IoT device connection failed"):
            await client._get_iot_device_conn(iot_device_attr)


class TestExtractIOTParsedInfo:
    def test_full_response(self):
        control = {
            "controlStatus": {
                "0001": "1",
                "0002": "1",
                "0003": "2",
                "0007": "2",
                "0008": "120",
                "000A": "2",
                "offTimer": "0",
            },
            "netStatus": True,
        }
        air = {
            "IAQ": {"dustpm25": "12", "dustpm10": "20", "co2": "450", "vocs": "10"},
            "prodStatus": {"dustPollution": "2", "power": "1"},
            "filterList": [
                {
                    "filterName": "극세사망 프리필터",
                    "filterPer": 74,
                    "changeCycle": "3",
                    "cycleInfo": "W",
                },
                {"filterName": "Max2 필터", "filterPer": 42, "changeCycle": "12"},
            ],
        }
        conn = {"netStatus": "online"}

        result = extract_iot_parsed_info(control, air, conn)

        assert result["status_info"]["0001"] == 1
        assert result["status_info"]["0002"] == 1
        assert result["status_info"]["0003"] == 2
        assert result["status_info"]["0007"] == 2
        assert result["status_info"]["000A"] == 2
        assert result["sensor_info"]["PM25_IDX"] == 12
        assert result["sensor_info"]["PM10_IDX"] == 20
        assert result["sensor_info"]["CO2_IDX"] == 450
        assert result["sensor_info"]["VOCs_IDX"] == 10
        assert result["aq_grade"] == {"iaqGrade": 2}
        assert result["network_info"] == {"wifiConnected": True}
        assert result["filter_info"]["pre-filter"] == {"filterRemain": 74, "replaceCycle": 3}
        assert result["filter_info"]["max2"] == {"filterRemain": 42}
        assert result["timer_info"] == 0  # offTimer takes precedence

    def test_timer_from_0008_fallback(self):
        control = {"controlStatus": {"0008": "60"}}
        result = extract_iot_parsed_info(control, {}, {})
        assert result["timer_info"] == 60

    def test_offline_device_from_control(self):
        control = {"controlStatus": {}, "netStatus": False}
        result = extract_iot_parsed_info(control, {}, {})
        assert result["network_info"] == {"wifiConnected": False}

    def test_offline_device_from_conn(self):
        result = extract_iot_parsed_info({}, {}, {"netStatus": "offline"})
        assert result["network_info"] == {"wifiConnected": False}

    def test_net_status_from_air_data(self):
        air = {"netStatus": True}
        result = extract_iot_parsed_info({}, air, {})
        assert result["network_info"] == {"wifiConnected": True}

    def test_empty_responses(self):
        result = extract_iot_parsed_info({}, {}, {})
        assert result["status_info"] == {}
        assert result["mcu_info"] == {}
        assert result["sensor_info"] == {}
        assert result["device_info"] == {}
        assert result["filter_info"] == {}
        assert result["timer_info"] is None

    def test_no_dust_pollution(self):
        air = {"IAQ": {"dustpm10": "5"}, "prodStatus": {}}
        result = extract_iot_parsed_info({}, air, {})
        assert result["aq_grade"] == {}
        assert result["sensor_info"] == {"PM10_IDX": 5}

    def test_empty_iaq_values_skipped(self):
        air = {"IAQ": {"dustpm25": "", "co2": "", "dustpm10": "179"}}
        result = extract_iot_parsed_info({}, air, {})
        assert "PM25_IDX" not in result["sensor_info"]
        assert "CO2_IDX" not in result["sensor_info"]
        assert result["sensor_info"]["PM10_IDX"] == 179

    def test_string_status_converted_to_int(self):
        control = {"controlStatus": {"0001": "1", "0003": "3"}}
        result = extract_iot_parsed_info(control, {}, {})
        assert result["status_info"]["0001"] == 1
        assert result["status_info"]["0003"] == 3

    def test_non_numeric_status_preserved(self):
        control = {"controlStatus": {"serial": "ABC123", "0001": "1"}}
        result = extract_iot_parsed_info(control, {}, {})
        assert result["status_info"]["serial"] == "ABC123"
        assert result["status_info"]["0001"] == 1

    def test_odor_filter_from_filter_list(self):
        air = {
            "filterList": [{"filterName": "탈취 필터", "filterPer": 55}],
        }
        result = extract_iot_parsed_info({}, air, {})
        assert result["filter_info"]["odor-filter"] == {"filterRemain": 55}


class TestIOTDevicesCache:
    def _client(self, devices: list[dict]) -> CowayDataClient:
        client = CowayDataClient("email@example.com", "password")
        client._get_iot_user_devices = AsyncMock(return_value=devices)
        return client

    async def test_second_call_uses_cache(self):
        client = self._client([{"barcode": "B1", "ordNo": "1"}])
        first = await client._get_iot_devices_by_barcode()
        second = await client._get_iot_devices_by_barcode()
        assert first == {"B1": {"barcode": "B1", "ordNo": "1"}}
        assert second == first
        client._get_iot_user_devices.assert_awaited_once()

    async def test_empty_result_is_not_cached(self):
        client = self._client([])
        assert await client._get_iot_devices_by_barcode() == {}
        assert await client._get_iot_devices_by_barcode() == {}
        assert client._get_iot_user_devices.await_count == 2


class TestCollectionRefresh:
    def _client(self) -> CowayClient:
        client = CowayClient("email@example.com", "password")
        client._check_token = AsyncMock()
        client.places = [{"placeId": "p1", "deviceCnt": 1}]
        client._get_purifiers = AsyncMock(
            return_value=[
                {"deviceSerial": "SER1", "dvcNick": "Bedroom", "placeId": "p1"},
                {"deviceSerial": "SER2", "dvcNick": "Office", "placeId": "p1"},
            ]
        )
        client._get_iot_user_devices = AsyncMock(return_value=[])
        client.async_server_maintenance_notice = AsyncMock()
        client._get_iot_device_control = AsyncMock(
            return_value={"controlStatus": {"0001": "1", "0002": "1"}, "netStatus": True}
        )
        client._get_iot_air_home = AsyncMock(return_value={})
        client._get_purifier_html = AsyncMock(side_effect=CowayError("no html"))
        client._fetch_filter_status = AsyncMock(return_value=[])
        return client

    async def test_batch_device_reuses_snapshot_and_targets_second_purifier(self):
        client = self._client()
        data = await client.devices.refresh()
        state = data.purifiers["SER2"]
        device = client.devices.for_state(state)
        assert device.state is state
        client._control_purifier = AsyncMock(return_value={"code": "S1000"})
        await device.set_power(True)
        client._control_purifier.assert_awaited_once_with(state.device_attr, "0001", "1")
        assert client._get_iot_device_control.await_count == 2
        client._get_purifiers.assert_awaited_once()
        assert (await device.refresh()).device_attr.device_id == "SER2"
        assert client._get_iot_device_control.await_count == 3
        client._get_purifiers.assert_awaited_once()

    @pytest.mark.parametrize(("model", "eco", "speed"), [("400S", True, 1), ("250S", False, 9)])
    async def test_transient_auto_eco(self, model, eco, speed):
        client = self._client()
        state = (await client.devices.refresh()).purifiers["SER1"]
        state.device_attr.model_code = model
        state.eco_mode = eco
        state.fan_speed = speed
        client._control_purifier = AsyncMock(return_value={"code": "S1000"})
        device = client.devices.for_state(state)
        await device.set_mode("eco")
        client._control_purifier.assert_awaited_once_with(state.device_attr, "0002", "6")

    async def test_builds_all_devices_concurrently(self):
        client = self._client()
        data = await client.devices.refresh()

        assert set(data.purifiers) == {"SER1", "SER2"}
        assert data.purifiers["SER1"].is_on is True
        assert data.purifiers["SER1"].auto_mode is True
        assert data.purifiers["SER1"].network_status is True
        # The batch no longer toggles token checking; the lock serialises it.
        assert client.check_token is True

    async def test_failed_device_raises(self):
        client = self._client()
        client._get_iot_device_control = AsyncMock(side_effect=CowayError("boom"))
        with pytest.raises(CowayError, match="boom"):
            await client.devices.refresh()

    async def test_additional_device_failures_are_logged(self, caplog):
        client = self._client()

        async def fail_per_device(attr):
            raise CowayError(f"boom-{attr.device_id}")

        client._get_iot_device_control = fail_per_device

        with (
            caplog.at_level(logging.WARNING, logger="pycoway"),
            pytest.raises(CowayError, match="boom-SER1"),
        ):
            await client.devices.refresh()

        assert "purifier 2 also failed" in caplog.text
        assert "boom-SER2" not in caplog.text
        assert "purifier 1" in caplog.text  # named as the error that was raised

    async def test_html_failure_does_not_fail_device(self):
        client = self._client()
        data = await client.devices.refresh()
        assert data.purifiers["SER1"].mcu_version is None
        assert data.purifiers["SER1"].lux_sensor is None

    async def test_device_without_serial_or_barcode_raises(self):
        client = self._client()
        client._get_purifiers = AsyncMock(return_value=[{"dvcNick": "Ghost"}])
        with pytest.raises(CowayError, match="Ghost has neither a serial number nor a barcode"):
            await client.devices.refresh()

    async def test_device_without_nickname_is_built(self):
        client = self._client()
        client._get_purifiers = AsyncMock(return_value=[{"deviceSerial": "SER1", "placeId": "p1"}])
        data = await client.devices.refresh()

        assert set(data.purifiers) == {"SER1"}
        client._get_purifier_html.assert_awaited_once_with(None, "SER1", "", "p1")
        client._fetch_filter_status.assert_awaited_once_with("p1", "SER1", "SER1")

    async def test_isolate_control_failure(self):
        client = self._client()
        client._get_iot_device_control.side_effect = [
            CowayError("offline"),
            {"controlStatus": {"0001": 1}},
        ]
        data = await client.devices.refresh()
        assert set(data.purifiers) == {"SER2"}
        assert data.failed_device_ids == ("SER1",)

    async def test_fallback_filter_from_json(self):
        client = self._client()
        client._get_iot_air_home.return_value = {
            "filterList": [{"filterName": "Max2", "filterPer": "61"}]
        }
        client._fetch_filter_status.side_effect = [CowayError("timeout"), []]
        data = await client.devices.refresh()
        assert [p.max2_pct for p in data.purifiers.values()] == [61, 61]

    async def test_supplies_cache(self, monkeypatch):
        client = self._client()
        client._fetch_filter_status.return_value = [{"supplyNm": "Max2", "filterRemain": 0}]
        monkeypatch.setattr("pycoway.devices.data.monotonic", lambda: 100)
        await client.devices.refresh()
        data = await client.devices.refresh()
        assert data.purifiers["SER2"].max2_pct == 0
        assert client._fetch_filter_status.await_count == 2
        monkeypatch.setattr("pycoway.devices.data.monotonic", lambda: 701)
        await client.devices.refresh()
        assert client._fetch_filter_status.await_count == 4

    async def test_global_failure_is_not_swallowed(self):
        from pycoway import RateLimited

        client = self._client()
        client._fetch_filter_status.side_effect = [RateLimited(), []]
        with pytest.raises(RateLimited):
            await client.devices.refresh()
