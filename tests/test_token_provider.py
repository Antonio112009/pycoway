"""Token-provider clients driven end to end through a fake session (no network)."""

import asyncio

import pytest

from pycoway import PurifierDevice
from pycoway.account.auth import CowayAuthClient
from pycoway.client import CowayClient
from pycoway.constants import CATEGORY_NAME
from pycoway.devices.models import DeviceAttributes
from pycoway.exceptions import AuthError
from tests.fakes import (
    DEFAULT_PLACE,
    PLACES_URL,
    POLL_COMMAND_URL,
    POLL_SUPPLIES_URL,
    USER_INFO_URL,
    FakeResponse,
    FakeTokenProvider,
    add_account_routes,
    add_poll_routes,
)


def _authorizations(session) -> list[str]:
    """The authorization header of every authenticated request, in order."""
    return [
        kwargs["headers"]["authorization"]
        for _, _, kwargs in session.calls
        if "authorization" in kwargs.get("headers", {})
    ]


class TestLogin:
    async def test_login_populates_token_and_account(self, fake_session):
        add_account_routes(fake_session)
        provider = FakeTokenProvider("acc-1")
        client = CowayAuthClient(provider, session=fake_session, timezone="UTC")

        # login() holds the token lock while it runs the account calls; a
        # re-entrant token check inside them would deadlock, hence the timeout.
        await asyncio.wait_for(client.login(), timeout=5)

        assert client.access_token == "acc-1"
        assert client.country_code == "US"
        assert client.places == [DEFAULT_PLACE]
        assert provider.calls == 1

        # Account calls run with the token the provider just handed over.
        (user_get,) = fake_session.requests("get", USER_INFO_URL)
        assert user_get["headers"]["authorization"] == "Bearer acc-1"
        (places_get,) = fake_session.requests("get", PLACES_URL)
        assert places_get["headers"]["authorization"] == "Bearer acc-1"
        assert places_get["params"]["countryCode"] == "US"

        # Nothing but the two account endpoints is requested: no sign-in pages.
        assert len(fake_session.calls) == 2

    @pytest.mark.parametrize("token", ["", "   ", None])
    async def test_provider_without_a_token_is_an_auth_error(self, fake_session, token):
        add_account_routes(fake_session)
        client = CowayClient(FakeTokenProvider(token), session=fake_session)

        with pytest.raises(AuthError, match="did not return an access token"):
            await client.login()

        assert client.access_token is None
        assert fake_session.calls == []

    @pytest.mark.parametrize("token", ["", None])
    async def test_empty_token_before_a_request_is_an_auth_error(self, fake_session, token):
        client = CowayClient(FakeTokenProvider(token), session=fake_session)

        with pytest.raises(AuthError):
            await client._create_endpoint_header()

        assert fake_session.calls == []

    async def test_provider_failure_surfaces_from_login(self, fake_session):
        add_account_routes(fake_session)

        async def signed_out() -> str:
            raise AuthError("signed out")

        client = CowayClient(signed_out, session=fake_session)

        with pytest.raises(AuthError, match="signed out"):
            await client.login()
        assert fake_session.calls == []

    async def test_get_purifiers_logs_in_then_lists_devices(self, fake_session):
        add_account_routes(fake_session)
        fake_session.add(
            "get",
            f"{PLACES_URL}/p1/devices",
            FakeResponse(
                json_data={
                    "data": {
                        "content": [
                            {"categoryName": CATEGORY_NAME, "deviceSerial": "S1", "placeId": "p1"},
                            {"categoryName": "water", "deviceSerial": "S2", "placeId": "p1"},
                        ]
                    }
                }
            ),
        )
        client = CowayClient(FakeTokenProvider("acc-1"), session=fake_session, timezone="UTC")

        purifiers = await asyncio.wait_for(client._get_purifiers(), timeout=5)

        assert [p["deviceSerial"] for p in purifiers] == ["S1"]
        (devices_get,) = fake_session.requests("get", f"{PLACES_URL}/p1/devices")
        assert devices_get["headers"]["authorization"] == "Bearer acc-1"
        # The initial login is the only account round-trip.
        assert len(fake_session.requests("get", USER_INFO_URL)) == 1
        assert len(fake_session.requests("get", PLACES_URL)) == 1


class TestTokenLock:
    async def test_concurrent_checks_never_overlap_in_the_provider(self, fake_session):
        # The delay lets the other callers queue on the lock.
        provider = FakeTokenProvider("acc-1", delay=0.01)
        client = CowayAuthClient(provider, session=fake_session)

        await asyncio.wait_for(
            asyncio.gather(*(client._check_token() for _ in range(3))), timeout=5
        )

        assert provider.calls == 3
        assert provider.max_in_flight == 1
        assert client.access_token == "acc-1"
        assert fake_session.calls == []

    async def test_concurrent_logins_are_serialised(self, fake_session):
        add_account_routes(fake_session)
        provider = FakeTokenProvider("acc-1", delay=0.01)
        client = CowayAuthClient(provider, session=fake_session, timezone="UTC")

        await asyncio.wait_for(asyncio.gather(*(client.login() for _ in range(3))), timeout=5)

        assert provider.max_in_flight == 1
        assert client.places == [DEFAULT_PLACE]
        assert set(_authorizations(fake_session)) == {"Bearer acc-1"}

    async def test_login_and_check_do_not_deadlock_back_to_back(self, fake_session):
        add_account_routes(fake_session)
        provider = FakeTokenProvider("acc-1")
        client = CowayAuthClient(provider, session=fake_session, timezone="UTC")

        await asyncio.wait_for(client.login(), timeout=5)
        await asyncio.wait_for(client._check_token(), timeout=5)

        assert provider.calls == 2
        # A token check never repeats the account setup.
        assert len(fake_session.requests("get", USER_INFO_URL)) == 1

    async def test_token_check_asks_the_provider_and_makes_no_requests(self, fake_session):
        provider = FakeTokenProvider("acc-1")
        client = CowayAuthClient(provider, session=fake_session)

        await client._check_token()
        assert client.access_token == "acc-1"

        # The provider owns refreshing: whatever it returns next is used.
        provider.token = "acc-2"
        assert (await client._create_endpoint_header())["authorization"] == "Bearer acc-2"

        assert provider.calls == 2
        assert fake_session.calls == []


class TestPollRacingControlCommand:
    """A full poll and a control command racing through slow token checks.

    This is the Home Assistant shape of the problem: the coordinator
    polls while a service call sends a command, and the provider happens
    to be refreshing. Everything runs through the real client code
    against the fake session, so it also proves the lock cannot deadlock
    the two flows against each other.
    """

    ATTR = DeviceAttributes(
        device_id="S1",
        model=None,
        model_code=None,
        code=None,
        name="Bedroom",
        product_name=None,
        place_id="p1",
    )

    async def test_one_token_serves_both_flows(self, fake_session):
        add_poll_routes(fake_session)
        provider = FakeTokenProvider("acc-2", delay=0.005)
        client = CowayClient(provider, session=fake_session, timezone="UTC")
        client.access_token = "acc-old"
        client.places = [DEFAULT_PLACE]

        data, _ = await asyncio.wait_for(
            asyncio.gather(
                client.devices.refresh(),
                PurifierDevice(client, self.ATTR).set_power(True),
            ),
            timeout=5,
        )

        assert data.purifiers["S1"].is_on is True
        assert data.purifiers["S1"].particulate_matter_2_5 == 7
        assert provider.max_in_flight == 1
        assert len(fake_session.requests("post", POLL_COMMAND_URL)) == 1

        # Every authenticated request carried the provider's token, never
        # the stale one the client held before.
        authed = _authorizations(fake_session)
        assert authed and set(authed) == {"Bearer acc-2"}

    async def test_poll_reads_supplies_from_the_api_and_no_web_page(self, fake_session):
        add_poll_routes(fake_session)
        client = CowayClient(FakeTokenProvider("acc-1"), session=fake_session, timezone="UTC")
        client.places = [DEFAULT_PLACE]

        await asyncio.wait_for(client.devices.refresh(), timeout=5)

        (supplies,) = fake_session.requests("get", POLL_SUPPLIES_URL)
        assert "membershipType" not in supplies["params"]
        assert supplies["headers"]["authorization"] == "Bearer acc-1"
        assert not [url for _, url, _ in fake_session.calls if "/product/" in url]
