"""Init file for pycoway."""

from .__version__ import __version__
from .account.auth import TokenProvider, TokenRejectedCallback
from .account.device_flow import (
    CowayDeviceFlow,
    DeviceAuthorization,
    DeviceFlowAuth,
    DeviceFlowTokens,
    TokensUpdatedCallback,
)
from .client import CowayClient
from .constants import CommandCode, LightMode, SensorCode, SensorKey
from .devices.capabilities import DeviceCapabilities, capabilities_for
from .devices.collection import DeviceCollection, PurifierDevice
from .devices.models import CowayPurifier, DeviceAttributes, FilterInfo, PurifierData
from .exceptions import (
    AuthError,
    AuthorizationDenied,
    AuthorizationExpired,
    CowayConnectionError,
    CowayError,
    DeviceFlowError,
    NoPlaces,
    NoPurifiers,
    PasswordExpired,
    RateLimited,
    ServerMaintenance,
    SessionExpired,
    TokenRejected,
)

__all__ = [
    "AuthError",
    "AuthorizationDenied",
    "AuthorizationExpired",
    "CommandCode",
    "CowayClient",
    "CowayConnectionError",
    "CowayDeviceFlow",
    "CowayError",
    "CowayPurifier",
    "DeviceAttributes",
    "DeviceAuthorization",
    "DeviceCapabilities",
    "DeviceCollection",
    "DeviceFlowAuth",
    "DeviceFlowError",
    "DeviceFlowTokens",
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
    "SessionExpired",
    "TokenRejected",
    "TokenRejectedCallback",
    "TokensUpdatedCallback",
    "__version__",
]
