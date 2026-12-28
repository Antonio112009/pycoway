"""Shared test fixtures for pycoway tests."""

import sys
from pathlib import Path

import pytest

# Keep direct test runs working with the src/ layout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pycoway.devices.models import DeviceAttributes  # noqa: E402
from tests.fakes import FakeSession  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that would open a real connection.

    AssertionError is outside the ``CowayError`` hierarchy, so the client's
    own error handling cannot swallow it and let the test pass.
    """

    async def refuse(self: object, method: str, url: object, **kwargs: object) -> None:
        raise AssertionError(f"test tried a real {method} request")

    monkeypatch.setattr("aiohttp.ClientSession._request", refuse)


@pytest.fixture
def fake_session() -> FakeSession:
    """A FakeSession to hand to a client via ``session=``."""
    return FakeSession()


@pytest.fixture
def sample_device() -> DeviceAttributes:
    """A minimal DeviceAttributes as constructed from a Coway API device."""
    return DeviceAttributes(
        device_id="ABC123",
        model=None,
        model_code="AIRMEGA-250S",
        code=None,
        name="Living Room",
        place_id="place-001",
    )


@pytest.fixture
def sample_parsed_info() -> dict:
    """Parsed purifier info matching extract_parsed_info output structure."""
    return {
        "connected": True,
        "sensor_info": {"pm_2_5": 15, "pm_10": 25, "co2": 450},
        "status_info": {
            "0001": 1,
            "0002": 1,
            "0003": 2,
            "0007": 2,
            "0008": 120,
            "0024": 0,
            "000A": 3,
        },
        "aq_grade": 1,
        "filter_info": {
            "pre-filter": {"filterRemain": 80, "replaceCycle": 112},
            "max2": {"filterRemain": 65},
        },
        "timer_info": None,
    }
