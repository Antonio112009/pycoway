"""Malformed payloads, token bookkeeping and session reuse."""

from unittest.mock import AsyncMock

import pytest

from pycoway.client import CowayClient
from pycoway.constants import Endpoint, ErrorMessages
from pycoway.devices.models import DeviceAttributes
from pycoway.exceptions import CowayError, NoPlaces, TokenRejected
from pycoway.transport.http import dict_rows, response_data
from tests.fakes import FakeResponse, FakeSession, FakeTokenProvider

ATTR = DeviceAttributes(
    device_id="S1",
    model=None,
    model_code=None,
    code=None,
    name="Bedroom",
    place_id="p1",
)


def _client(session: FakeSession | None = None) -> CowayClient:
    client = CowayClient(FakeTokenProvider("acc-old"), session=session, timezone="UTC")
    client.access_token = "acc-old"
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

    async def test_device_reads(self):
        client = _client()
        client._get_endpoint = AsyncMock(return_value={"data": None})
        assert await client._get_status(ATTR) == {}
        assert await client._get_air_quality(ATTR) == {}
        assert await client._get_timer(ATTR) == {}
        assert await client._get_connection(ATTR) is None

    @pytest.mark.parametrize("flag", ["true", 1, 0, None, {}])
    async def test_connection_flag_that_is_not_a_boolean_is_unknown(self, flag):
        client = _client()
        client._get_endpoint = AsyncMock(return_value={"data": {"isConnection": flag}})
        assert await client._get_connection(ATTR) is None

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


class TestTokenBookkeeping:
    async def test_rejection_records_the_sent_token(self):
        session = FakeSession()
        url = f"{Endpoint.BASE_URI}/x"
        expired = FakeResponse(status=401, json_data={"message": ErrorMessages.EXPIRED_TOKEN})
        session.add("get", url, expired)
        client = _client(session)

        with pytest.raises(TokenRejected) as info:
            await client._get_endpoint(url, client._build_auth_header(), None)
        assert info.value.token == "acc-old"

    async def test_token_refreshed_inside_operation_is_still_renewed(self):
        provider = AsyncMock(return_value="acc-newer")
        rejected = AsyncMock()
        client = CowayClient(provider, on_token_rejected=rejected)
        client.access_token = "acc-old"

        async def refresh_then_reject():
            if operation.await_count == 1:
                client.access_token = "acc-new"  # _check_token refreshed it
                exc = TokenRejected("expired")
                exc.token = "acc-new"
                raise exc
            return "data"

        operation = AsyncMock(side_effect=refresh_then_reject)

        assert await client._with_token_recovery(operation) == "data"
        # The rejected token is the one the request carried, not the one
        # the client held when the operation started.
        rejected.assert_awaited_once_with("acc-new")
        provider.assert_awaited_once_with()
        assert client.access_token == "acc-newer"

    async def test_provider_hears_about_rejected_token(self):
        provider = AsyncMock(return_value="tok-2")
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
        order = AsyncMock()
        order.attach_mock(rejected, "rejected")
        order.attach_mock(provider, "provider")

        assert await client._with_token_recovery(operation) == "data"
        rejected.assert_awaited_once_with("tok-1")
        # The host is told first, then asked for a token, exactly once.
        assert [call[0] for call in order.mock_calls] == ["rejected", "provider"]
        assert client.access_token == "tok-2"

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
        client = CowayClient(FakeTokenProvider())
        first = client._ensure_session()
        await client.close()
        assert first.closed
        second = client._ensure_session()
        assert second is not first and not second.closed
        await client.close()

    async def test_shared_session_is_left_alone(self):
        session = FakeSession()
        client = CowayClient(FakeTokenProvider(), session=session)
        await client.close()
        assert client._ensure_session() is session
