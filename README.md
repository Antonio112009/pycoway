# PyCoway

[![CI](https://github.com/Antonio112009/pycoway/actions/workflows/ci.yml/badge.svg)](https://github.com/Antonio112009/pycoway/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pycoway?color=blue&label=pypi)](https://pypi.org/project/pycoway/)
[![Python](https://img.shields.io/badge/python-3.14%2B-blue)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Version](https://img.shields.io/github/v/release/Antonio112009/pycoway?display_name=tag&sort=semver&color=orange&label=version)](https://github.com/Antonio112009/pycoway/releases/latest)

`PyCoway` is a typed `asyncio` client for Coway AIRMEGA devices, covering cloud authentication, purifier status, and remote control through [Coway IoCare](https://iocare.com/).

## Features

- Async API built on [aiohttp](https://docs.aiohttp.org/)
- Typed dataclass models for purifier state
- Device control: power, fan speed, light, timers, modes, button lock, and more
- Air-quality readings: PM2.5, PM10, CO2, VOC, AQI
- Filter health monitoring: pre-filter, MAX2, and odor filter with detailed supply info
- Unified data from three API sources: IoT JSON, legacy REST, and HTML scrape
- Automatic token and session management
- Coway ID sign-in with the OAuth 2.0 device flow, without handling the password
- Automated tests on Python 3.14 and 3.15
- Automated semantic version bumping, GitHub releases, and PyPI publishing

## Requirements

- Python 3.14 or 3.15 (both tested in CI)
- A Coway IoCare account with at least one registered purifier

## Installation

```bash
pip install "pycoway>=4,<5"
```

For local development:

```bash
git clone https://github.com/Antonio112009/pycoway.git
cd pycoway
pip install -e ".[dev]"
```

## Quick Start

```python
import asyncio

from pycoway import CowayClient


async def main() -> None:
    async with CowayClient("email@example.com", "password") as client:
        await client.login()
        data = await client.devices.refresh()

        for device_id, purifier in data.purifiers.items():
            print(f"{purifier.device_attr.name} ({device_id})")
            print(f"  Power: {'On' if purifier.is_on else 'Off'}")
            print(f"  Fan Speed: {purifier.fan_speed}")
            print(f"  PM2.5: {purifier.particulate_matter_2_5}")
            print(f"  AQI: {purifier.air_quality_index}")


asyncio.run(main())
```

## Skipping Password Change Prompt

Coway requires users to change their password every 60 days. If the password hasn't been updated within that window, the API returns a password-change form instead of completing login, causing a `PasswordExpired` exception.

To skip this prompt and continue logging in without changing your password, set `skip_password_change` to `True` before calling `login()`:

```python
client = CowayClient("email@example.com", "password", skip_password_change=True)
await client.login()
```

> **Note:** This does not disable the Coway password policy — it simply submits the "change next time" option on the password-change page so login can proceed.

## Timezone

Coway expects the account's IANA timezone with some requests. Pass it as `timezone`; otherwise pycoway detects the system timezone on first use from `TZ`, `/etc/timezone` or `/etc/localtime`. That detection reads files, so async applications should pass the timezone instead to keep blocking I/O out of the event loop (Home Assistant has it as `hass.config.time_zone`):

```python
client = CowayClient("email@example.com", "password", timezone="Europe/London")
```

## Device control

Use `list()` to discover devices without fetching readings. Match a stable device ID
when two purifiers have the same name. The following example changes only the
selected purifier and leaves the other rooms alone.

```python
from pycoway import CowayClient, LightMode


async def configure(client: CowayClient, device_id: str) -> None:
    for device in await client.devices.list():
        if device.attributes.device_id != device_id:
            continue
        state = await device.refresh()
        if state.is_on is False:
            await device.set_power(True)
        await device.set_mode("auto")
        if "aqi_off" in device.capabilities.light_modes:
            await device.set_light_mode(LightMode.AQI_OFF)
        return
    raise LookupError("Purifier not found")
```

If you already poll the account, reuse the state from the same client.
`for_state()` is synchronous and makes no network requests.

```python
data = await client.devices.refresh()
if device_id in data.purifiers:
    device = client.devices.for_state(data.purifiers[device_id])
    await device.set_speed(2)
```

Commands leave the last snapshot intact. Call `await device.refresh()` to read
back the state after the change has reached the purifier.

## Migrating from 3.x to 4.0

Version 4 removes the client-level device methods without a deprecation period.
Existing login, token provider and session management code can stay in place.
Use `pycoway<4` until you have migrated all call sites.

| Previous call on the client | Replacement | Accepted values or result |
|---|---|---|
| `async_get_purifiers()` | `client.devices.list()` | List of `PurifierDevice` objects |
| `async_get_purifiers_data()` | `client.devices.refresh()` | Account snapshot with partial failures |
| `async_set_power(attr, …)` | `device.set_power(True)` | Boolean |
| `async_set_fan_speed(attr, "2")` | `device.set_speed(2)` | Integer 1, 2 or 3 |
| `async_set_auto_mode`, `async_set_eco_mode`, `async_set_night_mode`, `async_set_rapid_mode` | `device.set_mode("auto")` | Check `device.capabilities.modes` |
| `async_set_light(attr, …)` | `device.set_light(True)` | Boolean, with model-specific encoding |
| `async_set_light_mode(attr, …)` | `device.set_light_mode(LightMode.OFF)` | Multi-mode models only |
| `async_set_timer(attr, "120")` | `device.set_timer(120)` | 0, 60, 120, 240 or 480 minutes. Zero cancels the timer |
| `async_set_smart_mode_sensitivity(attr, "2")` | `device.set_sensitivity(2)` | 1 sensitive, 2 moderate, 3 insensitive |
| `async_set_button_lock(attr, "1")` | `device.set_button_lock(True)` | Boolean |
| `async_change_prefilter_setting(attr, 3)` | `device.set_prefilter_cycle(3)` | 2, 3 or 4 weeks |
| `async_get_iot_device_control(attr)` | `device.control_status()` | Raw control payload |

Await each replacement in the table. Raw discovery, air, connectivity and filter
helpers are now internal. Use `device.refresh()` for a typed snapshot including
`network_status` and `filters`. Arbitrary raw commands via `async_control_purifier`
have been removed. Use the typed controls above.

## Data Model

`await client.devices.refresh()` returns a `PurifierData` dataclass containing a `purifiers` dictionary keyed by device ID.

Each `CowayPurifier` includes:

### Device Identity

| Field | Type | Description |
|---|---|---|
| `device_attr` | `DeviceAttributes` | Device ID, model, name, place ID |
| `mcu_version` | `str \| None` | Firmware version |
| `network_status` | `bool \| None` | Network connectivity |

### Control State

| Field | Type | Description |
|---|---|---|
| `is_on` | `bool \| None` | Power state |
| `auto_mode` | `bool \| None` | Auto mode |
| `eco_mode` | `bool \| None` | Eco mode |
| `night_mode` | `bool \| None` | Night mode |
| `rapid_mode` | `bool \| None` | Rapid mode |
| `fan_speed` | `int \| None` | Fan speed level |
| `light_on` | `bool \| None` | Light state |
| `light_mode` | `int \| None` | Device-specific light mode |
| `button_lock` | `int \| None` | Button lock state |
| `smart_mode_sensitivity` | `int \| None` | Smart mode sensitivity level |
| `timer` | `int \| None` | Configured off timer |
| `timer_remaining` | `int \| None` | Remaining timer (minutes) |

### Air Quality

| Field | Type | Description |
|---|---|---|
| `particulate_matter_2_5` | `int \| None` | PM2.5 (μg/m³) |
| `particulate_matter_10` | `int \| None` | PM10 (μg/m³) |
| `carbon_dioxide` | `int \| None` | CO₂ (ppm) |
| `volatile_organic_compounds` | `int \| None` | VOC level |
| `air_quality_index` | `int \| None` | AQI value |
| `aq_grade` | `int \| None` | Air quality grade |
| `lux_sensor` | `int \| None` | Ambient light sensor |

### Filter Health

| Field | Type | Description |
|---|---|---|
| `pre_filter_pct` | `int \| None` | Pre-filter remaining (%) |
| `pre_filter_change_frequency` | `int \| None` | Wash frequency (weeks) |
| `max2_pct` | `int \| None` | MAX2 filter remaining (%) |
| `odor_filter_pct` | `int \| None` | Odor filter remaining (%) |
| `filters` | `list[FilterInfo] \| None` | Detailed info for each filter/supply |

### FilterInfo

Each `FilterInfo` object in the `filters` list provides detailed supply data from the IoCare API:

| Field | Type | Description |
|---|---|---|
| `name` | `str \| None` | Filter name (e.g. "Pre-Filter", "Max2 Filter") |
| `filter_remain` | `int \| None` | Filter life remaining (%) |
| `filter_remain_status` | `str \| None` | Status: `INITIAL`, `AVAILABLE`, or `REPLACE` |
| `replace_cycle` | `int \| None` | Replacement cycle value |
| `replace_cycle_unit` | `str \| None` | Cycle unit: `W` (weeks) or `M` (months) |
| `last_date` | `str \| None` | Last filter change date |
| `next_date` | `str \| None` | Next recommended change date |
| `pollutants` | `list[str]` | Pollutants the filter targets (e.g. "Pollen", "VOCs") |
| `description` | `str \| None` | What the filter removes |
| `pre_filter` | `bool` | Whether this is a pre-filter |
| `server_reset` | `bool` | Whether the filter can be reset remotely |

For the complete schema, see [`src/pycoway/devices/models.py`](src/pycoway/devices/models.py).

## Data Sources

`await client.devices.refresh()` combines three API sources automatically:

| Source | Base URL | Provides |
|---|---|---|
| IoT JSON API | `iocareapi.iot.coway.com` | Device status, sensors, timer, air quality |
| Legacy REST API | `iocare2.coway.com/api/proxy` | Rich filter data (descriptions, pollutants, dates) |
| HTML Scrape | `iocare2.coway.com/en` | MCU firmware version, lux sensor |

## Exceptions

Catch `CowayError` for service and network failures, including timeouts and
truncated responses. Invalid command arguments and unsupported modes can raise
`ValueError` before a request is sent.

```python
from pycoway import AuthError, CowayConnectionError, CowayError, PasswordExpired
```

| Exception | Description |
|---|---|
| `CowayError` | Base exception for all library errors |
| `CowayConnectionError` | Network error talking to Coway (connection, timeout, payload); the aiohttp error is `__cause__` |
| `AuthError` | Authentication failed: the credentials were rejected |
| `SessionExpired` | Subclass of `AuthError`: the device-flow sign-in is no longer valid and the user has to sign in again |
| `DeviceFlowError` | The Coway ID device flow failed; `.error` holds the OAuth error code |
| `AuthorizationDenied` | Subclass of `DeviceFlowError`: the user declined the sign-in |
| `AuthorizationExpired` | Subclass of `DeviceFlowError`: the code ran out before it was approved |
| `TokenRejected` | Subclass of `AuthError`: Coway rejected the access token. The client logs in again and retries once on its own, so you normally won't see it; if the new token is rejected too, a plain `CowayError` is raised, since the credentials work |
| `PasswordExpired` | Coway requires a password change |
| `ServerMaintenance` | Coway API is under maintenance |
| `RateLimited` | Coway temporarily blocked the account |
| `NoPlaces` | No places configured in the IoCare account |
| `NoPurifiers` | No air purifiers found |

## Migrating from cowayaio

If you're switching from the original `cowayaio` package:

```bash
pip uninstall cowayaio
pip install "pycoway>=4,<5"
```

Update your imports:

```python
# Before
from cowayaio import CowayClient

# After
from pycoway import CowayClient
```

## Development

```bash
git clone https://github.com/Antonio112009/pycoway.git
cd pycoway
pip install -e ".[dev]"
pytest
ruff check .
ruff format --check .
mypy
```

Feature work should branch from `development`, and pull requests merge into `development` first. See [CONTRIBUTING.md](CONTRIBUTING.md) for the full workflow.

## Release Flow

- PRs from `development` to `main` trigger the release workflow when merged
- The workflow bumps `src/pycoway/__version__.py`
- PRs to `main` must have exactly one version label: `patch`, `minor`, or `major`
- A git tag and GitHub release are created automatically
- The package is published to PyPI automatically

## Project Structure

```text
src/pycoway/
├── __init__.py            # Public API exports
├── __version__.py         # Version string
├── client.py              # Public CowayClient entry point
├── constants.py           # API constants, sensor codes, IAQ field mapping
├── exceptions.py          # Public exception hierarchy
├── py.typed               # PEP 561 marker
├── account/
│   ├── auth.py            # Authentication (login, token refresh)
│   ├── device_flow.py     # Coway ID device flow (sign-in, refresh, revoke)
│   └── maintenance.py     # Server maintenance checks
├── devices/
│   ├── collection.py      # DeviceCollection and PurifierDevice public API
│   ├── capabilities.py    # Supported modes and controls by model
│   ├── control.py         # Internal command transport
│   ├── data.py            # Data fetching (legacy HTML + IoT JSON API)
│   ├── models.py          # Dataclasses (CowayPurifier, FilterInfo, PurifierData)
│   └── parser.py          # HTML/JSON response parsing and normalisation
└── transport/
    └── http.py            # HTTP base client with session management
```

## Signing in with Coway ID (device flow)

Coway ID supports the OAuth 2.0 device flow ([RFC 8628](https://www.rfc-editor.org/rfc/rfc8628)).
The user approves the sign-in on their phone or in a browser, so the Coway
password never reaches your application. You need a `client_id` issued by
Coway for your application. PyCoway does not ship one.

```python
from pycoway import CowayClient, CowayDeviceFlow, DeviceFlowAuth, DeviceFlowTokens

flow = CowayDeviceFlow(
    client_id,
    session=session,
    device_id=installation_uuid,  # stable per installation
    device_name="My application",  # shown on the approval screen
)

# 1. Show the code and the link (the complete link works as a QR code).
authorization = await flow.request_authorization()
print(authorization.user_code, authorization.verification_uri_complete)

# 2. Wait until the user approves. Cancel the task to stop waiting.
tokens = await flow.wait_for_tokens(authorization)
save(tokens.as_dict())  # contains secrets


# 3. Use the tokens. They are refreshed for you; save every update.
async def on_tokens_updated(tokens: DeviceFlowTokens) -> None:
    save(tokens.as_dict())


auth = DeviceFlowAuth(flow, tokens, on_tokens_updated=on_tokens_updated)
client = CowayClient.from_device_flow(auth, session=session, timezone="UTC")
snapshot = await client.devices.refresh()
```

After a restart, rebuild the tokens with `DeviceFlowTokens.from_dict(saved)`.

- **Save every update.** Coway rotates the refresh token. `on_tokens_updated`
  is awaited before the new access token is used, so the newest refresh token
  is stored first. A stale one ends the session.
- **Account identifier.** `tokens.subject` is the stable Coway account id
  (the `sub` claim of the ID token), suitable as a unique id.
- **Reuse `device_id`.** Sending the same value again updates the existing
  sign-in. A new value takes another of the account's sign-in slots.
- **Signing out.** `await auth.revoke()` revokes the refresh token. It is
  best effort and never raises.
- **Errors.** `SessionExpired` means the user has to sign in again.
  `AuthorizationDenied` and `AuthorizationExpired` end a pending sign-in.
  `DeviceFlowError` covers everything else Coway ID refuses, with the OAuth
  code in `.error`. Network failures stay `CowayConnectionError` and are safe
  to retry.
- **Not available with this sign-in.** The MCU firmware version and the lux
  sensor come from a page that does not serve them to device-flow tokens, so
  `mcu_version` and `lux_sensor` are `None`.

## Partial updates and token providers

Each account snapshot exposes `failed_device_ids` for unavailable devices. A missing
reading is unknown. A failed account or a poll with no usable devices raises an
exception. Filter details are cached per purifier for up to ten minutes, so
a physical reset can take that long to appear. Use `device.capabilities` to
inspect model-specific modes and lighting before issuing commands.

Hosts managing their own token lifecycle can use
CowayClient.from_token_provider(get_valid_token, session=session, timezone="UTC").
Pass an async callable returning a current bearer token. If Coway refuses
that token, the client logs in again once. Pass
`on_token_rejected=async_callback` to be told which token was refused before
the provider is asked again, so the host can force a refresh instead of
returning the same cached value. This adapter does
not register an application or grant access. For Coway's own device
authorization see the section above. Password login remains available.

Do not share raw login responses, URLs, account data or device identifiers.

## License

[MIT](LICENSE), originally authored by [RobertD502](https://github.com/RobertD502)
