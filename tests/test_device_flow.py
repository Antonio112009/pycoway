"""Coway ID device flow: sign-in, polling, refresh, rotation and revocation."""

import asyncio
import base64
import json
import logging
import time

import pytest
from aiohttp import ClientConnectionError

from pycoway import (
    AuthError,
    AuthorizationDenied,
    AuthorizationExpired,
    CowayClient,
    CowayConnectionError,
    CowayDeviceFlow,
    DeviceAuthorization,
    DeviceFlowAuth,
    DeviceFlowError,
    DeviceFlowTokens,
    RateLimited,
    SessionExpired,
    TokenRejected,
)
from pycoway.account import device_flow
from pycoway.constants import Endpoint, ErrorMessages
from tests.fakes import DEFAULT_PLACE, PLACES_URL, USER_INFO_URL, FakeResponse, FakeSession
from tests.test_auth_flow import TestPollRacingControlCommand

CLIENT_ID = "test-client-id"
DEVICE_AUTH_URL = "https://id.example.test/oidc/device_authorization"
TOKEN_URL = "https://id.example.test/oidc/token"
REVOKE_URL = "https://id.example.test/oidc/token/revoke"
DISCOVERY = {
    "grant_types_supported": ["refresh_token", device_flow.DEVICE_GRANT],
    "device_authorization_endpoint": DEVICE_AUTH_URL,
    "token_endpoint": TOKEN_URL,
    "revocation_endpoint": REVOKE_URL,
}
GRANT = {
    "device_code": "dev-code-1",
    "user_code": "WXYZ-1234",
    "verification_uri": "https://id.example.test/device",
    "verification_uri_complete": "https://id.example.test/device?user_code=WXYZ-1234",
    "expires_in": 600,
    "interval": 5,
}
AUTHORIZATION = DeviceAuthorization(
    device_code="dev-code-1",
    user_code="WXYZ-1234",
    verification_uri="https://id.example.test/device",
    verification_uri_complete=None,
    expires_in=600,
    interval=5,
)


def _jwt(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


def _token_body(access: str = "acc-1", refresh: str | None = "ref-1", **extra) -> dict:
    body = {"access_token": access, "token_type": "Bearer", "expires_in": 3600, **extra}
    if refresh is not None:
        body["refresh_token"] = refresh
        body.setdefault("refresh_expires_in", 604800)
    return body


def _oauth_error(code: str, status: int = 400) -> FakeResponse:
    return FakeResponse(status=status, json_data={"error": code})


def _rate_limited() -> FakeResponse:
    response = FakeResponse(status=429, text="slow")
    response.headers = {"Retry-After": "30"}
    return response


def _flow(session: FakeSession, **kwargs) -> CowayDeviceFlow:
    session.add("get", device_flow.DISCOVERY_URL, FakeResponse(json_data=DISCOVERY))
    return CowayDeviceFlow(CLIENT_ID, session=session, **kwargs)


def _tokens(access: str = "acc-old", refresh: str = "ref-old", valid_for: float = 3600):
    return DeviceFlowTokens(
        access_token=access,
        refresh_token=refresh,
        expires_at=time.time() + valid_for,
        refresh_expires_at=time.time() + 604800,
        id_token=_jwt({"sub": "account-1"}),
    )


class _Sleeper:
    """Records the requested delays instead of waiting."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


class TestConstructor:
    @pytest.mark.parametrize("client_id", ["", "   "])
    def test_client_id_is_required(self, client_id):
        with pytest.raises(ValueError, match="client_id"):
            CowayDeviceFlow(client_id)

    @pytest.mark.parametrize("device_id", ["", "has space", "x" * 129, "semi;colon"])
    def test_bad_device_id(self, device_id):
        with pytest.raises(ValueError, match="device_id"):
            CowayDeviceFlow(CLIENT_ID, device_id=device_id)

    @pytest.mark.parametrize("device_name", ["", "n" * 65])
    def test_bad_device_name(self, device_name):
        with pytest.raises(ValueError, match="device_name"):
            CowayDeviceFlow(CLIENT_ID, device_name=device_name)

    def test_accepts_uuid_and_name(self):
        flow = CowayDeviceFlow(
            CLIENT_ID,
            device_id="2f1c0f0e-6d0b-4c53-9c0e-0a8a3c1d9b11",
            device_name="Home Assistant Coway",
        )
        assert flow.device_name == "Home Assistant Coway"


class TestDiscovery:
    async def test_device_flow_must_be_offered(self, fake_session):
        fake_session.add(
            "get",
            device_flow.DISCOVERY_URL,
            FakeResponse(json_data={**DISCOVERY, "grant_types_supported": ["refresh_token"]}),
        )
        flow = CowayDeviceFlow(CLIENT_ID, session=fake_session)
        with pytest.raises(DeviceFlowError, match="does not offer"):
            await flow.request_authorization()

    async def test_plain_http_endpoint_is_refused(self, fake_session):
        fake_session.add(
            "get",
            device_flow.DISCOVERY_URL,
            FakeResponse(json_data={**DISCOVERY, "token_endpoint": "http://id.example.test/t"}),
        )
        flow = CowayDeviceFlow(CLIENT_ID, session=fake_session)
        with pytest.raises(DeviceFlowError, match="token_endpoint"):
            await flow.request_authorization()

    async def test_document_is_fetched_once(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", DEVICE_AUTH_URL, FakeResponse(json_data=GRANT))
        await flow.request_authorization()
        await flow.request_authorization()
        assert len(fake_session.requests("get", device_flow.DISCOVERY_URL)) == 1

    async def test_server_error_is_a_connection_error(self, fake_session):
        fake_session.add("get", device_flow.DISCOVERY_URL, FakeResponse(status=503, text="down"))
        flow = CowayDeviceFlow(CLIENT_ID, session=fake_session)
        with pytest.raises(CowayConnectionError):
            await flow.request_authorization()


class TestRequestAuthorization:
    async def test_returns_code_and_links(self, fake_session):
        flow = _flow(fake_session, device_id="install-1", device_name="Home Assistant Coway")
        fake_session.add("post", DEVICE_AUTH_URL, FakeResponse(json_data=GRANT))

        authorization = await flow.request_authorization()

        assert authorization.user_code == "WXYZ-1234"
        assert authorization.verification_uri_complete.endswith("user_code=WXYZ-1234")
        assert (authorization.expires_in, authorization.interval) == (600, 5)
        assert fake_session.requests("post", DEVICE_AUTH_URL)[0]["data"] == {
            "client_id": CLIENT_ID,
            "scope": "openid offline_access device",
            "device_id": "install-1",
            "device_name": "Home Assistant Coway",
        }

    async def test_optional_fields_are_left_out(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", DEVICE_AUTH_URL, FakeResponse(json_data=GRANT))
        await flow.request_authorization()
        assert fake_session.requests("post", DEVICE_AUTH_URL)[0]["data"] == {
            "client_id": CLIENT_ID,
            "scope": "openid offline_access device",
        }

    async def test_defaults_when_timing_is_missing(self, fake_session):
        flow = _flow(fake_session)
        grant = {k: v for k, v in GRANT.items() if k not in ("expires_in", "interval")}
        fake_session.add("post", DEVICE_AUTH_URL, FakeResponse(json_data=grant))
        authorization = await flow.request_authorization()
        assert (authorization.expires_in, authorization.interval) == (600, 5)

    async def test_unknown_client(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", DEVICE_AUTH_URL, _oauth_error("invalid_client", 401))
        with pytest.raises(DeviceFlowError) as err:
            await flow.request_authorization()
        assert err.value.error == "invalid_client"
        assert not isinstance(err.value, AuthError)

    async def test_incomplete_answer(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", DEVICE_AUTH_URL, FakeResponse(json_data={"user_code": "A"}))
        with pytest.raises(DeviceFlowError, match="incomplete"):
            await flow.request_authorization()

    def test_device_code_is_not_in_repr(self):
        assert "dev-code-1" not in repr(AUTHORIZATION)


class TestWaitForTokens:
    async def test_pending_then_approved(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add(
            "post",
            TOKEN_URL,
            _oauth_error("authorization_pending"),
            _oauth_error("authorization_pending"),
            FakeResponse(json_data=_token_body(id_token=_jwt({"sub": "account-1"}))),
        )
        sleeper = _Sleeper()

        tokens = await flow.wait_for_tokens(AUTHORIZATION, sleep=sleeper)

        assert (tokens.access_token, tokens.refresh_token) == ("acc-1", "ref-1")
        assert tokens.subject == "account-1"
        assert tokens.expires_at == pytest.approx(time.time() + 3600, abs=5)
        assert tokens.refresh_expires_at == pytest.approx(time.time() + 604800, abs=5)
        assert sleeper.delays == [5, 5, 5]
        assert fake_session.requests("post", TOKEN_URL)[0]["data"] == {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": "dev-code-1",
            "client_id": CLIENT_ID,
        }

    async def test_slow_down_adds_five_seconds(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add(
            "post",
            TOKEN_URL,
            _oauth_error("slow_down"),
            _oauth_error("slow_down"),
            FakeResponse(json_data=_token_body()),
        )
        sleeper = _Sleeper()
        await flow.wait_for_tokens(AUTHORIZATION, sleep=sleeper)
        assert sleeper.delays == [5, 10, 15]

    async def test_declined(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _oauth_error("access_denied"))
        with pytest.raises(AuthorizationDenied):
            await flow.wait_for_tokens(AUTHORIZATION, sleep=_Sleeper())

    async def test_code_expired_on_the_server(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _oauth_error("expired_token"))
        with pytest.raises(AuthorizationExpired):
            await flow.wait_for_tokens(AUTHORIZATION, sleep=_Sleeper())

    async def test_gives_up_when_the_code_lifetime_is_over(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _oauth_error("authorization_pending"))
        short = DeviceAuthorization("dev-code-1", "A", "https://x.test", None, 3, 5)
        with pytest.raises(AuthorizationExpired):
            await flow.wait_for_tokens(short, sleep=_Sleeper())
        assert fake_session.requests("post", TOKEN_URL) == []

    async def test_other_errors_stop_the_wait(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _oauth_error("invalid_grant"))
        with pytest.raises(DeviceFlowError) as err:
            await flow.wait_for_tokens(AUTHORIZATION, sleep=_Sleeper())
        assert err.value.error == "invalid_grant"
        # A sign-in that never completed is not an expired session.
        assert not isinstance(err.value, AuthError)

    async def test_network_failure_keeps_polling(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add(
            "post",
            TOKEN_URL,
            ClientConnectionError("boom"),
            FakeResponse(status=502, text="bad gateway"),
            FakeResponse(json_data=_token_body()),
        )
        tokens = await flow.wait_for_tokens(AUTHORIZATION, sleep=_Sleeper())
        assert tokens.access_token == "acc-1"

    async def test_rate_limit_slows_polling_down(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _rate_limited(), FakeResponse(json_data=_token_body()))
        sleeper = _Sleeper()
        tokens = await flow.wait_for_tokens(AUTHORIZATION, sleep=sleeper)
        assert tokens.access_token == "acc-1"
        assert sleeper.delays == [5, 10]

    async def test_cancellation_stops_the_wait(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _oauth_error("authorization_pending"))
        task = asyncio.create_task(flow.wait_for_tokens(AUTHORIZATION, sleep=asyncio.sleep))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def test_missing_refresh_token_is_an_error(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body(refresh=None)))
        with pytest.raises(DeviceFlowError, match="refresh token"):
            await flow.wait_for_tokens(AUTHORIZATION, sleep=_Sleeper())


class TestRefresh:
    async def test_rotated_refresh_token_is_kept(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", "ref-2")))
        old = _tokens()

        new = await flow.refresh(old)

        assert (new.access_token, new.refresh_token) == ("acc-2", "ref-2")
        assert new.id_token == old.id_token
        assert fake_session.requests("post", TOKEN_URL)[0]["data"] == {
            "grant_type": "refresh_token",
            "refresh_token": "ref-old",
            "client_id": CLIENT_ID,
        }

    async def test_answer_without_refresh_token_keeps_the_old_one(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add(
            "post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", refresh=None))
        )
        old = _tokens()
        new = await flow.refresh(old)
        assert new.refresh_token == "ref-old"
        assert new.refresh_expires_at == old.refresh_expires_at

    async def test_invalid_grant_means_sign_in_again(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _oauth_error("invalid_grant"))
        with pytest.raises(SessionExpired) as err:
            await flow.refresh(_tokens())
        assert isinstance(err.value, AuthError)
        # TokenRejected would be retried by the client instead of surfacing.
        assert not isinstance(err.value, TokenRejected)

    @pytest.mark.parametrize("code", ["invalid_client", "invalid_request", "invalid_scope"])
    async def test_other_oauth_errors_do_not_end_the_session(self, fake_session, code):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _oauth_error(code))
        with pytest.raises(DeviceFlowError) as err:
            await flow.refresh(_tokens())
        assert err.value.error == code
        assert not isinstance(err.value, AuthError)

    async def test_server_error_does_not_end_the_session(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, FakeResponse(status=503, text="maintenance"))
        with pytest.raises(CowayConnectionError):
            await flow.refresh(_tokens())

    async def test_rate_limit_does_not_end_the_session(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", TOKEN_URL, _rate_limited())
        with pytest.raises(RateLimited):
            await flow.refresh(_tokens())

    async def test_tokens_stay_out_of_error_messages(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add(
            "post",
            TOKEN_URL,
            FakeResponse(
                status=400,
                json_data={"error": "invalid_client", "error_description": "Unknown client"},
            ),
        )
        with pytest.raises(DeviceFlowError) as err:
            await flow.refresh(_tokens())
        assert "Unknown client" in str(err.value)
        assert "ref-old" not in str(err.value)


class TestRevoke:
    async def test_revokes_the_refresh_token(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", REVOKE_URL, FakeResponse(text="ok", content_type="text/plain"))
        assert await flow.revoke(_tokens()) is True
        assert fake_session.requests("post", REVOKE_URL)[0]["data"] == {
            "token": "ref-old",
            "token_type_hint": "refresh_token",
            "client_id": CLIENT_ID,
        }

    async def test_never_raises(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", REVOKE_URL, ClientConnectionError("boom"))
        assert await flow.revoke(_tokens()) is False

    async def test_rejected_revocation(self, fake_session):
        flow = _flow(fake_session)
        fake_session.add("post", REVOKE_URL, _oauth_error("invalid_client"))
        assert await flow.revoke(_tokens()) is False

    async def test_no_revocation_endpoint(self, fake_session):
        document = {k: v for k, v in DISCOVERY.items() if k != "revocation_endpoint"}
        fake_session.add("get", device_flow.DISCOVERY_URL, FakeResponse(json_data=document))
        flow = CowayDeviceFlow(CLIENT_ID, session=fake_session)
        assert await flow.revoke(_tokens()) is False

    async def test_discovery_failure_is_swallowed(self, fake_session):
        fake_session.add("get", device_flow.DISCOVERY_URL, ClientConnectionError("boom"))
        flow = CowayDeviceFlow(CLIENT_ID, session=fake_session)
        assert await flow.revoke(_tokens()) is False


class TestTokens:
    def test_round_trip(self):
        tokens = _tokens()
        assert DeviceFlowTokens.from_dict(tokens.as_dict()) == tokens

    def test_secrets_are_not_in_repr(self):
        text = repr(_tokens("acc-secret", "ref-secret"))
        assert "acc-secret" not in text
        assert "ref-secret" not in text
        assert "header." not in text

    def test_refresh_token_alone_is_enough(self):
        tokens = DeviceFlowTokens.from_dict({"refresh_token": "ref-1"})
        assert tokens.access_token == ""
        assert tokens.expires_at == 0.0
        assert tokens.subject is None

    @pytest.mark.parametrize("data", [{}, {"refresh_token": ""}, {"refresh_token": 5}])
    def test_refresh_token_is_required(self, data):
        with pytest.raises(ValueError, match="refresh token"):
            DeviceFlowTokens.from_dict(data)

    @pytest.mark.parametrize("id_token", [None, "", "garbage", "a.b.c", "a.!!!.c"])
    def test_unreadable_id_token_has_no_subject(self, id_token):
        tokens = DeviceFlowTokens("a", "r", 0.0, None, id_token)
        assert tokens.subject is None


class TestDeviceFlowAuth:
    async def test_valid_token_is_returned_without_a_request(self, fake_session):
        auth = DeviceFlowAuth(_flow(fake_session), _tokens())
        assert await auth() == "acc-old"
        assert fake_session.calls == []
        assert auth.subject == "account-1"

    async def test_refreshes_inside_the_margin_and_saves_first(self, fake_session):
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", "ref-2")))
        saved: list[DeviceFlowTokens] = []

        async def save(tokens: DeviceFlowTokens) -> None:
            saved.append(tokens)

        auth = DeviceFlowAuth(_flow(fake_session), _tokens(valid_for=60), on_tokens_updated=save)

        assert await auth() == "acc-2"
        assert [t.refresh_token for t in saved] == ["ref-2"]
        assert auth.tokens.refresh_token == "ref-2"

    async def test_restored_state_without_access_token_refreshes(self, fake_session):
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", "ref-2")))
        restored = DeviceFlowTokens.from_dict({"refresh_token": "ref-old"})
        auth = DeviceFlowAuth(_flow(fake_session), restored)
        assert await auth() == "acc-2"

    async def test_concurrent_callers_share_one_refresh(self, fake_session):
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", "ref-2")))
        auth = DeviceFlowAuth(_flow(fake_session), _tokens(valid_for=10))

        results = await asyncio.gather(*(auth() for _ in range(5)))

        assert results == ["acc-2"] * 5
        assert len(fake_session.requests("post", TOKEN_URL)) == 1

    async def test_network_failure_falls_back_to_a_still_valid_token(self, fake_session):
        fake_session.add("post", TOKEN_URL, ClientConnectionError("boom"))
        auth = DeviceFlowAuth(_flow(fake_session), _tokens(valid_for=120))
        assert await auth() == "acc-old"

    async def test_rate_limit_falls_back_to_a_still_valid_token(self, fake_session):
        fake_session.add("post", TOKEN_URL, _rate_limited())
        auth = DeviceFlowAuth(_flow(fake_session), _tokens(valid_for=120))
        assert await auth() == "acc-old"

    async def test_network_failure_with_an_expired_token_raises(self, fake_session):
        fake_session.add("post", TOKEN_URL, ClientConnectionError("boom"))
        auth = DeviceFlowAuth(_flow(fake_session), _tokens(valid_for=-5))
        with pytest.raises(CowayConnectionError):
            await auth()

    async def test_session_expired_is_not_masked_by_the_fallback(self, fake_session):
        fake_session.add("post", TOKEN_URL, _oauth_error("invalid_grant"))
        auth = DeviceFlowAuth(_flow(fake_session), _tokens(valid_for=120))
        with pytest.raises(SessionExpired):
            await auth()

    async def test_rejected_token_forces_a_refresh(self, fake_session):
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", "ref-2")))
        auth = DeviceFlowAuth(_flow(fake_session), _tokens())
        await auth.token_rejected("acc-old")
        assert await auth() == "acc-2"

    async def test_rejection_of_an_already_replaced_token_is_ignored(self, fake_session):
        auth = DeviceFlowAuth(_flow(fake_session), _tokens())
        await auth.token_rejected("acc-even-older")
        assert fake_session.calls == []

    async def test_forced_refresh(self, fake_session):
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", "ref-2")))
        auth = DeviceFlowAuth(_flow(fake_session), _tokens())
        assert (await auth.refresh()).access_token == "acc-2"

    async def test_revoke_uses_the_current_refresh_token(self, fake_session):
        fake_session.add("post", REVOKE_URL, FakeResponse(text="", content_type="text/plain"))
        auth = DeviceFlowAuth(_flow(fake_session), _tokens())
        assert await auth.revoke() is True
        assert fake_session.requests("post", REVOKE_URL)[0]["data"]["token"] == "ref-old"


class TestClient:
    def _account_routes(self, session: FakeSession) -> None:
        session.add(
            "get",
            USER_INFO_URL,
            FakeResponse(json_data={"data": {"memberInfo": {"countryCode": "GB"}}}),
        )
        session.add(
            "get", PLACES_URL, FakeResponse(json_data={"data": {"content": [DEFAULT_PLACE]}})
        )

    async def test_login_uses_the_device_flow_token(self, fake_session):
        self._account_routes(fake_session)
        auth = DeviceFlowAuth(_flow(fake_session), _tokens())
        client = CowayClient.from_device_flow(auth, session=fake_session, timezone="UTC")

        await client.login()

        assert client.places == [DEFAULT_PLACE]
        headers = fake_session.requests("get", USER_INFO_URL)[0]["headers"]
        assert headers["authorization"] == "Bearer acc-old"

    @pytest.mark.parametrize(
        "message", [ErrorMessages.TOKEN_AUTH_ERROR, ErrorMessages.EXPIRED_TOKEN]
    )
    async def test_refused_token_is_refreshed_and_the_request_retried(
        self, fake_session, message, caplog
    ):
        self._account_routes(fake_session)
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", "ref-2")))
        url = f"{Endpoint.IOT_BASE_URI}{Endpoint.IOT_USER_DEVICES}"
        fake_session.add(
            "get",
            url,
            FakeResponse(status=401, json_data={"code": "F1016", "message": message}),
            FakeResponse(json_data={"code": "S1000", "data": {"deviceInfos": []}}),
        )
        auth = DeviceFlowAuth(_flow(fake_session), _tokens())
        client = CowayClient.from_device_flow(auth, session=fake_session, timezone="UTC")

        async def call():
            await client._check_token()
            return await client._get_iot_endpoint(url)

        with caplog.at_level(logging.WARNING):
            response = await client._with_token_recovery(call)

        assert response["data"] == {"deviceInfos": []}
        sent = [r["headers"]["authorization"] for r in fake_session.requests("get", url)]
        assert sent == ["Bearer acc-old", "Bearer acc-2"]
        assert auth.tokens.refresh_token == "ref-2"

    async def test_forbidden_path_is_not_treated_as_a_bad_token(self, fake_session):
        url = f"{Endpoint.BASE_URI}/com/forbidden"
        fake_session.add(
            "get",
            url,
            FakeResponse(
                status=401,
                json_data={"code": "F1016", "message": "Unauthenticated (not Allowed page)"},
            ),
        )
        auth = DeviceFlowAuth(_flow(fake_session), _tokens())
        client = CowayClient.from_device_flow(auth, session=fake_session, timezone="UTC")
        client.access_token = "acc-old"

        response = await client._get_endpoint(url, client._build_auth_header(), None)

        assert "error" in response
        assert fake_session.requests("post", TOKEN_URL) == []

    async def test_expired_session_surfaces_as_auth_error(self, fake_session):
        fake_session.add("post", TOKEN_URL, _oauth_error("invalid_grant"))
        auth = DeviceFlowAuth(_flow(fake_session), _tokens(valid_for=-1))
        client = CowayClient.from_device_flow(auth, session=fake_session, timezone="UTC")
        with pytest.raises(SessionExpired):
            await client.login()


class TestPollThroughDevices:
    """The call Home Assistant makes on every update: ``client.devices.refresh()``."""

    CONTROL_URL = f"{Endpoint.IOT_BASE_URI}{Endpoint.IOT_DEVICE_CONTROL}/S1/control"

    def _client(self, session: FakeSession, tokens: DeviceFlowTokens) -> tuple:
        TestPollRacingControlCommand()._add_poll_routes(session)
        session.add(
            "get",
            USER_INFO_URL,
            FakeResponse(json_data={"data": {"memberInfo": {"countryCode": "GB"}}}),
        )
        session.add(
            "get", PLACES_URL, FakeResponse(json_data={"data": {"content": [DEFAULT_PLACE]}})
        )
        session.add(
            "get",
            f"{Endpoint.BASE_URI}{Endpoint.PLACES}/p1/devices/S1/supplies",
            FakeResponse(json_data={"data": {"suppliesList": []}}),
        )
        auth = DeviceFlowAuth(_flow(session), tokens)
        return auth, CowayClient.from_device_flow(auth, session=session, timezone="UTC")

    async def test_refused_token_is_refreshed_once_and_the_poll_succeeds(self, fake_session):
        auth, client = self._client(fake_session, _tokens())
        fake_session.add("post", TOKEN_URL, FakeResponse(json_data=_token_body("acc-2", "ref-2")))
        fake_session.add(
            "get",
            self.CONTROL_URL,
            FakeResponse(
                status=401,
                json_data={"code": "F1016", "message": ErrorMessages.TOKEN_AUTH_ERROR},
            ),
            FakeResponse(
                json_data={"data": {"controlStatus": {"0001": "1", "0002": "1"}, "netStatus": True}}
            ),
        )

        snapshot = await client.devices.refresh()

        assert list(snapshot.purifiers) == ["S1"]
        assert snapshot.purifiers["S1"].is_on is True
        assert len(fake_session.requests("post", TOKEN_URL)) == 1
        assert auth.tokens.refresh_token == "ref-2"
        sent = [
            r["headers"]["authorization"] for r in fake_session.requests("get", self.CONTROL_URL)
        ]
        assert sent == ["Bearer acc-old", "Bearer acc-2"]
        # The page with firmware and lux is never requested with this sign-in.
        assert not [url for _, url, _ in fake_session.calls if "/product/" in url]

    async def test_ended_session_surfaces_from_the_poll(self, fake_session):
        _, client = self._client(fake_session, _tokens(valid_for=-1))
        fake_session.add("post", TOKEN_URL, _oauth_error("invalid_grant"))
        with pytest.raises(SessionExpired):
            await client.devices.refresh()

    async def test_session_ending_mid_poll_is_not_a_failed_device(self, fake_session):
        _, client = self._client(fake_session, _tokens())
        await client.login()
        fake_session.add("post", TOKEN_URL, _oauth_error("invalid_grant"))
        fake_session.add(
            "get",
            self.CONTROL_URL,
            FakeResponse(
                status=401,
                json_data={"code": "F1016", "message": ErrorMessages.TOKEN_AUTH_ERROR},
            ),
        )
        with pytest.raises(SessionExpired):
            await client.devices.refresh()
