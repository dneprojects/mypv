"""Diagnostics support for the myPV integration."""

import re
from typing import Any

from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import COMM_HUB, DOMAIN

# Key parts (split at ``_``) that mark a value identifying the device or network.
_SENSITIVE_PARTS = frozenset(
    {
        "dns",
        "email",
        "gateway",
        "gw",
        "host",
        "hosts",
        "ip",
        "key",
        "lat",
        "lon",
        "mac",
        "macadr",
        "mail",
        "number",
        "pass",
        "password",
        "pw",
        "secret",
        "serial",
        "serialno",
        "serials",
        "sn",
        "ssid",
        "token",
        "user",
    }
)
_WIFI_PARTS = frozenset({"wifi", "wlan"})
# Matched anywhere in the key, e.g. ``devicekey``.
_SENSITIVE_SUBSTRINGS = ("key", "pass", "secret", "token")


def _sensitive(key: str) -> bool:
    """Return whether a value under this key must not leave the system."""
    lowered = key.lower()
    parts = set(re.split(r"[_\s]+", lowered))
    if parts & _SENSITIVE_PARTS or any(s in lowered for s in _SENSITIVE_SUBSTRINGS):
        return True
    # Wi-Fi names and lists are private; the signal level helps diagnose drops.
    return bool(parts & _WIFI_PARTS) and "signal" not in parts


def _redact(value: Any) -> Any:
    """Redact sensitive keys in nested dicts and lists."""
    if isinstance(value, dict):
        return {
            key: REDACTED if _sensitive(str(key)) else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    devices = runtime[COMM_HUB].devices if runtime else []
    return {
        "entry": {
            "version": entry.version,
            "minor_version": entry.minor_version,
            "data": _redact(dict(entry.data)),
        },
        "devices": [
            {
                "model": device.model,
                # The prefix names the device type, not the unit.
                "serial_number_prefix": str(device.serial_number)[:6],
                "firmware": device.fw,
                "setup": _redact(device.setup),
                "data": _redact(device.data),
                "state": _redact(device.state_dict),
            }
            for device in devices
        ],
    }
