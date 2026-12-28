"""Device state read from the documented endpoints, driven through a fake session."""

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientConnectionError
from yarl import URL

from pycoway import CowayClient, PurifierDevice, RateLimited, ServerMaintenance, capabilities_for
from pycoway.constants import CATEGORY_NAME, DEFAULT_REGION, DEVICE_OFFLINE, Endpoint, ErrorMessages
from pycoway.devices import data as data_module
from pycoway.devices.data import CowayDataClient
from pycoway.devices.models import DeviceAttributes
from pycoway.exceptions import CowayError
from pycoway.transport.http import ResultCodeError
from tests.fakes import (
    DEFAULT_PLACE,
    PLACES_URL,
    FakeResponse,
    FakeSession,
    FakeTokenProvider,
    add_account_routes,
    add_device_routes,
    device_urls,
    firmware_ok,
    ok,
    result_code,
    status_ok,
)

DOCUMENTED_HOST = "iocare.iotsvc.coway.com"
NOTICES_URL = f"{Endpoint.BASE_URI}{Endpoint.NOTICES}"
GRADE_ONLY_MODEL = "AP-2015E"
EXPIRED = FakeResponse(status=401, json_data={"message": ErrorMessages.EXPIRED_TOKEN})
SERVER_ERROR = FakeResponse(status=500, json_data={"message": "boom"})
MAX2 = {"supplyNm": "Max2 Filter", "filterRemain": 61, "filterRemainStatus": "AVAILABLE"}
IAQ = {
    "pmType": "pm25",
    "iaqValue": 12,
    "iaqGrade": 2,
    "iaqGradeKeyword": "GA0002",
    "isSensorDisplay": True,
    "iaqList": [
        {"pmType": "pm10", "iaqValue": 20, "iaqGrade": 1, "iaqGradeKeyword": "GA0001"},
        {"pmType": "co2", "iaqValue": 450, "iaqGrade": 1, "iaqGradeKeyword": "GA0001"},
    ],
}
DEVICE_READS = ("connection", "status", "iaq", "timer", "supplies", "sensor", "firmware")


def _row(serial: str = "S1", model: str = "AP-1234X", place_id: Any = "p1", **extra: Any) -> dict:
    """A row of a place's device list, with the documented keys."""
    return {
        "categoryName": CATEGORY_NAME,
        "deviceSerial": serial,
        "dvcNick": f"Purifier {serial}",
        "modelCode": "02EUZ",
        "placeId": place_id,
        "productModel": model,
        **extra,
    }


def _add_listing(session: FakeSession, rows: list[dict], place_id: Any = "p1") -> None:
    """Register a place's device list and an empty notice list."""
    session.add("get", f"{PLACES_URL}/{place_id}/devices", ok({"content": rows}))
    session.add("get", NOTICES_URL, ok({"content": []}))


def _client(session: FakeSession, places: list[dict] | None = None) -> CowayClient:
    """A signed-in client; the account routes are deliberately not registered."""
    client = CowayClient(FakeTokenProvider("acc"), session=session, timezone="UTC")
    client.access_token = "acc"
    client.places = [DEFAULT_PLACE] if places is None else places
    return client


def _attr(model: str | None = "AP-1234X", region: str | None = None) -> DeviceAttributes:
    return DeviceAttributes(
        device_id="S1",
        model=None,
        model_code=model,
        code="02EUZ",
        name="Bedroom",
        place_id="p1",
        region=region,
    )


def _sent(session: FakeSession, serial: str) -> list[str]:
    """The URL (without query) of every request that named a device."""
    return [
        str(URL(url).with_query(None)) for _, url, _ in session.calls if f"/{serial}/" in f"{url}/"
    ]


async def _poll(client: CowayClient):
    return await asyncio.wait_for(client.devices.refresh(), timeout=5)


async def _poll_one(session: FakeSession, model: str = "AP-1234X", **overrides: Any):
    """Poll an account with the single device S1 and return its purifier."""
    _add_listing(session, [_row(model=model)])
    add_device_routes(session, **overrides)
    data = await _poll(_client(session))
    assert data.failed_device_ids == ()
    return data.purifiers["S1"]


class TestBuildDeviceAttr:
    def test_from_documented_row(self):
        attr = CowayDataClient._build_device_attr(_row("ABC123", "AP-1234X", 123456, region="EUR"))
        assert attr == DeviceAttributes(
            device_id="ABC123",
            model=None,
            model_code="AP-1234X",
            code="02EUZ",
            name="Purifier ABC123",
            place_id=123456,
            region="EUR",
        )

    def test_fallback_keys(self):
        dev = {"barcode": "BAR1", "dvcModel": "AP-1234X(TEST_MODEL)", "prodType": "02EUZ"}
        attr = CowayDataClient._build_device_attr(dev)
        assert attr.device_id == "BAR1"
        assert attr.model_code == "AP-1234X(TEST_MODEL)"
        assert attr.code == "02EUZ"
        assert attr.name is None
        assert attr.place_id is None
        assert attr.region is None

    def test_documented_keys_win_over_fallbacks(self):
        dev = {
            "deviceSerial": "SER1",
            "barcode": "BAR1",
            "productModel": "AP-1234X",
            "dvcModel": "OTHER",
            "modelCode": "02EUZ",
            "prodType": "OTHER",
        }
        attr = CowayDataClient._build_device_attr(dev)
        assert (attr.device_id, attr.model_code, attr.code) == ("SER1", "AP-1234X", "02EUZ")

    def test_empty_row(self):
        attr = CowayDataClient._build_device_attr({})
        assert attr == DeviceAttributes(None, None, None, None, None, None)


class TestPlaceDevices:
    async def _rows(self, place: dict, rows: list[dict]) -> list[dict]:
        client = _client(FakeSession())
        client._get_endpoint = AsyncMock(return_value={"data": {"content": rows}})
        return await client._fetch_place_devices(place, {}, {})

    async def test_rows_are_stamped_with_the_place_region_and_id(self):
        row = _row()
        del row["placeId"]
        (device,) = await self._rows({"placeId": 123456, "region": "EUR"}, [row])
        assert device["region"] == "EUR"
        assert device["placeId"] == 123456

    @pytest.mark.parametrize("place", [{"placeId": "p1"}, {"placeId": "p1", "region": None}])
    async def test_region_defaults_to_nus(self, place):
        (device,) = await self._rows(place, [_row()])
        assert device["region"] == "NUS" == DEFAULT_REGION

    async def test_place_region_replaces_a_region_on_the_row(self):
        (device,) = await self._rows({"placeId": "p1", "region": "GBR"}, [_row(region="NUS")])
        assert device["region"] == "GBR"

    async def test_other_categories_are_left_out(self):
        rows = [_row("S1"), {**_row("W1"), "categoryName": "정수기"}]
        devices = await self._rows({"placeId": "p1"}, rows)
        assert [d["deviceSerial"] for d in devices] == ["S1"]

    async def test_error_answer_raises(self):
        client = _client(FakeSession())
        client._get_endpoint = AsyncMock(return_value={"error": {"message": "nope"}})
        with pytest.raises(CowayError, match="Failed to get devices"):
            await client._fetch_place_devices({"placeId": "p1"}, {}, {})


class TestFullPoll:
    async def test_every_request_goes_to_the_documented_host(self, fake_session):
        place = {
            "placeId": 123456,
            "placeName": "Home",
            "isAdmin": True,
            "deviceCnt": 2,
            "region": "NUS",
            "countryCode": "US",
            "timezoneId": "America/Los_Angeles",
        }
        add_account_routes(fake_session, [place])
        _add_listing(
            fake_session,
            [_row("S1", place_id=123456), _row("S2", GRADE_ONLY_MODEL, place_id=123456)],
            place_id=123456,
        )
        add_device_routes(fake_session, "S1", 123456)
        add_device_routes(fake_session, "S2", 123456)
        client = CowayClient(FakeTokenProvider("acc"), session=fake_session, timezone="UTC")

        data = await _poll(client)

        assert set(data.purifiers) == {"S1", "S2"}
        assert fake_session.calls
        assert {URL(url).host for _, url, _ in fake_session.calls} == {DOCUMENTED_HOST}
        assert {method for method, _, _ in fake_session.calls} == {"get"}
        for _, url, kwargs in fake_session.calls:
            assert URL(url).scheme == "https"
            assert URL(url).path.startswith(("/api/v1/", "/api/v2/com/fota/places/"))
            names = {name.lower() for name in kwargs["headers"]}
            assert not names & {"trcode", "profile"}
            assert kwargs["headers"]["authorization"] == "Bearer acc"

    async def test_requests_of_one_poll(self, fake_session):
        _add_listing(fake_session, [_row()])
        urls = add_device_routes(fake_session)

        await _poll(_client(fake_session))

        paths = sorted(str(URL(url).with_query(None)) for _, url, _ in fake_session.calls)
        assert paths == sorted([f"{PLACES_URL}/p1/devices", NOTICES_URL, *urls.values()])

    async def test_connection_is_asked_before_anything_else(self, fake_session):
        await _poll_one(fake_session)
        urls = device_urls("S1")
        assert _sent(fake_session, "S1")[0] == urls["connection"]

    async def test_values_from_every_endpoint(self, fake_session):
        attributes = {"0001": 1, "0002": 2, "0003": 1, "0007": 2, "0008": 45, "000A": 3, "0024": 1}
        purifier = await _poll_one(
            fake_session,
            status=status_ok(attributes),
            iaq=ok(IAQ),
            timer=ok({"offTimer": "120"}),
            supplies=ok({"suppliesList": [MAX2]}),
        )

        assert purifier.device_attr == DeviceAttributes(
            device_id="S1",
            model=None,
            model_code="AP-1234X",
            code="02EUZ",
            name="Purifier S1",
            place_id="p1",
            region="NUS",
        )
        assert purifier.network_status is True
        assert purifier.is_on is True
        assert purifier.night_mode is True
        assert purifier.auto_mode is False
        assert purifier.fan_speed == 1
        assert purifier.light_on is True
        assert purifier.light_mode == 2
        assert purifier.button_lock is None
        assert purifier.smart_mode_sensitivity == 3
        assert purifier.timer == 120
        assert purifier.timer_remaining == 45
        assert purifier.particulate_matter_2_5 == 12
        assert purifier.particulate_matter_10 == 20
        assert purifier.carbon_dioxide == 450
        assert purifier.aq_grade == 2
        assert purifier.light_sensor == 318
        assert purifier.mcu_version == "V1.0.0.1"
        assert purifier.max2_pct == 61
        assert [f.name for f in purifier.filters] == ["Max2 Filter"]

    async def test_string_status_values_parse_like_numbers(self, fake_session):
        attributes = {"0001": "1", "0002": "1", "0003": "3", "000E": "2"}
        purifier = await _poll_one(fake_session, status=status_ok(attributes))
        assert purifier.is_on is True
        assert purifier.auto_mode is True
        assert purifier.fan_speed == 3
        assert purifier.aq_grade == 2

    async def test_timer_comes_from_the_timer_endpoint(self, fake_session):
        purifier = await _poll_one(
            fake_session, status=status_ok({"0001": 1}), timer=ok({"offTimer": "240"})
        )
        assert purifier.timer == 240
        assert purifier.timer_remaining is None

    async def test_status_without_data_builds_an_empty_purifier(self, fake_session):
        """Pins current behaviour: a successful but empty status is not a failure."""
        purifier = await _poll_one(fake_session, status=ok(None))
        assert purifier.network_status is True
        assert purifier.is_on is None
        assert purifier.auto_mode is None
        assert purifier.fan_speed is None


class TestOfflineDevice:
    async def test_only_the_connection_is_requested(self, fake_session):
        purifier = await _poll_one(fake_session, connection=ok({"isConnection": False}))

        assert _sent(fake_session, "S1") == [device_urls("S1")["connection"]]
        assert purifier.network_status is False
        assert purifier.is_on is None
        assert purifier.fan_speed is None
        assert purifier.aq_grade is None
        assert purifier.particulate_matter_2_5 is None
        assert purifier.timer is None
        assert purifier.max2_pct is None
        assert purifier.filters is None

    async def test_cached_filters_are_kept(self, fake_session):
        _add_listing(fake_session, [_row()])
        urls = add_device_routes(
            fake_session,
            connection=(ok({"isConnection": True}), ok({"isConnection": False})),
            supplies=ok({"suppliesList": [MAX2]}),
        )
        client = _client(fake_session)

        online = (await _poll(client)).purifiers["S1"]
        before = len(fake_session.calls)
        offline = (await _poll(client)).purifiers["S1"]

        assert online.network_status is True
        assert online.max2_pct == 61
        second_poll = [url for _, url, _ in fake_session.calls[before:] if "/S1/" in url]
        assert second_poll == [urls["connection"]]
        assert offline.network_status is False
        assert offline.is_on is None
        assert offline.max2_pct == 61
        assert [f.name for f in offline.filters] == ["Max2 Filter"]

    async def test_other_devices_are_still_read(self, fake_session):
        _add_listing(fake_session, [_row("S1"), _row("S2")])
        add_device_routes(fake_session, "S1", connection=ok({"isConnection": False}))
        urls = add_device_routes(fake_session, "S2")

        data = await _poll(_client(fake_session))

        assert data.failed_device_ids == ()
        assert data.purifiers["S1"].network_status is False
        assert data.purifiers["S2"].network_status is True
        assert data.purifiers["S2"].is_on is True
        assert sorted(_sent(fake_session, "S2")) == sorted(urls.values())

    async def test_single_device_refresh(self, fake_session):
        urls = add_device_routes(fake_session, connection=ok({"isConnection": False}))
        device = PurifierDevice(_client(fake_session), _attr())

        state = await device.refresh()

        assert state.network_status is False
        assert [url for _, url, _ in fake_session.calls] == [urls["connection"]]


class TestConnectionUnknown:
    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param(SERVER_ERROR, id="http-500"),
            pytest.param(result_code("E5000"), id="result-code"),
            pytest.param(ClientConnectionError("down"), id="transport"),
            pytest.param(FakeResponse(text="<html>", content_type="text/html"), id="not-json"),
            pytest.param(ok({}), id="no-flag"),
            pytest.param(ok({"isConnection": "true"}), id="flag-not-boolean"),
        ],
    )
    async def test_other_reads_proceed(self, fake_session, outcome):
        purifier = await _poll_one(fake_session, connection=outcome, iaq=ok(IAQ))

        assert purifier.network_status is None
        assert purifier.is_on is True
        assert purifier.particulate_matter_2_5 == 12
        assert sorted(_sent(fake_session, "S1")) == sorted(device_urls("S1").values())


class TestGradeOnlyModel:
    @pytest.mark.parametrize(
        "model",
        ["AP-2015E", "AP-1515G", "AP-1512HHS", "AP-1519P", "ap-2015e", "AP-2015E(GRAPHITE_US)"],
    )
    def test_capability(self, model):
        assert capabilities_for(_attr(model)).particle_grade_only is True

    @pytest.mark.parametrize("model", ["AP-1234X", "AP-1512HH", "AIRMEGA-250S", "AP-1720G", None])
    def test_other_models_report_concentrations(self, model):
        assert capabilities_for(_attr(model)).particle_grade_only is False

    @pytest.mark.parametrize(
        ("model", "modes"),
        [
            ("AP-2015E", ("auto", "night")),
            ("AP-1720G", ("auto", "night", "rapid")),
            ("AP-1515G", ("auto", "night")),
            ("AP-1512HHS", ("auto", "eco")),
            ("AP-1519P", ("auto", "eco")),
            ("AP-2524C", ("auto", "night", "rapid", "eco")),
            ("AP-1022K", ("auto", "night")),
        ],
    )
    def test_selectable_modes(self, model, modes):
        assert capabilities_for(_attr(model)).modes == modes

    def test_icons_is_known_by_its_product_model(self):
        assert "half_off" in capabilities_for(_attr("AP-1022K")).light_modes

    def test_450s_reports_concentrations(self):
        assert capabilities_for(_attr("AP-2524C")).particle_grade_only is False

    def test_mighty_s_keeps_its_modes(self):
        capabilities = capabilities_for(_attr("AP-1512HHS"))
        assert capabilities.modes == ("auto", "eco")
        assert capabilities.particle_grade_only is True

    def test_product_model_is_used_when_the_name_matches_nothing(self):
        attr = _attr(GRADE_ONLY_MODEL)
        attr.model = "AIRMEGA 400S"
        assert capabilities_for(attr).particle_grade_only is True

    async def test_air_quality_endpoint_is_not_requested(self, fake_session):
        _add_listing(fake_session, [_row(model=GRADE_ONLY_MODEL)])
        urls = add_device_routes(
            fake_session,
            status=status_ok({"0001": 1, "0002": 1, "0003": 2, "000E": 3}),
            # Would supply a grade and concentrations if it were ever asked.
            iaq=ok(IAQ),
        )

        purifier = (await _poll(_client(fake_session))).purifiers["S1"]

        assert fake_session.requests("get", urls["iaq"]) == []
        expected = sorted(url for name, url in urls.items() if name != "iaq")
        assert sorted(_sent(fake_session, "S1")) == expected
        assert purifier.aq_grade == 3
        assert purifier.particulate_matter_2_5 is None
        assert purifier.particulate_matter_10 is None
        assert purifier.carbon_dioxide is None
        assert purifier.network_status is True
        assert purifier.is_on is True

    @pytest.mark.parametrize(
        ("grades", "expected"),
        [
            ({"000E": 1}, 1),
            ({"000E": 4}, 4),
            ({"002F": 2}, 2),
            ({"000E": 1, "002F": 4}, 1),
            ({"000E": 4, "002F": 1}, 4),
            ({"000E": 0, "002F": 3}, 3),
            ({"000E": 0}, None),
            ({"000E": 0, "002F": 0}, None),
            ({}, None),
        ],
    )
    async def test_grade_comes_from_the_status(self, fake_session, grades, expected):
        purifier = await _poll_one(
            fake_session, GRADE_ONLY_MODEL, status=status_ok({"0001": 1, **grades}), iaq=ok(IAQ)
        )
        assert purifier.aq_grade == expected
        assert purifier.particulate_matter_2_5 is None
        assert purifier.particulate_matter_10 is None

    async def test_single_device_refresh_skips_the_air_quality_endpoint(self, fake_session):
        urls = add_device_routes(fake_session, status=status_ok({"0001": 1, "000E": 2}))
        device = PurifierDevice(_client(fake_session), _attr(GRADE_ONLY_MODEL))

        state = await device.refresh()

        assert state.aq_grade == 2
        assert fake_session.requests("get", urls["iaq"]) == []


class TestConcentrationModel:
    async def test_readings_from_overall_value_and_list(self, fake_session):
        purifier = await _poll_one(fake_session, status=status_ok({"0001": 1}), iaq=ok(IAQ))
        assert purifier.particulate_matter_2_5 == 12
        assert purifier.particulate_matter_10 == 20
        assert purifier.carbon_dioxide == 450

    async def test_grade_falls_back_to_the_air_quality_endpoint(self, fake_session):
        purifier = await _poll_one(fake_session, status=status_ok({"0001": 1}), iaq=ok(IAQ))
        assert purifier.aq_grade == 2

    async def test_status_grade_wins_over_the_air_quality_endpoint(self, fake_session):
        purifier = await _poll_one(
            fake_session, status=status_ok({"0001": 1, "002F": 4}), iaq=ok(IAQ)
        )
        assert purifier.aq_grade == 4
        assert purifier.particulate_matter_2_5 == 12

    async def test_only_pm10_reported(self, fake_session):
        purifier = await _poll_one(
            fake_session, iaq=ok({"pmType": "pm10", "iaqValue": 179, "iaqGrade": 3, "iaqList": []})
        )
        assert purifier.particulate_matter_10 == 179
        assert purifier.particulate_matter_2_5 is None
        assert purifier.carbon_dioxide is None
        assert purifier.aq_grade == 3


class TestOptionalReads:
    async def test_offline_code_marks_the_device_offline(self, fake_session):
        purifier = await _poll_one(
            fake_session,
            iaq=result_code(DEVICE_OFFLINE),
            timer=ok({"offTimer": "60"}),
            supplies=ok({"suppliesList": [MAX2]}),
        )

        assert DEVICE_OFFLINE == "F1014"
        assert purifier.network_status is False
        assert purifier.particulate_matter_2_5 is None
        assert purifier.aq_grade is None
        # The other answers of the same poll are still reported.
        assert purifier.is_on is True
        assert purifier.timer == 60
        assert purifier.max2_pct == 61

    async def test_offline_code_wins_over_an_unknown_connection(self, fake_session):
        purifier = await _poll_one(
            fake_session, connection=SERVER_ERROR, iaq=result_code(DEVICE_OFFLINE)
        )
        assert purifier.network_status is False

    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param(result_code("E5000"), id="result-code"),
            pytest.param(SERVER_ERROR, id="http-500"),
            pytest.param(ClientConnectionError("down"), id="transport"),
        ],
    )
    async def test_air_quality_failure_leaves_readings_empty(self, fake_session, outcome):
        purifier = await _poll_one(fake_session, status=status_ok({"0001": 1}), iaq=outcome)
        assert purifier.network_status is True
        assert purifier.is_on is True
        assert purifier.particulate_matter_2_5 is None
        assert purifier.particulate_matter_10 is None
        assert purifier.carbon_dioxide is None
        assert purifier.aq_grade is None

    async def test_air_quality_failure_keeps_the_status_grade(self, fake_session):
        purifier = await _poll_one(
            fake_session, status=status_ok({"0001": 1, "002F": 2}), iaq=result_code("E5000")
        )
        assert purifier.aq_grade == 2

    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param(result_code("E5000"), id="result-code"),
            pytest.param(result_code(DEVICE_OFFLINE), id="offline-code"),
            pytest.param(SERVER_ERROR, id="http-500"),
            pytest.param(ClientConnectionError("down"), id="transport"),
        ],
    )
    async def test_timer_failure_leaves_the_timer_empty(self, fake_session, outcome):
        purifier = await _poll_one(fake_session, timer=outcome)
        assert purifier.timer is None
        # Only the air quality endpoint's offline code is a connection signal.
        assert purifier.network_status is True
        assert purifier.is_on is True
        assert purifier.particulate_matter_2_5 == 7

    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param(result_code("E5000"), id="result-code"),
            pytest.param(result_code(DEVICE_OFFLINE), id="offline-code"),
            pytest.param(SERVER_ERROR, id="http-500"),
            pytest.param(ClientConnectionError("down"), id="transport"),
        ],
    )
    async def test_supplies_failure_leaves_filters_empty(self, fake_session, outcome):
        purifier = await _poll_one(fake_session, supplies=outcome)
        assert purifier.filters is None
        assert purifier.pre_filter_pct is None
        assert purifier.max2_pct is None
        assert purifier.odor_filter_pct is None
        assert purifier.network_status is True
        assert purifier.is_on is True

    async def test_every_optional_read_failing_still_builds_the_device(self, fake_session):
        purifier = await _poll_one(
            fake_session,
            connection=result_code("E5000"),
            iaq=result_code("E5000"),
            timer=result_code("E5000"),
            supplies=result_code("E5000"),
            sensor=result_code("E5000"),
            firmware=result_code("E5000"),
        )
        assert purifier.network_status is None
        assert purifier.light_sensor is None
        assert purifier.mcu_version is None
        assert purifier.is_on is True
        assert purifier.auto_mode is True
        assert purifier.fan_speed == 2


class TestLightSensor:
    @pytest.mark.parametrize("model", ["AP-1515G", "AP-1512HHS"])
    async def test_models_without_the_sensor_are_not_asked(self, fake_session, model):
        purifier = await _poll_one(fake_session, model)
        assert purifier.light_sensor is None
        assert device_urls("S1")["sensor"] not in _sent(fake_session, "S1")

    @pytest.mark.parametrize("model", ["AP-2015E", "AP-1720G", "AP-2524C", "AP-1022K"])
    async def test_models_with_the_sensor(self, fake_session, model):
        assert (await _poll_one(fake_session, model)).light_sensor == 318

    @pytest.mark.parametrize(
        "data", [None, {"sensorInfo": None}, {"sensorInfo": {"attributes": {"0002": 12}}}]
    )
    async def test_missing_reading(self, fake_session, data):
        assert (await _poll_one(fake_session, sensor=ok(data))).light_sensor is None

    def test_only_the_250s_is_inverted(self):
        assert capabilities_for(_attr("AP-1720G")).inverted_light_sensor is True
        assert capabilities_for(_attr("AP-2015E")).inverted_light_sensor is False


class TestFirmware:
    async def _polls(self, session: FakeSession, monkeypatch, *steps: float, **routes: Any):
        """Poll once per step, moving the clock forward by it first."""
        _add_listing(session, [_row()])
        urls = add_device_routes(session, **routes)
        client = _client(session)
        clock = [1000.0]
        monkeypatch.setattr(data_module, "monotonic", lambda: clock[0])
        versions = []
        for step in steps:
            clock[0] += step
            versions.append((await _poll(client)).purifiers["S1"].mcu_version)
        return versions, len(session.requests("get", urls["firmware"]))

    async def test_version_is_read_every_six_hours(self, fake_session, monkeypatch):
        answers = (firmware_ok("V1"), firmware_ok("V2"))
        versions, requests = await self._polls(
            fake_session, monkeypatch, 0, 60, 6 * 3600, firmware=answers
        )
        assert versions == ["V1", "V1", "V2"]
        assert requests == 2

    async def test_failure_is_retried_after_ten_minutes(self, fake_session, monkeypatch):
        answers = (result_code("E5000"), firmware_ok("V1"))
        versions, requests = await self._polls(
            fake_session, monkeypatch, 0, 60, 600, firmware=answers
        )
        assert versions == [None, None, "V1"]
        assert requests == 2

    async def test_failure_keeps_the_last_version(self, fake_session, monkeypatch):
        answers = (firmware_ok("V1"), result_code("E5000"))
        versions, _ = await self._polls(fake_session, monkeypatch, 0, 6 * 3600, firmware=answers)
        assert versions == ["V1", "V1"]

    async def test_offline_device_keeps_the_last_version(self, fake_session, monkeypatch):
        connection = (ok({"isConnection": True}), ok({"isConnection": False}))
        versions, requests = await self._polls(
            fake_session, monkeypatch, 0, 60, connection=connection
        )
        assert versions == ["V1.0.0.1", "V1.0.0.1"]
        assert requests == 1

    @pytest.mark.parametrize("answer", [firmware_ok(None), ok({"versions": None}), ok(None)])
    async def test_unknown_version(self, fake_session, answer):
        assert (await _poll_one(fake_session, firmware=answer)).mcu_version is None


class TestStatusIsRequired:
    OUTCOMES = (
        pytest.param(result_code("E5000"), id="result-code"),
        pytest.param(result_code(DEVICE_OFFLINE), id="offline-code"),
        pytest.param(SERVER_ERROR, id="http-500"),
        pytest.param(ClientConnectionError("down"), id="transport"),
        pytest.param(FakeResponse(text="<html>", content_type="text/html"), id="not-json"),
    )

    @pytest.mark.parametrize("outcome", OUTCOMES)
    async def test_failed_status_marks_only_that_device_failed(self, fake_session, outcome):
        _add_listing(fake_session, [_row("S1"), _row("S2")])
        add_device_routes(fake_session, "S1", status=outcome)
        add_device_routes(fake_session, "S2")

        data = await _poll(_client(fake_session))

        assert set(data.purifiers) == {"S2"}
        assert data.failed_device_ids == ("S1",)
        assert data.purifiers["S2"].is_on is True

    @pytest.mark.parametrize("outcome", OUTCOMES)
    async def test_single_device_refresh_raises(self, fake_session, outcome):
        add_device_routes(fake_session, status=outcome)
        device = PurifierDevice(_client(fake_session), _attr())

        with pytest.raises(CowayError):
            await device.refresh()
        assert device.state is None

    async def test_result_code_is_kept_on_the_error(self, fake_session):
        add_device_routes(fake_session, status=result_code("E5000"))
        device = PurifierDevice(_client(fake_session), _attr())

        with pytest.raises(ResultCodeError, match="code E5000") as info:
            await device.refresh()
        assert info.value.code == "E5000"

    async def test_only_device_failing_raises_from_the_poll(self, fake_session):
        _add_listing(fake_session, [_row()])
        add_device_routes(fake_session, status=result_code("E5000"))
        with pytest.raises(ResultCodeError, match="code E5000"):
            await _poll(_client(fake_session))

    async def test_additional_device_failures_are_logged(self, fake_session, caplog):
        _add_listing(fake_session, [_row("S1"), _row("S2")])
        add_device_routes(fake_session, "S1", status=result_code("E5001"))
        add_device_routes(fake_session, "S2", status=result_code("E5002"))

        with (
            caplog.at_level(logging.WARNING, logger="pycoway"),
            pytest.raises(ResultCodeError, match="code E5001"),
        ):
            await _poll(_client(fake_session))

        assert "purifier 2 also failed" in caplog.text
        assert "E5002" not in caplog.text
        assert "purifier 1" in caplog.text  # named as the error that was raised


class TestAccountWideErrors:
    @pytest.mark.parametrize("read", DEVICE_READS)
    async def test_maintenance_code_fails_the_poll(self, fake_session, read):
        _add_listing(fake_session, [_row("S1"), _row("S2")])
        add_device_routes(fake_session, "S1", **{read: result_code("M1000")})
        add_device_routes(fake_session, "S2")

        with pytest.raises(ServerMaintenance):
            await _poll(_client(fake_session))

    @pytest.mark.parametrize("read", DEVICE_READS)
    async def test_maintenance_code_fails_a_single_device_refresh(self, fake_session, read):
        add_device_routes(fake_session, **{read: result_code("M1000")})
        with pytest.raises(ServerMaintenance):
            await PurifierDevice(_client(fake_session), _attr()).refresh()

    @pytest.mark.parametrize("read", DEVICE_READS)
    async def test_rate_limit_is_not_swallowed(self, fake_session, read):
        limited = FakeResponse(status=429)
        limited.headers = {"Retry-After": "30"}
        _add_listing(fake_session, [_row("S1"), _row("S2")])
        add_device_routes(fake_session, "S1", **{read: limited})
        add_device_routes(fake_session, "S2")

        with pytest.raises(RateLimited) as info:
            await _poll(_client(fake_session))
        assert info.value.retry_after == 30


class _Host:
    """A token store whose provider hands out a new token once one is rejected."""

    def __init__(self) -> None:
        self.provider = FakeTokenProvider("acc-old")
        self.rejected: list[str] = []

    async def token_rejected(self, token: str) -> None:
        self.rejected.append(token)
        self.provider.token = "acc-new"

    def client(self, session: FakeSession) -> CowayClient:
        client = CowayClient(
            self.provider, session=session, timezone="UTC", on_token_rejected=self.token_rejected
        )
        client.access_token = "acc-old"
        client.places = [DEFAULT_PLACE]
        return client


class TestTokenRejection:
    ANSWERS = {
        "connection": ok({"isConnection": True}),
        "status": status_ok(),
        "iaq": ok(IAQ),
        "timer": ok({"offTimer": "0"}),
        "supplies": ok({"suppliesList": [MAX2]}),
        "sensor": ok({"sensorInfo": {"attributes": {"0007": 318}}}),
        "firmware": firmware_ok("V1.0.0.1"),
    }

    @pytest.mark.parametrize("read", DEVICE_READS)
    async def test_poll_is_renewed_and_retried_once(self, fake_session, read):
        _add_listing(fake_session, [_row()])
        urls = add_device_routes(fake_session, **{read: (EXPIRED, self.ANSWERS[read])})
        host = _Host()

        data = await _poll(host.client(fake_session))

        assert data.failed_device_ids == ()
        assert data.purifiers["S1"].is_on is True
        assert host.rejected == ["acc-old"]
        sent = [r["headers"]["authorization"] for r in fake_session.requests("get", urls[read])]
        assert sent == ["Bearer acc-old", "Bearer acc-new"]

    @pytest.mark.parametrize("read", DEVICE_READS)
    async def test_single_device_refresh_is_renewed_and_retried_once(self, fake_session, read):
        urls = add_device_routes(fake_session, **{read: (EXPIRED, self.ANSWERS[read])})
        host = _Host()
        device = PurifierDevice(host.client(fake_session), _attr())

        state = await asyncio.wait_for(device.refresh(), timeout=5)

        assert state.is_on is True
        assert host.rejected == ["acc-old"]
        sent = [r["headers"]["authorization"] for r in fake_session.requests("get", urls[read])]
        assert sent == ["Bearer acc-old", "Bearer acc-new"]

    @pytest.mark.parametrize("read", DEVICE_READS)
    async def test_token_rejected_twice_is_not_retried_again(self, fake_session, read):
        urls = add_device_routes(fake_session, **{read: EXPIRED})
        host = _Host()
        device = PurifierDevice(host.client(fake_session), _attr())

        with pytest.raises(CowayError, match="again right after it was renewed"):
            await asyncio.wait_for(device.refresh(), timeout=5)

        assert host.rejected == ["acc-old"]
        assert len(fake_session.requests("get", urls[read])) == 2


class TestRegion:
    @pytest.mark.parametrize(
        ("place", "region"),
        [
            ({"placeId": "p1", "deviceCnt": 1, "region": "EUR"}, "EUR"),
            ({"placeId": "p1", "deviceCnt": 1, "region": "GBR"}, "GBR"),
            ({"placeId": "p1", "deviceCnt": 1, "region": "NUS"}, "NUS"),
            ({"placeId": "p1", "deviceCnt": 1}, "NUS"),
            ({"placeId": "p1", "deviceCnt": 1, "region": None}, "NUS"),
            ({"placeId": "p1", "deviceCnt": 1, "region": ""}, "NUS"),
        ],
    )
    async def test_device_requests_carry_the_place_region(self, fake_session, place, region):
        _add_listing(fake_session, [_row()])
        urls = add_device_routes(fake_session)

        data = await _poll(_client(fake_session, [place]))

        assert data.purifiers["S1"].device_attr.region == region
        for name, url in urls.items():
            (request,) = fake_session.requests("get", url)
            assert request["headers"]["region"] == region, name
        (iaq,) = fake_session.requests("get", urls["iaq"])
        assert iaq["params"] == {"region": region}
        for name in ("connection", "status", "timer", "sensor", "firmware"):
            (request,) = fake_session.requests("get", urls[name])
            assert request["params"] is None, name
        (supplies,) = fake_session.requests("get", urls["supplies"])
        assert supplies["params"] == {"membershipYn": "N", "langCd": "en"}

    async def test_each_device_uses_the_region_of_its_own_place(self, fake_session):
        places = [
            {"placeId": 123456, "deviceCnt": 1, "region": "EUR"},
            {"placeId": "p2", "deviceCnt": 1},
        ]
        fake_session.add(
            "get", f"{PLACES_URL}/123456/devices", ok({"content": [_row("S1", place_id=123456)]})
        )
        fake_session.add(
            "get", f"{PLACES_URL}/p2/devices", ok({"content": [_row("S2", place_id="p2")]})
        )
        fake_session.add("get", NOTICES_URL, ok({"content": []}))
        first = add_device_routes(fake_session, "S1", 123456)
        second = add_device_routes(fake_session, "S2", "p2")

        data = await _poll(_client(fake_session, places))

        assert set(data.purifiers) == {"S1", "S2"}
        for urls, region in ((first, "EUR"), (second, "NUS")):
            for name, url in urls.items():
                (request,) = fake_session.requests("get", url)
                assert request["headers"]["region"] == region, name
        assert fake_session.requests("get", first["iaq"])[0]["params"] == {"region": "EUR"}
        assert fake_session.requests("get", second["iaq"])[0]["params"] == {"region": "NUS"}

    async def test_attributes_without_a_region_default_to_nus(self, fake_session):
        urls = add_device_routes(fake_session)
        device = PurifierDevice(_client(fake_session), _attr(region=None))

        await device.refresh()

        for name in ("connection", "status", "iaq", "timer"):
            (request,) = fake_session.requests("get", urls[name])
            assert request["headers"]["region"] == "NUS", name
        assert fake_session.requests("get", urls["iaq"])[0]["params"] == {"region": "NUS"}


class TestControlStatus:
    async def test_returns_the_status_data_and_sends_one_request(self, fake_session):
        urls = add_device_routes(fake_session, status=status_ok({"0001": 1, "0003": 2}))
        device = PurifierDevice(_client(fake_session), _attr(region="EUR"))

        data = await device.control_status()

        assert data == {
            "statusInfo": {
                "requestId": "000000000004E-01",
                "attributes": {"0001": 1, "0003": 2},
            }
        }
        ((method, url, kwargs),) = fake_session.calls
        assert (method, url) == ("get", urls["status"])
        assert kwargs["headers"]["region"] == "EUR"
        assert device.state is None

    async def test_rejected_token_is_renewed_and_retried(self, fake_session):
        urls = add_device_routes(fake_session, status=(EXPIRED, status_ok()))
        host = _Host()
        device = PurifierDevice(host.client(fake_session), _attr())

        data = await device.control_status()

        assert data["statusInfo"]["attributes"]["0001"] == 1
        sent = [r["headers"]["authorization"] for r in fake_session.requests("get", urls["status"])]
        assert sent == ["Bearer acc-old", "Bearer acc-new"]

    async def test_result_code_raises(self, fake_session):
        add_device_routes(fake_session, status=result_code("E5000"))
        device = PurifierDevice(_client(fake_session), _attr())
        with pytest.raises(ResultCodeError):
            await device.control_status()


class TestCollection:
    async def test_list_discovers_without_reading_devices(self, fake_session):
        _add_listing(fake_session, [_row("S1"), _row("S2", GRADE_ONLY_MODEL)])

        devices = await _client(fake_session).devices.list()

        assert [d.attributes.device_id for d in devices] == ["S1", "S2"]
        assert [d.capabilities.particle_grade_only for d in devices] == [False, True]
        assert [d.state for d in devices] == [None, None]
        assert [url for _, url, _ in fake_session.calls] == [f"{PLACES_URL}/p1/devices"]

    async def test_batch_device_reuses_snapshot_and_targets_second_purifier(self, fake_session):
        _add_listing(fake_session, [_row("S1"), _row("S2")])
        add_device_routes(fake_session, "S1")
        urls = add_device_routes(fake_session, "S2")
        client = _client(fake_session)

        data = await _poll(client)
        state = data.purifiers["S2"]
        device = client.devices.for_state(state)
        assert device.state is state

        client._control_purifier = AsyncMock(return_value={"code": "S1000"})
        await device.set_power(True)
        client._control_purifier.assert_awaited_once_with(state.device_attr, "0001", "1")

        before = len(fake_session.calls)
        assert (await device.refresh()).device_attr.device_id == "S2"
        # A single-device refresh reads that device only: no listing, no S1.
        # The firmware version is still cached from the poll.
        refreshed = [str(URL(url).with_query(None)) for _, url, _ in fake_session.calls[before:]]
        assert sorted(refreshed) == sorted(u for name, u in urls.items() if name != "firmware")

    @pytest.mark.parametrize("model", ["AP-2015E", "AP-1515G", "AP-1720G", "AP-1234X"])
    async def test_eco_the_purifier_entered_cannot_be_selected(self, fake_session, model):
        _add_listing(fake_session, [_row(model=model)])
        add_device_routes(fake_session, status=status_ok({"0001": 1, "0002": 6, "0003": 1}))
        client = _client(fake_session)
        state = (await _poll(client)).purifiers["S1"]
        assert state.eco_mode is True
        client._control_purifier = AsyncMock(return_value={"code": "S1000"})

        with pytest.raises(ValueError, match="Unsupported mode"):
            await client.devices.for_state(state).set_mode("eco")

        client._control_purifier.assert_not_awaited()

    async def test_device_without_serial_or_barcode_raises(self, fake_session):
        row = _row()
        del row["deviceSerial"]
        row["dvcNick"] = "Ghost"
        _add_listing(fake_session, [row])

        with pytest.raises(CowayError, match="Ghost has neither a serial number nor a barcode"):
            await _poll(_client(fake_session))
        assert not [url for _, url, _ in fake_session.calls if "/connection" in url]

    async def test_device_without_nickname_is_built(self, fake_session):
        row = _row()
        del row["dvcNick"]
        _add_listing(fake_session, [row])
        add_device_routes(fake_session)

        data = await _poll(_client(fake_session))

        assert set(data.purifiers) == {"S1"}
        assert data.purifiers["S1"].device_attr.name is None

    async def test_supplies_are_cached_for_ten_minutes(self, fake_session, monkeypatch):
        _add_listing(fake_session, [_row()])
        urls = add_device_routes(
            fake_session, supplies=ok({"suppliesList": [{"supplyNm": "Max2", "filterRemain": 0}]})
        )
        client = _client(fake_session)

        monkeypatch.setattr("pycoway.devices.data.monotonic", lambda: 100)
        await _poll(client)
        data = await _poll(client)
        assert data.purifiers["S1"].max2_pct == 0
        assert len(fake_session.requests("get", urls["supplies"])) == 1
        # Everything else is read on every poll.
        assert len(fake_session.requests("get", urls["status"])) == 2

        monkeypatch.setattr("pycoway.devices.data.monotonic", lambda: 701)
        await _poll(client)
        assert len(fake_session.requests("get", urls["supplies"])) == 2

    async def test_empty_supplies_are_not_cached(self, fake_session):
        _add_listing(fake_session, [_row()])
        urls = add_device_routes(fake_session)
        client = _client(fake_session)

        await _poll(client)
        await _poll(client)

        assert len(fake_session.requests("get", urls["supplies"])) == 2

    async def test_unavailable_supplies_are_left_out(self, fake_session):
        rows = [
            MAX2,
            {"supplyNm": "Pre-Filter", "filterRemain": 0, "filterRemainStatus": "NONE"},
            {"supplyNm": "Odor Filter", "filterRemain": 0, "filterRemainStatus": "UNAVAILABLE"},
        ]
        purifier = await _poll_one(fake_session, supplies=ok({"suppliesList": rows}))
        assert [f.name for f in purifier.filters] == ["Max2 Filter"]
        assert purifier.pre_filter_pct is None
        assert purifier.odor_filter_pct is None


class TestConstants:
    def test_endpoints_are_exactly_the_documented_ones(self):
        assert {member.name: member.value for member in Endpoint} == {
            "BASE_URI": f"https://{DOCUMENTED_HOST}/api/v1",
            "NOTICES": "/com/notices",
            "USER_INFO": "/com/my-info",
            "PLACES": "/com/places",
            "DEVICES": "/com/devices",
            "AIR_DEVICES": "/air/devices",
            "FIRMWARE": f"https://{DOCUMENTED_HOST}/api/v2/com/fota/places",
        }

    def test_grade_keys(self):
        from pycoway.constants import StatusCode

        assert StatusCode.PM10_GRADE == "000E"
        assert StatusCode.PM25_GRADE == "002F"

    def test_public_names_resolve(self):
        import pycoway

        for name in pycoway.__all__:
            assert hasattr(pycoway, name), name
        # Sensor code tables of the removed interface are no longer public.
        assert not [name for name in dir(pycoway) if name.startswith("Sensor")]
