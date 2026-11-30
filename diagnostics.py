"""Download diagnostics: the vehicle's latest dashboard data, with personal data removed.

Removed: account details and tokens, the VIN (also inside text), the car's
location, and the SIM card's ID. Vehicle details are limited to model fields.
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_VEHICLE_INFO, CONF_VIN, DATA_COORDINATOR, DOMAIN

REDACTED = "**REDACTED**"

# Keys removed wherever they appear in the dashboard data.
_SENSITIVE_KEYS = {
    "vin",
    "imsi",
    "curposlat",
    "curposlon",
    "naviCurPosLat".lower(),
    "naviCurPosLon".lower(),
    "latitude",
    "longitude",
    "coordinate",
    "address",
    "email",
    "phone",
    "hidas_ident",
    "hidasid",
    "userid",
    # Account and session details, should any appear (options can hold the PIN).
    "pin",
    "password",
    "access_token",
    "refresh_token",
    "client_reg_key",
    "device_id",
    "session_id",
}

# Vehicle details kept; any other field is listed by name only.
_VEHICLE_FIELDS = (
    "ModelYear",
    "ModelGroupNameFriendly",
    "ModelCode",
    "ModelTrimTypeCode",
    "DivisionName",
    "TelematicsPlatform",
)


def _redact(value: Any, vin: str) -> Any:
    if isinstance(value, dict):
        return {
            key: REDACTED if str(key).lower() in _SENSITIVE_KEYS else _redact(item, vin)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, vin) for item in value]
    if isinstance(value, str) and vin:
        return re.sub(re.escape(vin), REDACTED, value, flags=re.IGNORECASE)
    return value


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    vin = str(entry.data.get(CONF_VIN) or "")
    vehicle = entry.data.get(CONF_VEHICLE_INFO) or {}
    coordinator = (hass.data.get(DOMAIN, {}).get(entry.entry_id) or {}).get(DATA_COORDINATOR)

    diagnostics: dict[str, Any] = {
        "vehicle": {key: vehicle.get(key) for key in _VEHICLE_FIELDS if key in vehicle},
        "vehicle_other_fields": sorted(key for key in vehicle if key not in _VEHICLE_FIELDS),
        "options": _redact(dict(entry.options), vin),
    }
    if coordinator is None:
        diagnostics["loaded"] = False
        return diagnostics

    progress = coordinator.command_progress
    diagnostics.update(
        loaded=True,
        dashboard_mode=coordinator.api.dashboard_mode,
        telematics_platform=coordinator.api.telematics_platform,
        last_update_success=coordinator.last_update_success,
        command_progress=None
        if progress is None
        else {
            "command": progress.command,
            "phase": progress.phase,
            "started": progress.started.isoformat(),
            "finished": progress.finished.isoformat() if progress.finished else None,
            "message": progress.message,
        },
        dashboard=_redact(coordinator.data, vin),
    )
    return diagnostics
