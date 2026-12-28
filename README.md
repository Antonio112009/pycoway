# PyCoway

[![CI](https://github.com/Antonio112009/pycoway/actions/workflows/ci.yml/badge.svg)](https://github.com/Antonio112009/pycoway/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pycoway?color=blue&label=pypi)](https://pypi.org/project/pycoway/)
[![Python](https://img.shields.io/badge/python-3.14%2B-blue)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Version](https://img.shields.io/github/v/release/Antonio112009/pycoway?display_name=tag&sort=semver&color=orange&label=version)](https://github.com/Antonio112009/pycoway/releases/latest)

`PyCoway` is a typed `asyncio` client for Coway AIRMEGA devices, covering cloud authentication, purifier status, and remote control through [Coway IoCare](https://iocare.com/).

> **Update, December 2026.** Coway introduced a new sign-in for third-party
> integrations and documented a device API for them. pycoway 5.0 supports
> both: the Coway ID sign-in (OAuth 2.0 device flow) and the documented device
> endpoints. Coway shuts down the old password login on **December 30, 2026,
> 15:00 UTC**, and pycoway 4.x and older stop working with it. See
> [Migrating from 4.x to 5.0](#migrating-from-4x-to-50).

## Features

- Async API built on [aiohttp](https://docs.aiohttp.org/)
- Typed dataclass models for purifier state
- Device control: power, fan speed, light, timers, modes, button lock, and more
- Air-quality readings: the purifier's own grade, and PM2.5, PM10 and CO2 on models that measure them
- Filter health monitoring: pre-filter, MAX2, and odor filter with detailed supply info
- Reads only the IoCare+ endpoints Coway documents for third-party integrations
- Automatic token and session management
- Coway ID sign-in with the OAuth 2.0 device flow. The library never handles a password
- Automated tests on Python 3.14 and 3.15
- Automated semantic version bumping, GitHub releases, and PyPI publishing

## Requirements

- Python 3.14 or 3.15 (both tested in CI)
- A Coway IoCare account with at least one registered purifier
- A Coway ID `client_id` issued by Coway for your application

## Installation

```bash
pip install "pycoway>=5,<6"
```

For local development:

```bash
git clone https://github.com/Antonio112009/pycoway.git
cd pycoway
pip install -e ".[dev]"
```

## Quick Start

Sign in once with the [device flow](#signing-in-with-coway-id-device-flow) and
keep the tokens. After that:

```python
import asyncio

from pycoway import CowayClient, CowayDeviceFlow, DeviceFlowAuth, DeviceFlowTokens


async def main() -> None:
    flow = CowayDeviceFlow(client_id, device_id=installation_uuid)
    auth = DeviceFlowAuth(flow, DeviceFlowTokens.from_dict(load()), on_tokens_updated=save_tokens)
    async with CowayClient.from_device_flow(auth) as client:
        data = await client.devices.refresh()

        for device_id, purifier in data.purifiers.items():
            print(f"{purifier.device_attr.name} ({device_id})")
            print(f"  Power: {'On' if purifier.is_on else 'Off'}")
            print(f"  Fan Speed: {purifier.fan_speed}")
            print(f"  PM10: {purifier.particulate_matter_10}")
            print(f"  Air quality grade: {purifier.aq_grade}")
    await flow.close()


asyncio.run(main())
```

## Timezone

Coway expects the account's IANA timezone with some requests. Pass it as `timezone`; otherwise pycoway detects the system timezone on first use from `TZ`, `/etc/timezone` or `/etc/localtime`. That detection reads files, so async applications should pass the timezone instead to keep blocking I/O out of the event loop (Home Assistant has it as `hass.config.time_zone`):

```python
client = CowayClient.from_device_flow(auth, timezone="Europe/London")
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

## Migrating from 4.x to 5.0

Version 5 removes the password login and reads device state only from the
endpoints Coway documents for third-party integrations. Coway moved third-party integrations to
the Coway ID device flow, so the client now only works with a token provider.
The password login that `pycoway<5` uses shuts down on December 30, 2026,
15:00 UTC.

| 4.x | 5.0 |
|---|---|
| `CowayClient(username, password)` | `CowayClient.from_device_flow(auth)`, or `CowayClient(token_provider)` |
| `skip_password_change=True` | Removed. No password is involved |
| `PasswordExpired` | Removed |
| `AuthError` for wrong credentials | `SessionExpired` (an `AuthError`) when the sign-in has ended |
| `client.refresh_token`, `client.token_expiration`, `client.check_token` | Removed. `DeviceFlowAuth.tokens` holds the tokens |
| `purifier.lux_sensor` | Renamed to `purifier.light_sensor`. The reading is a raw number from 0 to 1023, not lux |
| `DeviceCapabilities.inverted_lux` | Renamed to `inverted_light_sensor` |
| `DeviceAttributes.html_model_code` | Removed |
| `purifier.volatile_organic_compounds`, `purifier.air_quality_index` | Removed. No documented endpoint returns them |
| PM2.5 and PM10 on the 400S, 300S, Mighty S and C-Mighty | `None`. Use `aq_grade` |
| `DeviceAttributes.product_name`, `prod_name_full` and the IoT discovery fields | Removed. `model_code` holds the product model, for example `AP-2015E`, and `code` the model code |
| `SensorCode`, `SensorKey` | Removed |
| `device.control_status()` | Returns the data of the status endpoint |
| `device.set_mode("eco")` while the purifier reports eco | Only on models that list `eco` in `capabilities.modes` |
| `device.set_button_lock()` on any model | `ValueError` unless `capabilities.button_lock` |
| `device.set_prefilter_cycle()` on any model | `ValueError` unless `capabilities.prefilter_cycle`, which the 450S lacks |

`CowayClient.from_token_provider(...)` and `on_token_rejected` work as before.
`client.login()` still exists: it loads the token, the country code and the
places, and `client.email` holds the account's email afterwards.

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
| `network_status` | `bool \| None` | Network connectivity |
| `mcu_version` | `str \| None` | Main board firmware version, read every six hours |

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
| `button_lock` | `int \| None` | Button lock state. Airmega 250S only |
| `smart_mode_sensitivity` | `int \| None` | Smart mode sensitivity level |
| `timer` | `int \| None` | Configured off timer |
| `timer_remaining` | `int \| None` | Minutes left at the purifier's last report |

### Air Quality

| Field | Type | Description |
|---|---|---|
| `particulate_matter_2_5` | `int \| None` | PM2.5 (μg/m³). `None` on grade-only models |
| `particulate_matter_10` | `int \| None` | PM10 (μg/m³). `None` on grade-only models |
| `carbon_dioxide` | `int \| None` | CO₂ (ppm) |
| `light_sensor` | `int \| None` | Ambient light, a raw reading from 0 to 1023 without a unit. `None` on the 300S and Mighty S |
| `aq_grade` | `int \| None` | Air quality grade, 1 (best) to 4 (worst), as the purifier calculates it |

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

`await client.devices.refresh()` reads these endpoints on
`https://iocare.iotsvc.coway.com/api/v1` (the firmware under `/api/v2`), the only host Coway supports for
third-party integrations:

| Endpoint | Provides |
|---|---|
| `/com/places`, `/com/places/{placeId}/devices` | Places, their region and the purifiers in them |
| `/com/devices/{serial}/connection` | Whether the purifier is online |
| `/com/devices/{serial}/status` | Power, mode, fan speed, light, sensitivity, time remaining and the air quality grade |
| `/air/devices/{serial}/iaq-info` | Sensor concentrations, on models that report them |
| `/air/devices/{serial}/timer` | The off timer |
| `/com/devices/{serial}/sensor` | The ambient light reading, on models that report it |
| `/com/fota/places/{placeId}/devices/{serial}` | The firmware version |
| `/com/places/{placeId}/devices/{serial}/supplies` | Filter life, replacement dates and cycles |

The connection is read first. While a purifier is offline nothing else is
requested for it: `network_status` is `False`, the state fields are `None`
and the last known filters and firmware version are kept.

**Grade-only models.** On the Airmega 400S (AP-2015E), 300S (AP-1515G),
Mighty S (AP-1512HHS, AP-1519P) and C-Mighty the particle sensor reports
relative values, not µg/m³. Coway asks integrations not to show them, so
`particulate_matter_2_5` and `particulate_matter_10` are `None` there and
`aq_grade` carries the grade that drives the indicator light.
`purifier.capabilities.particle_grade_only` tells the two groups apart.

**Polling.** Coway asks for at most one poll per purifier per minute.

**Time remaining on the timer.** A purifier sends its status to Coway only when
a state changes, so `timer_remaining` stands still in between. Call
`await device.request_status_report()` to make the purifier report, then read it
again. Coway asks to do this at most once a minute while a user is looking at
the device, and at most once every ten minutes in the background.

**Eco.** Some models, such as the 400S and 300S, enter eco on their own in auto
mode. `eco_mode` is `True` then, but the mode can only be selected on models
that list it in `device.capabilities.modes`.

## Exceptions

Catch `CowayError` for service and network failures, including timeouts and
truncated responses. Invalid command arguments and unsupported modes can raise
`ValueError` before a request is sent.

```python
from pycoway import AuthError, CowayConnectionError, CowayError, SessionExpired
```

| Exception | Description |
|---|---|
| `CowayError` | Base exception for all library errors |
| `CowayConnectionError` | Network error talking to Coway (connection, timeout, payload); the aiohttp error is `__cause__` |
| `AuthError` | Authentication failed: the sign-in is not accepted |
| `SessionExpired` | Subclass of `AuthError`: the device-flow sign-in is no longer valid and the user has to sign in again |
| `DeviceFlowError` | The Coway ID device flow failed; `.error` holds the OAuth error code |
| `AuthorizationDenied` | Subclass of `DeviceFlowError`: the user declined the sign-in |
| `AuthorizationExpired` | Subclass of `DeviceFlowError`: the code ran out before it was approved |
| `TokenRejected` | Subclass of `AuthError`: Coway rejected the access token. The client asks the token provider for a new token and retries once on its own, so you normally won't see it; if the new token is rejected too, a plain `CowayError` is raised |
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
│   ├── auth.py            # Token provider handling and account setup
│   ├── device_flow.py     # Coway ID device flow (sign-in, refresh, revoke)
│   └── maintenance.py     # Server maintenance checks
├── devices/
│   ├── collection.py      # DeviceCollection and PurifierDevice public API
│   ├── capabilities.py    # Supported modes and controls by model
│   ├── control.py         # Internal command transport
│   ├── data.py            # Data fetching from the IoCare+ device API
│   ├── models.py          # Dataclasses (CowayPurifier, FilterInfo, PurifierData)
│   └── parser.py          # Response parsing and normalisation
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
- **Not available.** Coway does not serve the MCU firmware version or the
  lux sensor reading to device-flow tokens, so the library no longer has
  those fields.

## Partial updates and token providers

Each account snapshot exposes `failed_device_ids` for unavailable devices. A missing
reading is unknown. A failed account or a poll with no usable devices raises an
exception. Filter details are cached per purifier for up to ten minutes, so
a physical reset can take that long to appear. Use `device.capabilities` to
inspect model-specific modes and lighting before issuing commands.

Hosts managing their own token lifecycle can use
CowayClient.from_token_provider(get_valid_token, session=session, timezone="UTC").
Pass an async callable returning a current bearer token. If Coway refuses
that token, the client asks the provider again and retries once. Pass
`on_token_rejected=async_callback` to be told which token was refused before
the provider is asked again, so the host can force a refresh instead of
returning the same cached value. This adapter does
not register an application or grant access. For Coway's own device
authorization see the section above.

Do not share tokens, raw responses, URLs, account data or device identifiers.

## License

[MIT](LICENSE), originally authored by [RobertD502](https://github.com/RobertD502)
