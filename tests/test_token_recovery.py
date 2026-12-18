"""Recovery from tokens Coway rejects before their stated expiry."""

import asyncio
import logging
from unittest.mock import AsyncMock, patch

import pytest

from pycoway import PurifierDevice
from pycoway.client import CowayClient
from pycoway.constants import ErrorMessages
from pycoway.devices.models import DeviceAttributes
from pycoway.exceptions import AuthError, CowayError, TokenRejected
from tests.fakes import (
    DEFAULT_PLACE,
    PLACES_URL,
    POLL_COMMAND_URL,
    POLL_CONTROL_URL,
    FakeResponse,
    FakeSession,
    FakeTokenProvider,
    add_account_routes,
    add_poll_routes,
)

EXPIRED = FakeResponse(status=401, json_data={"message": ErrorMessages.EXPIRED_TOKEN})
# Coway sometimes refuses a token with a 200 status and an error body.
REFUSED_WITH_200 = FakeResponse(json_data={"error": {"message": ErrorMessages.TOKEN_AUTH_ERROR}})
CONTROL_OK = FakeResponse(
    json_data={"data": {"controlStatus": {"0001": "1", "0002": "1"}, "netStatus": True}}
)
ATTR = DeviceAttributes(
    device_id="S1",
    model=None,
    model_code=None,
    code=None,
    name="Bedroom",
    product_name=None,
    place_id="p1",
)


class _Host:
    """A host-side token store: a provider plus the rejection callback.

    Being told about a rejected token makes the provider hand out
    ``renewed`` from then on, the way a real host forces a refresh.
    """

    def __init__(self, token: str = "acc-old", renewed: str = "acc-new") -> None:
        self.provider = FakeTokenProvider(token)
        self.renewed = renewed
        self.rejected: list[str] = []

    async def token_rejected(self, token: str) -> None:
        self.rejected.append(token)
        self.provider.token = self.renewed


def _client(session: FakeSession, host: _Host | None = None) -> CowayClient:
    """A logged-in client. The account routes are deliberately not
    registered, so a recovery that refetched the country code or the
    places would fail on an unexpected request."""
    host = host or _Host()
    client = CowayClient(
        host.provider, session=session, timezone="UTC", on_token_rejected=host.token_rejected
    )
    client.access_token = host.provider.token
    client.places = [DEFAULT_PLACE]
    return client


class TestPollRecovery:
    @pytest.mark.parametrize("refusal", [EXPIRED, REFUSED_WITH_200], ids=["401", "200-error"])
    async def test_rejected_token_is_renewed_and_the_poll_retried(
        self, fake_session, caplog, refusal
    ):
        add_poll_routes(fake_session)
        fake_session.add("get", POLL_CONTROL_URL, refusal, CONTROL_OK)
        host = _Host()
        client = _client(fake_session, host)

        with caplog.at_level(logging.WARNING, logger="pycoway"):
            data = await asyncio.wait_for(client.devices.refresh(), timeout=5)

        assert data.purifiers["S1"].is_on is True
        assert client.access_token == "acc-new"
        assert host.rejected == ["acc-old"]
        sent = [
            r["headers"]["authorization"] for r in fake_session.requests("get", POLL_CONTROL_URL)
        ]
        assert sent == ["Bearer acc-old", "Bearer acc-new"]
        assert "rejected the access token" in caplog.text

    async def test_token_rejected_again_after_renewal_is_not_auth_error(self, fake_session):
        add_poll_routes(fake_session)
        fake_session.add("get", POLL_CONTROL_URL, EXPIRED)
        host = _Host()
        client = _client(fake_session, host)

        with pytest.raises(CowayError, match="again right after it was renewed") as info:
            await asyncio.wait_for(client.devices.refresh(), timeout=5)

        # The provider still hands out tokens, so this must not ask the
        # caller to re-authenticate.
        assert not isinstance(info.value, AuthError)
        assert host.rejected == ["acc-old"]
        assert len(fake_session.requests("get", POLL_CONTROL_URL)) == 2

    async def test_recovery_without_a_callback_asks_the_provider_again(self, fake_session):
        add_poll_routes(fake_session)
        fake_session.add("get", POLL_CONTROL_URL, EXPIRED, CONTROL_OK)
        provider = FakeTokenProvider("acc-old")
        client = CowayClient(provider, session=fake_session, timezone="UTC")
        client.access_token = "acc-old"
        client.places = [DEFAULT_PLACE]

        data = await asyncio.wait_for(client.devices.refresh(), timeout=5)

        assert data.purifiers["S1"].is_on is True
        # Same token both times: nothing told the provider to renew it.
        sent = [
            r["headers"]["authorization"] for r in fake_session.requests("get", POLL_CONTROL_URL)
        ]
        assert sent == ["Bearer acc-old", "Bearer acc-old"]

    async def test_provider_failure_during_recovery_still_raises_auth_error(self):
        provider = AsyncMock(side_effect=AuthError("signed out"))
        client = CowayClient(provider, session=FakeSession())
        client.access_token = "acc-old"
        client._get_purifiers_data = AsyncMock(side_effect=TokenRejected("expired"))

        with pytest.raises(AuthError, match="signed out"):
            await client.devices.refresh()
        provider.assert_awaited_once_with()

    async def test_token_replaced_concurrently_skips_the_callback(self):
        provider = AsyncMock(return_value="acc-other")
        rejected = AsyncMock()
        client = CowayClient(provider, session=FakeSession(), on_token_rejected=rejected)
        client.access_token = "acc-old"

        async def rejected_then_ok():
            if client._get_purifiers_data.await_count == 1:
                client.access_token = "acc-new"  # another caller renewed it meanwhile
                exc = TokenRejected("expired")
                exc.token = "acc-old"  # the transport records the token it sent
                raise exc
            return "data"

        client._get_purifiers_data = AsyncMock(side_effect=rejected_then_ok)

        assert await client.devices.refresh() == "data"
        rejected.assert_not_awaited()
        provider.assert_not_awaited()
        assert client.access_token == "acc-new"

    async def test_rejection_without_a_known_token_skips_the_callback(self):
        provider = AsyncMock(return_value="acc-new")
        rejected = AsyncMock()
        client = CowayClient(provider, session=FakeSession(), on_token_rejected=rejected)
        operation = AsyncMock(side_effect=[TokenRejected("expired"), "data"])

        assert await client._with_token_recovery(operation) == "data"

        # The client never held a token, so there is nothing to report.
        rejected.assert_not_awaited()
        provider.assert_awaited_once_with()
        assert client.access_token == "acc-new"


class TestControlRecovery:
    @pytest.mark.parametrize(
        "refusal",
        [
            pytest.param(EXPIRED, id="401"),
            pytest.param(REFUSED_WITH_200, id="200-error"),
        ],
    )
    async def test_control_command_retries_with_the_renewed_token(self, fake_session, refusal):
        ok = FakeResponse(json_data={"code": "S1000", "message": "OK"})
        fake_session.add("post", POLL_COMMAND_URL, refusal, ok)
        host = _Host()
        client = _client(fake_session, host)

        await asyncio.wait_for(PurifierDevice(client, ATTR).set_power(True), timeout=5)

        sent = fake_session.requests("post", POLL_COMMAND_URL)
        assert [c["headers"]["authorization"] for c in sent] == [
            "Bearer acc-old",
            "Bearer acc-new",
        ]
        assert host.rejected == ["acc-old"]

    async def test_control_command_rejected_twice_raises(self, fake_session):
        fake_session.add("post", POLL_COMMAND_URL, EXPIRED)
        client = _client(fake_session)

        with pytest.raises(CowayError, match="again right after it was renewed") as info:
            await asyncio.wait_for(PurifierDevice(client, ATTR).set_power(True), timeout=5)

        assert not isinstance(info.value, AuthError)
        assert len(fake_session.requests("post", POLL_COMMAND_URL)) == 2

    async def test_prefilter_retries_with_the_renewed_token(self, fake_session):
        url = f"{PLACES_URL}/p1/devices/S1/control-param"
        ok = FakeResponse(json_data={"code": "S1000", "message": "OK"})
        fake_session.add("post", url, EXPIRED, ok)
        host = _Host()
        client = _client(fake_session, host)

        await asyncio.wait_for(PurifierDevice(client, ATTR).set_prefilter_cycle(3), timeout=5)

        sent = fake_session.requests("post", url)
        assert [c["headers"]["authorization"] for c in sent] == [
            "Bearer acc-old",
            "Bearer acc-new",
        ]
        assert host.rejected == ["acc-old"]

    async def test_invalid_prefilter_value_sends_nothing(self, fake_session):
        client = _client(fake_session)
        with pytest.raises(ValueError, match="pre-filter wash frequency"):
            await PurifierDevice(client, ATTR).set_prefilter_cycle(5)  # type: ignore[arg-type]
        assert fake_session.calls == []


class TestTimezone:
    async def test_configured_timezone_skips_detection(self, fake_session):
        add_account_routes(fake_session)
        client = CowayClient(FakeTokenProvider(), session=fake_session, timezone="Europe/London")
        with patch("pycoway.transport.http.get_timezone") as detect:
            await asyncio.wait_for(client.login(), timeout=5)

        detect.assert_not_called()
        (places_call,) = fake_session.requests("get", PLACES_URL)
        assert places_call["params"]["timezoneId"] == "Europe/London"

    async def test_detected_timezone_is_sent_when_not_configured(self, fake_session):
        add_account_routes(fake_session)
        client = CowayClient(FakeTokenProvider(), session=fake_session)
        with patch("pycoway.transport.http.get_timezone", return_value="Asia/Seoul"):
            assert client._timezone_id() == "Asia/Seoul"
            await asyncio.wait_for(client.login(), timeout=5)

        (places_call,) = fake_session.requests("get", PLACES_URL)
        assert places_call["params"]["timezoneId"] == "Asia/Seoul"


class TestLogsWithoutSecrets:
    async def test_login_poll_and_recovery_logs_never_contain_a_token(self, fake_session, caplog):
        add_account_routes(fake_session)
        add_poll_routes(fake_session)
        fake_session.add("get", POLL_CONTROL_URL, EXPIRED, CONTROL_OK)
        host = _Host("acc-old", "acc-new")
        client = CowayClient(
            host.provider,
            session=fake_session,
            timezone="UTC",
            on_token_rejected=host.token_rejected,
        )

        with caplog.at_level(logging.DEBUG, logger="pycoway"):
            await asyncio.wait_for(client.login(), timeout=5)
            await asyncio.wait_for(client.devices.refresh(), timeout=5)

        # The span really covered a login and a recovery.
        assert host.rejected == ["acc-old"]
        assert "rejected the access token" in caplog.text
        assert "acc-old" not in caplog.text
        assert "acc-new" not in caplog.text
