"""Init file for pycoway."""

from .__version__ import __version__
from .account.auth import TokenProvider, TokenRejectedCallback
from .client import CowayClient
from .constants import CommandCode, LightMode, SensorCode, SensorKey
from .devices.capabilities import DeviceCapabilities, capabilities_for
from .devices.collection import DeviceCollection, PurifierDevice
from .devices.models import CowayPurifier, DeviceAttributes, FilterInfo, PurifierData
from .exceptions import (
    AuthError,
    CowayConnectionError,
    CowayError,
    NoPlaces,
    NoPurifiers,
    PasswordExpired,
    RateLimited,
    ServerMaintenance,
    TokenRejected,
)

__all__ = [
    "AuthError",
    "CommandCode",
    "CowayClient",
    "CowayConnectionError",
    "CowayError",
    "CowayPurifier",
    "DeviceAttributes",
    "DeviceCapabilities",
    "DeviceCollection",
    "PurifierDevice",
    "capabilities_for",
    "TokenProvider",
    "FilterInfo",
    "LightMode",
    "NoPlaces",
    "NoPurifiers",
    "PasswordExpired",
    "PurifierData",
    "RateLimited",
    "SensorCode",
    "SensorKey",
    "ServerMaintenance",
    "TokenRejected",
    "TokenRejectedCallback",
    "__version__",
]
