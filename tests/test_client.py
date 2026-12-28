"""Tests for public client construction and behavior."""

import logging
from unittest.mock import AsyncMock

import pytest

from pycoway.account.auth import CowayAuthClient
from pycoway.account.maintenance import CowayMaintenanceClient
from pycoway.client import CowayClient
from pycoway.devices.control import CowayControlClient
from pycoway.devices.data import CowayDataClient
from pycoway.exceptions import CowayError, TokenRejected
from tests.fakes import FakeSession, FakeTokenProvider

CLIENT_CLASSES = [
    CowayAuthClient,
    CowayMaintenanceClient,
    CowayDataClient,
    CowayControlClient,
    CowayClient,
]


class TestCowayClient:
    async def test_accepts_positional_provider(self):
        provider = FakeTokenProvider("acc-1")
        client = CowayClient(provider)
        try:
            assert client.access_token is None  # nothing is asked for until first use
            assert provider.calls == 0
            assert (await client._create_endpoint_header())["authorization"] == "Bearer acc-1"
        finally:
            await client.close()

    @pytest.mark.parametrize("cls", CLIENT_CLASSES)
    @pytest.mark.parametrize("provider", ["acc-1", None, 42, ("email@example.com", "x")])
    def test_non_callable_provider_is_refused(self, cls, provider):
        with pytest.raises(TypeError, match="token_provider must be an async callable"):
            cls(provider)

    def test_from_token_provider_refuses_a_non_callable(self):
        with pytest.raises(TypeError):
            CowayClient.from_token_provider("acc-1")  # type: ignore[arg-type]

    def test_credentials_are_no_longer_accepted(self):
        # Two positional strings were the old username/password call.
        with pytest.raises(TypeError):
            CowayClient("email@example.com", "x")  # type: ignore[call-arg, arg-type]

    @pytest.mark.parametrize("cls", CLIENT_CLASSES)
    async def test_every_layer_takes_the_same_arguments(self, cls):
        session = FakeSession()
        provider = FakeTokenProvider()
        rejected = AsyncMock()
        client = cls(
            provider, session=session, timeout=7, timezone="UTC", on_token_rejected=rejected
        )
        assert client._ensure_session() is session
        assert client.timeout.total == 7
        assert client.timezone == "UTC"
        assert client._token_provider is provider
        assert client._on_token_rejected is rejected

    async def test_from_token_provider_passes_everything_through(self):
        session = FakeSession()
        provider = FakeTokenProvider("acc-2")
        rejected = AsyncMock()
        client = CowayClient.from_token_provider(
            provider, session=session, timezone="Europe/London", on_token_rejected=rejected
        )
        assert type(client) is CowayClient
        assert client._ensure_session() is session
        assert client.timezone == "Europe/London"

        # The callback is really the one recovery calls with the refused token.
        client.access_token = "acc-1"
        operation = AsyncMock(side_effect=[TokenRejected("expired"), "data"])
        assert await client._with_token_recovery(operation) == "data"
        rejected.assert_awaited_once_with("acc-1")
        assert client.access_token == "acc-2"

    async def test_from_token_provider_without_callback(self):
        provider = FakeTokenProvider("acc-2")
        client = CowayClient.from_token_provider(provider)
        assert client._on_token_rejected is None
        client.access_token = "acc-1"
        operation = AsyncMock(side_effect=[TokenRejected("expired"), "data"])
        assert await client._with_token_recovery(operation) == "data"
        assert provider.calls == 1

    async def test_get_purifiers_logs_in_if_places_are_missing(self):
        client = CowayClient(FakeTokenProvider())

        async def _fake_login():
            client.places = [
                {
                    "placeId": "place-001",
                    "placeName": "Home",
                    "deviceCnt": 0,
                }
            ]

        try:
            client.login = AsyncMock(side_effect=_fake_login)
            client._create_endpoint_header = AsyncMock(return_value={})

            assert await client._get_purifiers() == []
            client.login.assert_awaited_once()
        finally:
            await client.close()

    async def test_context_manager_yields_the_concrete_client(self):
        async with CowayClient(FakeTokenProvider()) as client:
            assert type(client) is CowayClient

    async def test_additional_place_failures_are_logged(self, caplog):
        client = CowayClient(FakeTokenProvider())
        client.places = [
            {"placeId": "p1", "placeName": "Home", "deviceCnt": 1},
            {"placeId": "p2", "placeName": "Office", "deviceCnt": 1},
        ]
        client._create_endpoint_header = AsyncMock(return_value={})

        async def fail_per_place(place, headers, params):
            raise CowayError(f"boom-{place['placeId']}")

        client._fetch_place_devices = fail_per_place

        try:
            with (
                caplog.at_level(logging.WARNING, logger="pycoway"),
                pytest.raises(CowayError, match="boom-p1"),
            ):
                await client._get_purifiers()
        finally:
            await client.close()

        assert "place 2 also failed" in caplog.text
        assert "boom-p2" not in caplog.text
