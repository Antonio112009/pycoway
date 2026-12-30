"""Tests for parser module."""

import pytest

from pycoway.constants import LightMode
from pycoway.devices.parser import (
    build_filter_dict,
    build_filter_info_list,
    build_purifier,
    extract_parsed_info,
)


class TestBuildFilterDict:
    def test_pre_filter_keyed(self):
        filters = [{"supplyNm": "Pre-Filter", "filterRemain": 80}]
        result = build_filter_dict(filters)
        assert "pre-filter" in result
        assert result["pre-filter"]["filterRemain"] == 80

    def test_max2_filter_keyed(self):
        filters = [{"supplyNm": "MAX2 Filter", "filterRemain": 50}]
        result = build_filter_dict(filters)
        assert "max2" in result

    def test_both_filters(self):
        filters = [
            {"supplyNm": "Pre-Filter", "filterRemain": 80},
            {"supplyNm": "MAX2 Filter", "filterRemain": 50},
        ]
        result = build_filter_dict(filters)
        assert "pre-filter" in result
        assert "max2" in result

    def test_empty_list(self):
        assert build_filter_dict([]) == {}

    def test_odor_filter_is_keyed_without_overwriting_max2(self):
        filters = [
            {"supplyNm": "MAX2 Filter", "filterRemain": 50},
            {"supplyNm": "Deodorization Filter", "filterRemain": 40},
        ]
        result = build_filter_dict(filters)
        assert result["max2"]["filterRemain"] == 50
        assert result["odor-filter"]["filterRemain"] == 40

    @pytest.mark.parametrize("name", ["Some other filter", None])
    def test_only_filter_left_is_the_main_one(self, name):
        """Issue 76 of ha-coway: the US AP-1512HHS uses a different name."""
        filters = [
            {"supplyNm": "Pre-Filter", "filterRemain": 0, "preFilterYn": "Y"},
            {"supplyNm": name, "filterRemain": 59, "preFilterYn": "N"},
        ]
        result = build_filter_dict(filters)
        assert result["max2"]["filterRemain"] == 59
        assert result["pre-filter"]["filterRemain"] == 0

    @pytest.mark.parametrize(
        "filters",
        [
            [{"supplyNm": "First"}, {"supplyNm": "Second"}],
            [{"supplyNm": "Washable", "preFilterYn": "Y"}],
            [{"supplyNm": "Charcoal Filter", "preFilterYn": "N"}],
            [{"supplyNm": "Odor Filter", "preFilterYn": "N"}],
        ],
    )
    def test_main_filter_is_not_guessed(self, filters):
        assert "max2" not in build_filter_dict(filters)


class TestBuildFilterInfoList:
    def test_builds_from_raw_supplies(self):
        raw = [
            {
                "supplyNm": "Pre-Filter",
                "filterRemain": 0,
                "filterRemainStatus": "INITIAL",
                "replaceCycle": 2,
                "replaceCycleUnit": "W",
                "lastDate": "",
                "nextDate": "",
                "preFilterYn": "Y",
                "serverResetFilterYn": "Y",
                "supplyContent": "<div>Removes dust</div>",
                "pollutions": [
                    {"pollutionNm": "Pollen"},
                    {"pollutionNm": "Large dust"},
                ],
            },
            {
                "supplyNm": "Max2 Filter",
                "filterRemain": 43,
                "filterRemainStatus": "AVAILABLE",
                "replaceCycle": 12,
                "replaceCycleUnit": "M",
                "lastDate": "",
                "nextDate": "",
                "preFilterYn": "N",
                "serverResetFilterYn": "N",
                "supplyContent": "",
                "pollutions": [{"pollutionNm": "VOCs"}],
            },
        ]
        result = build_filter_info_list(raw)
        assert len(result) == 2

        pre = result[0]
        assert pre.name == "Pre-Filter"
        assert pre.filter_remain == 0
        assert pre.filter_remain_status == "INITIAL"
        assert pre.replace_cycle == 2
        assert pre.replace_cycle_unit == "W"
        assert pre.last_date is None  # empty string → None
        assert pre.pre_filter is True
        assert pre.server_reset is True
        assert pre.description == "Removes dust"
        assert pre.pollutants == ["Pollen", "Large dust"]

        m2 = result[1]
        assert m2.name == "Max2 Filter"
        assert m2.filter_remain == 43
        assert m2.replace_cycle == 12
        assert m2.replace_cycle_unit == "M"
        assert m2.pre_filter is False
        assert m2.server_reset is False
        assert m2.pollutants == ["VOCs"]

    def test_empty_list(self):
        assert build_filter_info_list([]) == []


class TestBuildPurifier:
    def test_basic_build(self, sample_device, sample_parsed_info):
        purifier = build_purifier(sample_device, sample_parsed_info)

        assert purifier.device_attr is sample_device
        assert purifier.device_attr.device_id == "ABC123"
        assert purifier.device_attr.model_code == "AIRMEGA-250S"
        assert purifier.device_attr.name == "Living Room"
        assert purifier.device_attr.place_id == "place-001"

        assert purifier.is_on is True
        assert purifier.auto_mode is True
        assert purifier.fan_speed == 2
        assert purifier.light_on is True
        assert purifier.light_mode == 2
        assert purifier.button_lock == 0
        assert purifier.timer_remaining == 120
        assert purifier.smart_mode_sensitivity == 3
        assert purifier.network_status is True

    @pytest.mark.parametrize("connected", [True, False, None])
    def test_network_status_is_the_connection_flag(
        self, sample_device, sample_parsed_info, connected
    ):
        sample_parsed_info["connected"] = connected
        assert build_purifier(sample_device, sample_parsed_info).network_status is connected

    def test_filter_values(self, sample_device, sample_parsed_info):
        purifier = build_purifier(sample_device, sample_parsed_info)
        assert purifier.pre_filter_pct == 80
        assert purifier.max2_pct == 65
        assert purifier.odor_filter_pct is None
        assert purifier.pre_filter_change_frequency == 112
        assert purifier.filters is None

    def test_air_quality_values(self, sample_device, sample_parsed_info):
        purifier = build_purifier(sample_device, sample_parsed_info)
        assert purifier.particulate_matter_2_5 == 15
        assert purifier.particulate_matter_10 == 25
        assert purifier.carbon_dioxide == 450
        assert purifier.aq_grade == 1

    def test_no_filters(self, sample_device, sample_parsed_info):
        sample_parsed_info["filter_info"] = {}
        purifier = build_purifier(sample_device, sample_parsed_info)
        # Supplies are the only source: nothing is derived from sensor data.
        assert purifier.pre_filter_pct is None
        assert purifier.max2_pct is None
        assert purifier.odor_filter_pct is None
        assert purifier.pre_filter_change_frequency is None

    def test_raw_filters_become_filter_info(self, sample_device, sample_parsed_info):
        raw = [{"supplyNm": "Max2 Filter", "filterRemain": 43}]
        purifier = build_purifier(sample_device, sample_parsed_info, raw_filters=raw)
        assert [f.name for f in purifier.filters] == ["Max2 Filter"]

    def test_mode_flags(self, sample_device, sample_parsed_info):
        # mode_value == 1 => auto_mode
        assert build_purifier(sample_device, sample_parsed_info).auto_mode is True

        sample_parsed_info["status_info"]["0002"] = 2
        assert build_purifier(sample_device, sample_parsed_info).night_mode is True

        sample_parsed_info["status_info"]["0002"] = 5
        assert build_purifier(sample_device, sample_parsed_info).rapid_mode is True

        sample_parsed_info["status_info"]["0002"] = 6
        p = build_purifier(sample_device, sample_parsed_info)
        assert p.eco_mode is True
        assert p.auto_mode is False

    def test_light_mode_compares_with_lightmode_enum(self, sample_device, sample_parsed_info):
        sample_parsed_info["status_info"]["0007"] = 2
        purifier = build_purifier(sample_device, sample_parsed_info)
        assert purifier.light_mode == LightMode.OFF

        sample_parsed_info["status_info"]["0007"] = 0
        purifier = build_purifier(sample_device, sample_parsed_info)
        assert purifier.light_mode == LightMode.ON
        assert purifier.light_on is False

    def test_no_aq_grade(self, sample_device, sample_parsed_info):
        sample_parsed_info["aq_grade"] = None
        purifier = build_purifier(sample_device, sample_parsed_info)
        assert purifier.aq_grade is None

    def test_odor_filter_from_supply_data(self, sample_device, sample_parsed_info):
        sample_parsed_info["filter_info"]["odor-filter"] = {"filterRemain": 35}
        purifier = build_purifier(sample_device, sample_parsed_info)
        assert purifier.odor_filter_pct == 35

    def test_timer_is_the_timer_info(self, sample_device, sample_parsed_info):
        sample_parsed_info["timer_info"] = 60
        purifier = build_purifier(sample_device, sample_parsed_info)
        assert purifier.timer == 60
        # The remaining time is a separate status key.
        assert purifier.timer_remaining == 120

    def test_button_lock_is_ignored_on_models_without_it(self, sample_device, sample_parsed_info):
        sample_device.model_code = "AP-2015E"
        assert build_purifier(sample_device, sample_parsed_info).button_lock is None


def _status(**attributes) -> dict:
    return {"statusInfo": {"requestId": "000000000004E-01", "attributes": attributes}}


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


class TestExtractParsedInfo:
    def test_shape(self):
        info = extract_parsed_info({}, {}, None)
        assert info == {
            "connected": None,
            "sensor_info": {},
            "status_info": {},
            "aq_grade": None,
            "filter_info": {},
            "timer_info": None,
        }

    @pytest.mark.parametrize("connected", [True, False, None])
    def test_connected_is_passed_through(self, connected):
        assert extract_parsed_info({}, {}, connected)["connected"] is connected

    def test_status_attributes(self):
        info = extract_parsed_info(_status(**{"0001": 1, "0002": 1, "0003": 2}), {}, True)
        assert info["status_info"] == {"0001": 1, "0002": 1, "0003": 2}

    def test_string_status_values_parse_like_numbers(self, sample_device):
        numbers = {"0001": 1, "0002": 6, "0003": 3, "0007": 2, "0024": 1, "000E": 3}
        strings = {key: str(value) for key, value in numbers.items()}
        from_numbers = extract_parsed_info(_status(**numbers), {}, True)
        from_strings = extract_parsed_info(_status(**strings), {}, True)

        assert from_strings == from_numbers
        purifier = build_purifier(sample_device, from_strings)
        assert purifier.is_on is True
        assert purifier.eco_mode is True
        assert purifier.fan_speed == 3
        assert purifier.light_on is True
        assert purifier.button_lock == 1
        assert purifier.aq_grade == 3

    def test_string_zero_power_is_off(self, sample_device):
        purifier = build_purifier(
            sample_device, extract_parsed_info(_status(**{"0001": "0"}), {}, True)
        )
        assert purifier.is_on is False

    def test_non_numeric_status_value_is_preserved(self):
        info = extract_parsed_info(_status(**{"0001": "1", "00FF": "abc"}), {}, True)
        assert info["status_info"] == {"0001": 1, "00FF": "abc"}

    @pytest.mark.parametrize(
        "status_data",
        [
            {},
            {"statusInfo": None},
            {"statusInfo": []},
            {"statusInfo": {}},
            {"statusInfo": {"attributes": None}},
            {"statusInfo": {"attributes": [1, 2]}},
        ],
    )
    def test_malformed_status_is_empty(self, status_data):
        assert extract_parsed_info(status_data, {}, True)["status_info"] == {}

    def test_concentrations_from_overall_reading_and_list(self):
        info = extract_parsed_info(_status(**{"0001": 1}), IAQ, True)
        assert info["sensor_info"] == {"pm_2_5": 12, "pm_10": 20, "co2": 450}

    def test_overall_reading_wins_over_the_list(self):
        iaq = {
            "pmType": "pm25",
            "iaqValue": 12,
            "iaqList": [{"pmType": "pm25", "iaqValue": 99}],
        }
        assert extract_parsed_info({}, iaq, True)["sensor_info"] == {"pm_2_5": 12}

    def test_sensor_type_is_case_insensitive_and_values_may_be_strings(self):
        iaq = {"pmType": "PM10", "iaqValue": "31", "iaqList": [{"pmType": "CO2", "iaqValue": "0"}]}
        assert extract_parsed_info({}, iaq, True)["sensor_info"] == {"pm_10": 31, "co2": 0}

    def test_unknown_sensor_types_and_empty_values_are_skipped(self):
        iaq = {
            "pmType": "pm25",
            "iaqValue": "",
            "iaqList": [
                {"pmType": "vocs", "iaqValue": 10},
                {"pmType": "pm10", "iaqValue": None},
                {"iaqValue": 5},
                None,
                "pm10",
            ],
        }
        assert extract_parsed_info({}, iaq, True)["sensor_info"] == {}

    @pytest.mark.parametrize("iaq_list", [None, [], {}, ""])
    def test_missing_sensor_list(self, iaq_list):
        iaq = {"pmType": "pm25", "iaqValue": 4, "iaqList": iaq_list}
        assert extract_parsed_info({}, iaq, True)["sensor_info"] == {"pm_2_5": 4}

    @pytest.mark.parametrize("iaq_list", [5, True])
    def test_scalar_sensor_list_is_ignored(self, iaq_list):
        iaq = {"pmType": "pm25", "iaqValue": 4, "iaqList": iaq_list}
        assert extract_parsed_info({}, iaq, True)["sensor_info"] == {"pm_2_5": 4}

    def test_grade_from_pm10_key(self):
        info = extract_parsed_info(_status(**{"000E": 3}), {}, True)
        assert info["aq_grade"] == 3

    def test_grade_from_pm25_key(self):
        info = extract_parsed_info(_status(**{"002F": 2}), {}, True)
        assert info["aq_grade"] == 2

    def test_pm10_grade_beats_pm25_grade(self):
        info = extract_parsed_info(_status(**{"000E": 1, "002F": 4}), IAQ, True)
        assert info["aq_grade"] == 1

    def test_zero_pm10_grade_falls_through_to_pm25_grade(self):
        info = extract_parsed_info(_status(**{"000E": 0, "002F": 4}), {}, True)
        assert info["aq_grade"] == 4

    @pytest.mark.parametrize(
        "attributes",
        [{}, {"000E": 0}, {"000E": "0"}, {"000E": 0, "002F": 0}, {"000E": ""}, {"000E": None}],
    )
    def test_zero_or_missing_grade_is_none(self, attributes):
        info = extract_parsed_info(_status(**{"0001": 1, **attributes}), {}, True)
        assert info["aq_grade"] is None

    def test_grade_falls_back_to_the_air_quality_endpoint(self):
        info = extract_parsed_info(_status(**{"0001": 1}), IAQ, True)
        assert info["aq_grade"] == 2

    def test_zero_status_grades_fall_back_to_the_air_quality_endpoint(self):
        info = extract_parsed_info(_status(**{"000E": 0, "002F": 0}), IAQ, True)
        assert info["aq_grade"] == 2

    def test_status_grade_beats_the_air_quality_endpoint(self):
        info = extract_parsed_info(_status(**{"002F": 3}), IAQ, True)
        assert info["aq_grade"] == 3

    @pytest.mark.parametrize(
        ("timer_data", "expected"),
        [
            ({"offTimer": "0"}, 0),
            ({"offTimer": "120"}, 120),
            ({"offTimer": 60}, 60),
            ({"offTimer": ""}, None),
            ({"offTimer": "soon"}, None),
            ({}, None),
            (None, None),
        ],
    )
    def test_timer_from_off_timer(self, timer_data, expected):
        assert extract_parsed_info({}, {}, True, timer_data)["timer_info"] == expected

    def test_timer_is_not_read_from_the_status(self, sample_device):
        info = extract_parsed_info(_status(**{"0008": 45}), {}, True, {"offTimer": "120"})
        purifier = build_purifier(sample_device, info)
        assert purifier.timer == 120
        assert purifier.timer_remaining == 45

    def test_filter_info_starts_empty(self):
        assert extract_parsed_info(_status(**{"0001": 1}), IAQ, True)["filter_info"] == {}
