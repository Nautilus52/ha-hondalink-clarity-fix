from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
import logging
import socket
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    CLARITY_CHARGE_SCHEDULE,
    CLARITY_CHARGE_START,
    CLARITY_CLIMATE_SCHEDULE,
    CLARITY_COMMAND_STATUS_NAMES,
    CLARITY_REFRESH,
    HondaLinkAPI,
    HondaLinkCommandError,
    HondaLinkError,
    HondaLinkUnsupportedVehicleError,
    telematics_platform,
)
from .const import CONF_SCAN_INTERVAL, CONF_VEHICLE_INFO, CONF_VIN, DEFAULT_SCAN_INTERVAL, DOMAIN, GTC_BASE
from .util import (
    CLIMATE_SCHEDULE_SHIFT,
    SCHEDULE_DAYS,
    charge_schedule as read_charge_schedule,
    climate_schedule as read_climate_schedule,
    climate_schedule_request,
    ev_value,
    get_path,
    local_to_schedule_time,
    status_body,
)

_LOGGER = logging.getLogger(__name__)

# After Honda accepts a Clarity command, read the dashboard this often (seconds,
# as the app does) until the car reports success or failure: about 3 minutes.
COMMAND_POLL_INTERVAL = 10
COMMAND_POLL_LIMIT = 18

# Fired when a Clarity command finishes: data entry_id, command, result
# (success, failure or timeout). Useful for phone notifications.
EVENT_COMMAND_RESULT = f"{DOMAIN}_command_result"

# How often to look up the Clarity command server's name in the background, so
# DNS caches on the network (Pi-hole keeps expired answers for an hour by
# default) still have it when a command is sent. A cold lookup can take longer
# than Home Assistant waits.
DNS_WARM_INTERVAL = timedelta(minutes=10)
DNS_WARM_TIMEOUT = 30  # seconds


async def lookup_host(host: str) -> None:
    await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)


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
        self._dns_warmed: datetime | None = None
        self._dns_task: asyncio.Task | None = None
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
        if self.ev_dashboard:
            self._async_schedule_dns_warm()
        return data

    @callback
    def _async_schedule_dns_warm(self) -> None:
        now = dt_util.utcnow()
        if self._dns_task is not None and not self._dns_task.done():
            return
        if self._dns_warmed is not None and now - self._dns_warmed < DNS_WARM_INTERVAL:
            return
        self._dns_warmed = now
        self._dns_task = self.entry.async_create_background_task(
            self.hass, self._async_warm_dns(), f"{DOMAIN} DNS lookup {self.vin[-6:]}"
        )

    async def _async_warm_dns(self) -> None:
        host = urlsplit(GTC_BASE).hostname or ""
        try:
            await asyncio.wait_for(lookup_host(host), DNS_WARM_TIMEOUT)
        except Exception as err:  # noqa: BLE001 - background warm-up must never fail loudly
            # Only a cache warm-up: a command will look the name up again anyway.
            _LOGGER.debug("Background DNS lookup of %s failed: %s", host, err)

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

    # --- Clarity commands ---------------------------------------------------

    async def async_clarity_command(self, command: str) -> None:
        """Send a Clarity remote command, then follow the car's answer in the background."""

        def prepare(body: dict[str, Any]) -> tuple[Callable[[], Awaitable[Any]], Callable[[dict[str, Any]], str | None]]:
            if command == CLARITY_CHARGE_START and str(ev_value(body, "plugStatus") or "0") == "0":
                raise HomeAssistantError("The car isn't plugged in")
            check = self._car_result_check(CLARITY_COMMAND_STATUS_NAMES[command], ev_value(body, "updTime"))
            return (lambda: self.api.async_send_clarity_command(command)), check

        await self._async_run_command(command, prepare)

    def charge_schedule(self) -> dict[str, Any]:
        return read_charge_schedule(status_body(self.data or {}), dt_util.get_default_time_zone(), dt_util.now().date())

    def climate_schedule(self) -> dict[str, Any]:
        return read_climate_schedule(status_body(self.data or {}), dt_util.get_default_time_zone(), dt_util.now().date())

    async def async_set_charge_schedule(
        self,
        *,
        enabled: bool | None = None,
        start: time | None = None,
        end: time | None = None,
        ends_when_full: bool | None = None,
    ) -> None:
        """Change the daily charge schedule; unchanged parts keep their current values."""

        def prepare(body: dict[str, Any]):
            tz, today = dt_util.get_default_time_zone(), dt_util.now().date()
            current = read_charge_schedule(body, tz, today)
            new_enabled = bool(current["enabled"]) if enabled is None else enabled
            full = bool(current["ends_when_full"]) if ends_when_full is None else ends_when_full
            start_raw = local_to_schedule_time(start, tz, today) if start else current["start_raw"]
            end_raw = local_to_schedule_time(end, tz, today) if end else current["end_raw"]
            new_start = start or current["start"]
            new_end = end or current["end"]
            if new_enabled and new_start is None:
                raise HomeAssistantError("Set the charge schedule's start time first")
            if new_enabled and not full and new_end is None:
                raise HomeAssistantError("Set the charge schedule's end time first")
            if not full and new_start is not None and new_start == new_end:
                raise HomeAssistantError("The start and end times can't be the same")
            requestdata = {
                "VIN": self.vin,
                "rmt_request": {
                    "req_type": "charge_timer",
                    "set_charge_timer": {
                        "current_timer_setting": "timer" if new_enabled else "off",
                        "item_timer": {"start_time": start_raw, "end_time": end_raw, "mode": "full" if full else "time"},
                    },
                },
            }
            # The car reports the change as SET_TIMER_ON or SET_TIMER_OFF (dm/b).
            check = self._car_result_check(
                "SET_TIMER_ON" if new_enabled else "SET_TIMER_OFF", ev_value(body, "updTime")
            )
            return (lambda: self.api.async_send_clarity_command(CLARITY_CHARGE_SCHEDULE, requestdata)), check

        await self._async_run_command(CLARITY_CHARGE_SCHEDULE, prepare)

    async def async_set_climate_schedule(
        self,
        *,
        enabled: bool | None = None,
        start: time | None = None,
        days: dict[str, bool] | None = None,
    ) -> None:
        """Change the climate schedule (one time, chosen days); unchanged parts are kept."""

        def prepare(body: dict[str, Any]):
            tz, today = dt_util.get_default_time_zone(), dt_util.now().date()
            current = read_climate_schedule(body, tz, today)
            if not current["available"]:
                raise HomeAssistantError("Honda hasn't reported a climate schedule for this car")
            new_enabled = bool(current["enabled"]) if enabled is None else enabled
            new_days = {**current["days"], **(days or {})}
            start_raw = (
                local_to_schedule_time(start, tz, today, CLIMATE_SCHEDULE_SHIFT) if start else current["start_raw"]
            )
            if new_enabled and (start or current["time"]) is None:
                raise HomeAssistantError("Set the climate schedule's time first")
            if new_enabled and not any(new_days.values()):
                raise HomeAssistantError("Pick at least one day for the climate schedule")
            request = climate_schedule_request(current, enabled=new_enabled, start_raw=start_raw, days=new_days)

            def check(data: dict[str, Any]) -> str | None:
                # Confirmed when the dashboard shows what was sent, as the app checks.
                saved = read_climate_schedule(status_body(data), tz, today)
                matches = saved["enabled"] == new_enabled and (
                    not new_enabled
                    or (saved["start_raw"] == start_raw and all(saved["days"][d] == bool(new_days[d]) for d in SCHEDULE_DAYS))
                )
                return "success" if matches else None

            return (lambda: self.api.async_set_clarity_climate_schedule(request)), check

        await self._async_run_command(CLARITY_CLIMATE_SCHEDULE, prepare)

    def _car_result_check(self, status_name: str, updated_before: Any) -> Callable[[dict[str, Any]], str | None]:
        """Result of a command as the car reports it in evStatus.commandStatusInfo."""
        seen_running = False

        def check(data: dict[str, Any]) -> str | None:
            nonlocal seen_running
            body = status_body(data)
            info = get_path(body, "evStatus.commandStatusInfo")
            if not isinstance(info, dict) or info.get("command") != status_name:
                return None
            state = str(info.get("remoteControlResult") or "").lower()
            if state == "running":
                seen_running = True
                return None
            # A finished result only counts once it belongs to this command, not
            # an earlier one of the same kind: it was running, or the car reported in.
            if state in ("success", "failure") and (seen_running or ev_value(body, "updTime") != updated_before):
                return state
            return None

        return check

    async def _async_run_command(self, command: str, prepare) -> None:
        """Send one Clarity command and follow it; prepare(body) returns (send, check).

        prepare runs on a fresh copy of Honda's data and may raise
        HomeAssistantError to refuse (e.g. not plugged in). send() returns when
        Honda's server has accepted the command; check(data) then returns
        "success" or "failure" once the dashboard shows the outcome.
        """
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
            send, check = prepare(status_body(self.data or {}))
            await send()
        except BaseException as err:
            # Whatever went wrong, the command is not pending any more.
            if isinstance(err, (HondaLinkError, HomeAssistantError)):
                message = str(err)
            elif isinstance(err, aiohttp.ClientConnectorDNSError):
                message = (
                    f"Home Assistant could not look up {err.host} (DNS), even after trying again. "
                    "Check Home Assistant's network and DNS settings"
                )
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
            self._async_follow_command(command, check),
            f"{DOMAIN} {command} {self.vin[-6:]}",
        )

    async def _async_follow_command(self, command: str, check: Callable[[dict[str, Any]], str | None]) -> None:
        result = PHASE_TIMEOUT
        try:
            for _ in range(COMMAND_POLL_LIMIT):
                await asyncio.sleep(COMMAND_POLL_INTERVAL)
                try:
                    data = await self.api.async_get_dashboard_latest(self.vin)
                except (HondaLinkError, aiohttp.ClientError, TimeoutError) as err:
                    _LOGGER.debug("Dashboard read while waiting for %s failed: %s", command, err)
                    continue
                self.async_set_updated_data(data)
                outcome = check(data)
                if outcome is not None:
                    result = outcome
                    break
        finally:
            # Also on unload (cancelled): the command is no longer being followed.
            self._async_set_phase(result)
        if result == PHASE_FAILURE:
            _LOGGER.warning("The car reported that the %s command failed", command)
        elif result == PHASE_TIMEOUT:
            _LOGGER.warning("No confirmation of the %s command within %s seconds", command, COMMAND_POLL_INTERVAL * COMMAND_POLL_LIMIT)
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
