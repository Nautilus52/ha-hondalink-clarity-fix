from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    CLARITY_CHARGE_START,
    CLARITY_COMMAND_STATUS_NAMES,
    CLARITY_REFRESH,
    HondaLinkAPI,
    HondaLinkCommandError,
    HondaLinkError,
    HondaLinkUnsupportedVehicleError,
    telematics_platform,
)
from .const import CONF_SCAN_INTERVAL, CONF_VEHICLE_INFO, CONF_VIN, DEFAULT_SCAN_INTERVAL, DOMAIN
from .util import ev_value, get_path, status_body

_LOGGER = logging.getLogger(__name__)

# After Honda accepts a Clarity command, read the dashboard this often (seconds,
# as the app does) until the car reports success or failure: about 3 minutes.
COMMAND_POLL_INTERVAL = 10
COMMAND_POLL_LIMIT = 18

# Fired when a Clarity command finishes: data entry_id, command, result
# (success, failure or timeout). Useful for phone notifications.
EVENT_COMMAND_RESULT = f"{DOMAIN}_command_result"

# Phases of a Clarity command sent from Home Assistant.
PHASE_SENDING = "sending"  # on its way to Honda's server
PHASE_WAITING = "waiting"  # accepted by Honda, waiting for the car's answer
PHASE_SUCCESS = "success"
PHASE_FAILURE = "failure"  # the car reported failure
PHASE_TIMEOUT = "timeout"  # the car did not answer
PHASE_REJECTED = "rejected"  # not sent, or refused by Honda's server
ACTIVE_PHASES = (PHASE_SENDING, PHASE_WAITING)


@dataclass
class CommandProgress:
    command: str
    phase: str
    started: datetime
    finished: datetime | None = None
    message: str | None = None


def command_report(data: dict[str, Any] | None) -> tuple[Any, Any]:
    """Honda's evStatus.commandStatusInfo as (command, remoteControlResult)."""
    info = get_path(status_body(data or {}), "evStatus.commandStatusInfo")
    if not isinstance(info, dict):
        return None, None
    return info.get("command"), info.get("remoteControlResult")


def unsupported_vehicle_message(vehicle_info: dict[str, Any] | None) -> str:
    vehicle_info = vehicle_info or {}
    platform = telematics_platform(vehicle_info) or "not reported"
    name = " ".join(
        str(part)
        for part in (
            vehicle_info.get("ModelYear"),
            vehicle_info.get("ModelGroupNameFriendly") or vehicle_info.get("ModelCode") or "vehicle",
        )
        if part
    )
    return (
        f"Honda's dashboard API rejected both the standard and the EV (Clarity) "
        f"dashboard request for this {name} (TelematicsPlatform: {platform}, error "
        "0001-01-1151). This vehicle's telematics platform is not supported yet. "
        "See https://github.com/daviddelahoz/ha-hondalink/issues/4"
    )


class HondaLinkDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: HondaLinkAPI) -> None:
        self.api = api
        self.entry = entry
        self.vin = entry.data[CONF_VIN]
        self.vehicle_info: dict[str, Any] = entry.data.get(CONF_VEHICLE_INFO) or {}
        # Last Clarity command sent from Home Assistant, and Honda's report of the
        # latest command when it finished (to notice later commands from the app).
        self.command_progress: CommandProgress | None = None
        self.command_report_at_finish: tuple[Any, Any] | None = None
        interval = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        super().__init__(
            hass,
            logging.getLogger(__name__),
            name=f"{DOMAIN}-{self.vin}",
            update_interval=timedelta(minutes=interval),
        )

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self.api.async_get_dashboard_latest(self.vin)
        except HondaLinkUnsupportedVehicleError as err:
            # Permanent: stop Home Assistant from retrying setup forever.
            _LOGGER.debug("Dashboard request rejected as unsupported: %s", err)
            raise ConfigEntryError(unsupported_vehicle_message(self.vehicle_info)) from err
        except HondaLinkError as err:
            raise UpdateFailed(str(err)) from err
        self._async_save_auth()
        return data

    @callback
    def _async_save_auth(self) -> None:
        """Store a token obtained by a re-login, so a restart does not reuse the old one."""
        auth = self.api.export_auth_data()
        if any(self.entry.data.get(key) != value for key, value in auth.items()):
            self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, **auth})

    @property
    def ev_dashboard(self) -> bool:
        """True for vehicles served by the EV (Clarity) dashboard request."""
        return self.api.ev_dashboard

    async def async_force_refresh(self) -> None:
        if self.ev_dashboard:
            # Ask the car itself for fresh data and its location (the app's Find My Car).
            await self.async_clarity_command(CLARITY_REFRESH)
            return
        try:
            await self.api.async_request_dashboard_update(self.vin)
        except HondaLinkCommandError as err:
            _LOGGER.warning("HondaLink live dashboard refresh request failed: %s", err)
        except HondaLinkError as err:
            _LOGGER.warning("HondaLink live dashboard refresh request failed: %s", err)
        await self.async_refresh()

    @property
    def pending_command(self) -> str | None:
        """Clarity command on its way to the car, if any (one at a time)."""
        progress = self.command_progress
        return progress.command if progress and progress.phase in ACTIVE_PHASES else None

    @callback
    def _async_set_phase(self, phase: str, message: str | None = None) -> None:
        progress = self.command_progress
        if progress is None:
            return
        progress.phase = phase
        progress.message = message
        if phase not in ACTIVE_PHASES:
            progress.finished = dt_util.utcnow()
            self.command_report_at_finish = command_report(self.data)
        self.async_update_listeners()

    async def async_clarity_command(self, command: str) -> None:
        """Send a Clarity remote command, then follow the car's answer in the background."""
        if not self.ev_dashboard:
            raise HomeAssistantError("This command is only available for the Clarity")
        if self.pending_command is not None:
            raise HomeAssistantError("Still waiting for the car to answer the previous command")
        self.command_progress = CommandProgress(command, PHASE_SENDING, dt_util.utcnow())
        self.async_update_listeners()
        try:
            # Start from Honda's current copy, so an older result of the same
            # command can't be mistaken for this one's.
            try:
                self.async_set_updated_data(await self.api.async_get_dashboard_latest(self.vin))
            except (HondaLinkError, aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.debug("Dashboard read before %s failed: %s", command, err)
            body = status_body(self.data or {})
            if command == CLARITY_CHARGE_START and str(ev_value(body, "plugStatus") or "0") == "0":
                raise HomeAssistantError("The car isn't plugged in")
            updated_before = ev_value(body, "updTime")
            await self.api.async_send_clarity_command(command)
        except BaseException as err:
            # Whatever went wrong, the command is not pending any more.
            if isinstance(err, (HondaLinkError, HomeAssistantError)):
                message = str(err)
            elif isinstance(err, (aiohttp.ClientError, TimeoutError)):
                message = f"Could not reach HondaLink: {err}"
            else:
                message = "Not sent"
            self._async_set_phase(PHASE_REJECTED, message)
            if isinstance(err, HomeAssistantError):
                raise
            if isinstance(err, (HondaLinkError, aiohttp.ClientError, TimeoutError)):
                raise HomeAssistantError(message) from err
            raise
        self._async_set_phase(PHASE_WAITING)
        self.entry.async_create_background_task(
            self.hass,
            self._async_follow_command(command, updated_before),
            f"{DOMAIN} {command} {self.vin[-6:]}",
        )

    async def _async_follow_command(self, command: str, updated_before: Any) -> None:
        expected = CLARITY_COMMAND_STATUS_NAMES[command]
        result = "timeout"
        seen_running = False
        try:
            for _ in range(COMMAND_POLL_LIMIT):
                await asyncio.sleep(COMMAND_POLL_INTERVAL)
                try:
                    data = await self.api.async_get_dashboard_latest(self.vin)
                except (HondaLinkError, aiohttp.ClientError, TimeoutError) as err:
                    _LOGGER.debug("Dashboard read while waiting for %s failed: %s", command, err)
                    continue
                self.async_set_updated_data(data)
                body = status_body(data)
                info = get_path(body, "evStatus.commandStatusInfo")
                if not isinstance(info, dict) or info.get("command") != expected:
                    continue
                state = str(info.get("remoteControlResult") or "").lower()
                if state == "running":
                    seen_running = True
                # A finished result only counts once it belongs to this command, not
                # an earlier one of the same kind: it was running, or the car reported in.
                elif state in ("success", "failure") and (
                    seen_running or ev_value(body, "updTime") != updated_before
                ):
                    result = state
                    break
        finally:
            # Also on unload (cancelled): the command is no longer being followed.
            self._async_set_phase(result)
        if result == "failure":
            _LOGGER.warning("The car reported that the %s command failed", command)
        elif result == "timeout":
            _LOGGER.warning("The car did not answer the %s command within %s seconds", command, COMMAND_POLL_INTERVAL * COMMAND_POLL_LIMIT)
        self.hass.bus.async_fire(
            EVENT_COMMAND_RESULT,
            {"entry_id": self.entry.entry_id, "command": command, "result": result},
        )

    async def async_start_engine(self) -> None:
        await self._run_command(self.api.async_start_engine)

    async def async_stop_engine(self) -> None:
        await self._run_command(self.api.async_stop_engine)

    async def async_lock(self) -> None:
        await self._run_command(self.api.async_lock)

    async def async_unlock(self) -> None:
        await self._run_command(self.api.async_unlock)

    async def async_horn(self) -> None:
        await self._run_command(self.api.async_horn)

    async def async_lights(self) -> None:
        await self._run_command(self.api.async_lights)

    async def async_stop_horn_lights(self) -> None:
        await self._run_command(self.api.async_stop_horn_lights)

    async def _run_command(self, command) -> None:
        try:
            await command()
        except HondaLinkCommandError as err:
            raise HomeAssistantError(str(err)) from err
        await self.async_request_refresh()
