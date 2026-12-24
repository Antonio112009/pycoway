"""Tests for HTTP response handling."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientConnectionError, ClientPayloadError

from pycoway.constants import ErrorMessages
from pycoway.exceptions import (
    AuthError,
    CowayConnectionError,
    CowayError,
    ServerMaintenance,
    TokenRejected,
)
from pycoway.transport.http import CowayHttpClient, ResultCodeError
from tests.fakes import FakeResponse


def _mock_response(
    status: int = 200,
    json_data: dict | None = None,
    text_data: str = "",
    *,
    json_raises: Exception | None = None,
) -> MagicMock:
    """Create a mock ClientResponse."""
    resp = MagicMock()
    resp.status = status
    resp.text = AsyncMock(return_value=text_data)
    if json_raises:
        resp.json = AsyncMock(side_effect=json_raises)
    else:
        resp.json = AsyncMock(return_value=json_data or {})
    return resp


class TestResponse:
    async def test_success(self):
        resp = _mock_response(json_data={"result": "ok"})
        result = await CowayHttpClient._response(resp)
        assert result == {"result": "ok"}

    async def test_maintenance_raises(self):
        resp = _mock_response(json_data={"data": {"maintainInfos": []}})
        with pytest.raises(ServerMaintenance):
            await CowayHttpClient._response(resp)

    @pytest.mark.parametrize(
        "message",
        [ErrorMessages.TOKEN_AUTH_ERROR, ErrorMessages.EXPIRED_TOKEN, ErrorMessages.BAD_TOKEN],
    )
    async def test_error_key_token_rejected_with_200(self, message):
        resp = _mock_response(json_data={"error": {"message": message}})
        # A token problem that recovery can fix; still an AuthError subclass.
        with pytest.raises(TokenRejected) as info:
            await CowayHttpClient._response(resp)
        assert isinstance(info.value, AuthError)
        assert type(info.value) is TokenRejected

    async def test_error_key_generic(self):
        resp = _mock_response(json_data={"error": {"message": "some error"}})
        with pytest.raises(CowayError, match="some error"):
            await CowayHttpClient._response(resp)

    async def test_error_key_string_value(self):
        resp = _mock_response(json_data={"error": "plain string error"})
        with pytest.raises(CowayError, match="plain string error"):
            await CowayHttpClient._response(resp)

    async def test_non_200_bad_token(self):
        resp = _mock_response(
            status=401,
            json_data={"message": str(ErrorMessages.BAD_TOKEN)},
            text_data="Unauthorized",
        )
        with pytest.raises(AuthError):
            await CowayHttpClient._response(resp)

    async def test_non_200_expired_token(self):
        resp = _mock_response(
            status=401,
            json_data={"message": str(ErrorMessages.EXPIRED_TOKEN)},
            text_data="Unauthorized",
        )
        with pytest.raises(AuthError):
            await CowayHttpClient._response(resp)

    async def test_non_200_non_dict_json(self):
        resp = _mock_response(
            status=500,
            text_data="Server Error",
        )
        resp.json = AsyncMock(return_value=["unexpected", "list"])
        result = await CowayHttpClient._response(resp)
        assert result == {"error": ["unexpected", "list"]}

    async def test_non_200_json_error_key(self):
        resp = _mock_response(
            status=500,
            json_data={"error": "internal"},
            text_data="Server Error",
        )
        result = await CowayHttpClient._response(resp)
        assert "error" in result

    async def test_non_200_unparseable_json(self):
        resp = _mock_response(
            status=500,
            text_data="Bad Gateway",
            json_raises=ValueError("No JSON"),
        )
        with pytest.raises(CowayError, match="Could not return json"):
            await CowayHttpClient._response(resp)

    async def test_200_unparseable_json(self):
        resp = _mock_response(json_raises=ValueError("No JSON"))
        with pytest.raises(CowayError, match="Could not return json"):
            await CowayHttpClient._response(resp)

    async def test_200_non_dict_json_raises(self):
        resp = _mock_response()
        resp.json = AsyncMock(return_value=["not", "a", "dict"])
        with pytest.raises(CowayError, match="unexpected JSON"):
            await CowayHttpClient._response(resp)


class TestResultCode:
    @pytest.mark.parametrize("body", [{"code": "S1000", "data": {"a": 1}}, {"data": {"a": 1}}])
    async def test_success_code_or_no_code_passes(self, body):
        assert await CowayHttpClient._response(_mock_response(json_data=body)) == body

    @pytest.mark.parametrize("code", ["F1014", "E5000", "S1001", "", 0])
    async def test_other_code_raises_with_the_code(self, code):
        resp = _mock_response(json_data={"code": code, "message": "rejected", "data": None})
        with pytest.raises(ResultCodeError) as info:
            await CowayHttpClient._response(resp)
        assert info.value.code == code
        assert isinstance(info.value, CowayError)
        assert not isinstance(info.value, (AuthError, ServerMaintenance))
        assert f"code {code}" in str(info.value)

    async def test_maintenance_code_raises_server_maintenance(self):
        resp = _mock_response(json_data={"code": "M1000", "message": "maintenance"})
        with pytest.raises(ServerMaintenance):
            await CowayHttpClient._response(resp)

    async def test_code_on_an_http_error_is_an_error_answer(self):
        body = {"code": "F1016", "message": "Unauthenticated (not Allowed page)"}
        resp = _mock_response(status=401, json_data=body)
        assert await CowayHttpClient._response(resp) == {"error": body}

    async def test_message_does_not_echo_the_body(self):
        resp = _mock_response(json_data={"code": "E5000", "message": "secret detail"})
        with pytest.raises(ResultCodeError) as info:
            await CowayHttpClient._response(resp)
        assert "secret detail" not in str(info.value)


class TestHeaders:
    def _client(self) -> CowayHttpClient:
        client = CowayHttpClient.__new__(CowayHttpClient)
        client.access_token = "test-token-123"
        return client

    def test_auth_header(self):
        header = self._client()._build_auth_header()
        assert header["authorization"] == "Bearer test-token-123"
        assert header["Content-Type"] == "application/json"
        assert header["Accept"] == "*/*"
        assert "region" not in header
        assert not {name.lower() for name in header} & {"trcode", "profile"}

    def test_auth_header_extras(self):
        assert self._client()._build_auth_header(region="EUR")["region"] == "EUR"

    def test_control_header_has_region(self):
        assert self._client()._construct_control_header("EUR")["region"] == "EUR"
        assert self._client()._construct_control_header(None)["region"] == "NUS"

    def test_removed_header_and_request_helpers_are_gone(self):
        assert not [name for name in dir(CowayHttpClient) if "iot" in name.lower()]


class TestControlCommandResponse:
    async def test_success(self):
        resp = _mock_response(json_data={"result": "ok"})
        result = await CowayHttpClient._control_command_response(resp)
        assert result == {"result": "ok"}

    async def test_maintenance_raises(self):
        resp = _mock_response(json_data={"data": {"maintainInfos": []}})
        with pytest.raises(ServerMaintenance):
            await CowayHttpClient._control_command_response(resp)

    async def test_non_200_returns_text(self):
        resp = _mock_response(
            status=500,
            json_data={"detail": "error"},
            text_data="Server Error",
        )
        result = await CowayHttpClient._control_command_response(resp)
        assert result == "Server Error"

    async def test_unparseable_returns_text(self):
        resp = _mock_response(
            text_data="raw text",
            json_raises=ValueError("No JSON"),
        )
        result = await CowayHttpClient._control_command_response(resp)
        assert result == "raw text"

    async def test_non_dict_json_returns_text(self):
        resp = _mock_response(text_data="[1, 2]")
        resp.json = AsyncMock(return_value=[1, 2])
        result = await CowayHttpClient._control_command_response(resp)
        assert result == "[1, 2]"


class TestContextManager:
    async def test_session_created_lazily_and_closed(self):
        async with CowayHttpClient() as client:
            # No request made yet — the session must not exist.
            assert client._session is None
            session = client._ensure_session()
            assert client._session is session
            assert client._ensure_session() is session
        assert session.closed

    async def test_close_without_session_is_noop(self):
        async with CowayHttpClient() as client:
            pass
        assert client._session is None

    async def test_external_session_not_closed(self):
        from aiohttp import ClientSession

        session = ClientSession()
        try:
            async with CowayHttpClient(session=session) as client:
                assert client._owns_session is False
                assert client._ensure_session() is session
            # External session should NOT be closed
            assert not session.closed
        finally:
            await session.close()


class TestConnectionErrors:
    """aiohttp transport failures surface as CowayConnectionError (a CowayError)."""

    URL = "https://iocare.iotsvc.coway.com/api/v1/com/places"

    async def test_connection_failure_is_wrapped(self, fake_session):
        fake_session.add("get", self.URL, ClientConnectionError("boom"))
        client = CowayHttpClient(session=fake_session)

        with pytest.raises(CowayConnectionError, match=r"GET .*ClientConnectionError") as info:
            await client._get_endpoint(self.URL, {}, None)

        assert isinstance(info.value, CowayError)
        assert isinstance(info.value.__cause__, ClientConnectionError)

    async def test_timeout_is_wrapped(self, fake_session):
        fake_session.add("post", f"{self.URL}/token", TimeoutError())
        client = CowayHttpClient(session=fake_session)

        with pytest.raises(CowayConnectionError, match="TimeoutError"):
            async with client._request("post", f"{self.URL}/token"):
                pass

    async def test_body_read_failure_is_wrapped(self, fake_session):
        fake_session.add("get", self.URL, FakeResponse(read_error=ClientPayloadError("truncated")))
        client = CowayHttpClient(session=fake_session)

        with pytest.raises(CowayConnectionError, match="ClientPayloadError") as info:
            await client._get_endpoint(self.URL, {}, None)

        assert isinstance(info.value.__cause__, ClientPayloadError)

    async def test_api_errors_are_not_reclassified(self, fake_session):
        fake_session.add("get", self.URL, FakeResponse(json_data={"error": {"message": "nope"}}))
        client = CowayHttpClient(session=fake_session)

        with pytest.raises(CowayError, match="nope") as info:
            await client._get_endpoint(self.URL, {}, None)

        assert type(info.value) is CowayError

    async def test_request_passes_timeout_and_kwargs(self, fake_session):
        fake_session.add("get", self.URL, FakeResponse(json_data={"data": {}}))
        client = CowayHttpClient(session=fake_session, timeout=7)

        assert await client._get_endpoint(self.URL, {"x": "y"}, {"a": "b"}) == {"data": {}}

        (call,) = fake_session.requests("get", self.URL)
        assert call["timeout"].total == 7
        assert call["headers"] == {"x": "y"}
        assert call["params"] == {"a": "b"}


class TestNetworkGuard:
    async def test_real_requests_are_refused(self):
        """The suite's autouse guard is active: nothing leaves the machine."""
        async with CowayHttpClient() as client:
            with pytest.raises(AssertionError, match="tried a real"):
                await client._get_endpoint("http://127.0.0.1:1/x", {}, None)
