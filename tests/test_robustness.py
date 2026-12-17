"""Malformed payloads, token bookkeeping and session reuse."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from pycoway.client import CowayClient
from pycoway.constants import Endpoint, ErrorMessages
from pycoway.devices.models import DeviceAttributes
from pycoway.devices.parser import _decode_embedded_json, parse_purifier_html
from pycoway.exceptions import CowayError, NoPlaces, TokenRejected
from pycoway.transport.http import dict_rows, response_data
from tests.fakes import FakeResponse, FakeSession

ATTR = DeviceAttributes(
    device_id="S1",
    model=None,
    model_code=None,
    code=None,
    name="Bedroom",
    product_name=None,
    place_id="p1",
)


def _client(session: FakeSession | None = None) -> CowayClient:
    client = CowayClient("email@example.com", "password", session=session, timezone="UTC")
    client.access_token = "acc-old"
    client.refresh_token = "ref-old"
    client.token_expiration = datetime.now(UTC) + timedelta(hours=1)
    client.check_token = False
    return client


class TestResponseHelpers:
    @pytest.mark.parametrize("data", [None, [], "text", 3])
    def test_non_object_data_is_empty(self, data):
        assert response_data({"data": data}) == {}

    def test_object_data_is_returned(self):
        assert response_data({"data": {"a": 1}}) == {"a": 1}

    def test_dict_rows_keeps_objects_only(self):
        assert dict_rows([{"a": 1}, None, "x", {"b": 2}]) == [{"a": 1}, {"b": 2}]
        assert dict_rows(None) == []
        assert dict_rows({"a": 1}) == []


class TestNullData:
    """``"data": null`` must not escape as AttributeError or TypeError."""

    async def test_place_devices(self):
        client = _client()
        client._get_endpoint = AsyncMock(return_value={"data": None})
        assert await client._fetch_place_devices({"placeId": "p1"}, {}, {}) == []

    async def test_device_rows_that_are_not_objects_are_skipped(self):
        client = _client()
        content = [None, {"categoryName": "청정기", "deviceSerial": "S1"}]
        client._get_endpoint = AsyncMock(return_value={"data": {"content": content}})
        rows = await client._fetch_place_devices({"placeId": "p1"}, {}, {})
        assert [row["deviceSerial"] for row in rows] == ["S1"]

    async def test_iot_control_and_air(self):
        client = _client()
        client._get_iot_endpoint = AsyncMock(return_value={"data": None})
        assert await client._get_iot_device_control(ATTR) == {}
        assert await client._get_iot_air_home(ATTR) == {}

    async def test_iot_user_devices(self):
        client = _client()
        client._get_iot_endpoint = AsyncMock(return_value={"data": {"deviceInfos": None}})
        assert await client._get_iot_user_devices() == []

    @pytest.mark.parametrize("payload", [{"data": None}, {"data": {"memberInfo": None}}])
    async def test_country_code(self, payload):
        client = _client()
        client._get_endpoint = AsyncMock(return_value=payload)
        with pytest.raises(CowayError, match="country code"):
            await client._get_country_code()

    async def test_places(self):
        client = _client()
        client._get_endpoint = AsyncMock(return_value={"data": None})
        with pytest.raises(NoPlaces):
            await client._get_places()

    async def test_maintenance_notice_list(self):
        client = _client()
        client._get_endpoint = AsyncMock(return_value={"data": None})
        await client.async_server_maintenance_notice()
        assert client.server_maintenance is None

    def test_embedded_json_array_is_empty(self):
        assert _decode_embedded_json("[1, 2]") == {}
        html = '<script>var x = "sensorInfo"; [{"children": []}]</script>'
        assert parse_purifier_html(html, "Bedroom") is None


class TestTokenBookkeeping:
    async def test_rejection_records_the_sent_token(self):
        session = FakeSession()
        url = f"{Endpoint.IOT_BASE_URI}/x"
        expired = FakeResponse(status=401, json_data={"message": ErrorMessages.EXPIRED_TOKEN})
        session.add("get", url, expired)
        client = _client(session)

        with pytest.raises(TokenRejected) as info:
            await client._get_iot_endpoint(url)
        assert info.value.token == "acc-old"

    async def test_token_refreshed_inside_operation_still_logs_in(self):
        client = _client()

        async def refresh_then_reject():
            if operation.await_count == 1:
                client.access_token = "acc-new"  # _check_token refreshed it
                exc = TokenRejected("expired")
                exc.token = "acc-new"
                raise exc
            return "data"

        operation = AsyncMock(side_effect=refresh_then_reject)
        client._do_login = AsyncMock()

        assert await client._with_token_recovery(operation) == "data"
        client._do_login.assert_awaited_once()

    async def test_provider_hears_about_rejected_token(self):
        tokens = iter(["tok-1", "tok-2"])
        provider = AsyncMock(side_effect=lambda: next(tokens))
        rejected = AsyncMock()
        client = CowayClient.from_token_provider(provider, on_token_rejected=rejected)
        client.access_token = "tok-1"

        async def reject_once():
            if operation.await_count == 1:
                exc = TokenRejected("expired")
                exc.token = "tok-1"
                raise exc
            return "data"

        operation = AsyncMock(side_effect=reject_once)
        client._do_login = AsyncMock()

        assert await client._with_token_recovery(operation) == "data"
        rejected.assert_awaited_once_with("tok-1")
        client._do_login.assert_awaited_once()

    async def test_rejected_place_fetch_is_left_to_recovery(self):
        client = _client()
        client.places = [{"placeId": "p1", "deviceCnt": 1}]
        client._create_endpoint_header = AsyncMock(return_value={})
        client._fetch_place_devices = AsyncMock(side_effect=TokenRejected("expired"))
        client.login = AsyncMock()

        with pytest.raises(TokenRejected):
            await client._get_purifiers()
        client.login.assert_not_awaited()


class TestSessionReuse:
    async def test_owned_session_reopens_after_close(self):
        client = CowayClient("email@example.com", "password")
        first = client._ensure_session()
        await client.close()
        assert first.closed
        second = client._ensure_session()
        assert second is not first and not second.closed
        await client.close()

    async def test_shared_session_is_left_alone(self):
        session = FakeSession()
        client = CowayClient("email@example.com", "password", session=session)
        await client.close()
        assert client._ensure_session() is session
