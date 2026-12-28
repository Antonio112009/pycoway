"""Tests for device models dataclasses."""

from dataclasses import fields

from pycoway.devices.models import CowayPurifier, DeviceAttributes, FilterInfo, PurifierData


class TestFilterInfo:
    def test_all_fields(self):
        f = FilterInfo(
            name="Pre-Filter",
            filter_remain=80,
            filter_remain_status="AVAILABLE",
            replace_cycle=2,
            replace_cycle_unit="W",
            last_date="2026-01-01",
            next_date="2026-01-15",
            pollutants=["Pollen", "Large dust"],
            description="Removes large dust and pollen",
            pre_filter=True,
            server_reset=True,
        )
        assert f.name == "Pre-Filter"
        assert f.filter_remain == 80
        assert f.filter_remain_status == "AVAILABLE"
        assert f.replace_cycle == 2
        assert f.replace_cycle_unit == "W"
        assert f.last_date == "2026-01-01"
        assert f.next_date == "2026-01-15"
        assert f.pollutants == ["Pollen", "Large dust"]
        assert f.description == "Removes large dust and pollen"
        assert f.pre_filter is True
        assert f.server_reset is True

    def test_minimal_fields(self):
        f = FilterInfo(
            name=None,
            filter_remain=None,
            filter_remain_status=None,
            replace_cycle=None,
            replace_cycle_unit=None,
            last_date=None,
            next_date=None,
            pollutants=[],
            description=None,
            pre_filter=False,
            server_reset=False,
        )
        assert f.name is None
        assert f.filter_remain is None
        assert f.pollutants == []
        assert f.pre_filter is False

    def test_equality(self):
        kwargs = dict(
            name="Max2 Filter",
            filter_remain=43,
            filter_remain_status="AVAILABLE",
            replace_cycle=12,
            replace_cycle_unit="M",
            last_date=None,
            next_date=None,
            pollutants=["VOCs"],
            description=None,
            pre_filter=False,
            server_reset=False,
        )
        assert FilterInfo(**kwargs) == FilterInfo(**kwargs)


class TestDeviceAttributes:
    def test_all_fields(self):
        attr = DeviceAttributes(
            device_id="D1",
            model="AIRMEGA 250S",
            model_code="MC-250S",
            code="C250",
            name="Living Room",
            place_id="P1",
            region="EUR",
        )
        assert attr.device_id == "D1"
        assert attr.model == "AIRMEGA 250S"
        assert attr.model_code == "MC-250S"
        assert attr.code == "C250"
        assert attr.name == "Living Room"
        assert attr.place_id == "P1"
        assert attr.region == "EUR"

    def test_none_fields(self):
        attr = DeviceAttributes(
            device_id=None,
            model=None,
            model_code=None,
            code=None,
            name=None,
            place_id=None,
        )
        assert attr.device_id is None
        assert attr.name is None
        # The region is optional: device requests fall back to the default.
        assert attr.region is None

    def test_fields_are_exactly_the_documented_ones(self):
        assert [f.name for f in fields(DeviceAttributes)] == [
            "device_id",
            "model",
            "model_code",
            "code",
            "name",
            "place_id",
            "region",
        ]

    def test_equality(self):
        a = DeviceAttributes("D1", "M", "MC", "C", "N", "PL", "NUS")
        b = DeviceAttributes("D1", "M", "MC", "C", "N", "PL", "NUS")
        assert a == b
        assert a != DeviceAttributes("D1", "M", "MC", "C", "N", "PL", "EUR")


class TestCowayPurifier:
    def test_construction(self):
        attr = DeviceAttributes("D1", "M", "MC", "C", "N", "PL")
        purifier = CowayPurifier(
            device_attr=attr,
            network_status=True,
            is_on=True,
            auto_mode=True,
            eco_mode=False,
            night_mode=False,
            rapid_mode=False,
            fan_speed=2,
            light_on=True,
            light_mode=2,
            button_lock=0,
            timer=None,
            timer_remaining=None,
            pre_filter_pct=80,
            max2_pct=65,
            odor_filter_pct=None,
            aq_grade=1,
            particulate_matter_2_5=15,
            particulate_matter_10=25,
            carbon_dioxide=450,
            light_sensor=318,
            mcu_version="V1.0.0.1",
            pre_filter_change_frequency=112,
            smart_mode_sensitivity=3,
            filters=None,
        )
        assert purifier.is_on is True
        assert purifier.fan_speed == 2
        assert purifier.device_attr.device_id == "D1"
        assert purifier.pre_filter_pct == 80

    def test_removed_readings_are_gone(self):
        names = {f.name for f in fields(CowayPurifier)}
        assert "volatile_organic_compounds" not in names
        assert "air_quality_index" not in names


class TestPurifierData:
    def test_purifiers_dict(self):
        attr = DeviceAttributes("D1", "M", "MC", "C", "N", "PL")
        purifier = CowayPurifier(
            device_attr=attr,
            network_status=None,
            is_on=None,
            auto_mode=None,
            eco_mode=None,
            night_mode=None,
            rapid_mode=None,
            fan_speed=None,
            light_on=None,
            light_mode=None,
            button_lock=None,
            timer=None,
            timer_remaining=None,
            pre_filter_pct=None,
            max2_pct=None,
            odor_filter_pct=None,
            aq_grade=None,
            particulate_matter_2_5=None,
            particulate_matter_10=None,
            carbon_dioxide=None,
            light_sensor=None,
            mcu_version=None,
            pre_filter_change_frequency=None,
            smart_mode_sensitivity=None,
            filters=None,
        )
        data = PurifierData(purifiers={"D1": purifier})
        assert "D1" in data.purifiers
        assert data.purifiers["D1"].device_attr.device_id == "D1"
