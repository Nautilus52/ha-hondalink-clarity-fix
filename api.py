from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import aiohttp

from .const import (
    API_BASE,
    APP_USER_AGENT,
    CLIENT_ID,
    CLIENT_SECRET,
    CONF_ACCESS_TOKEN,
    CONF_CLIENT_REG_KEY,
    CONF_COUNTRY,
    CONF_DEVICE_ID,
    CONF_EXPIRES_AT,
    CONF_HIDAS_IDENT,
    CONF_LANGUAGE,
    CONF_REFRESH_TOKEN,
    CONF_SESSION_ID,
    DASHBOARD_FILTER_SETS,
    DASHBOARD_MODE_CIG,
    DASHBOARD_MODE_EV,
    DEFAULT_COUNTRY,
    DEFAULT_LANGUAGE,
    DEFAULT_LOCK_COMMAND,
    DEFAULT_UNLOCK_COMMAND,
    DEVICE_DESCRIPTION,
    EV_DASHBOARD_PLATFORMS,
    GTC_APP_VERSION,
    GTC_BASE,
    GTC_SERVICE_KEY_SALT,
    HONDALINK_BUSINESS_ID,
    HONDALINK_SYSTEM_ID,
    HONDA_HEADER_VERSION,
    IDENTITY_BASE,
    LEGACY_LOCK_COMMAND,
    LEGACY_UNLOCK_COMMAND,
)

_LOGGER = logging.getLogger(__name__)

# Waits (seconds) before trying again when a connection could not be opened at
# all, for example because the DNS lookup failed. Nothing was sent, so trying
# again can't repeat a command.
CONNECT_RETRY_DELAYS = (5, 15, 30)


async def retry_unsent(call, delays: tuple[float, ...] = CONNECT_RETRY_DELAYS):
    """Await call(), again after each delay while the connection can't be opened."""
    for delay in (*delays, None):
        try:
            return await call()
        except aiohttp.ClientSSLError:
            raise  # a certificate problem won't go away by itself
        except aiohttp.ClientConnectorError as err:
            if delay is None:
                raise
            _LOGGER.debug("Could not connect to %s (%s); trying again in %s s", err.host, err, delay)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")

# Clarity remote commands, sent through the GTC backend's RegisterRemoteList.
# requestdata as the app builds it (mb0/e.F, hj/b.T1); confirmed on a 2021 Clarity.
CLARITY_REFRESH = "refresh"
CLARITY_CLIMATE_ON = "climate_on"
CLARITY_CLIMATE_OFF = "climate_off"
CLARITY_CHARGE_START = "charge_start"
CLARITY_CHARGE_STOP = "charge_stop"
# Settings changes. The charge schedule goes through RegisterRemoteList too
# (req_type charge_timer); the climate schedule has its own endpoint.
CLARITY_CHARGE_SCHEDULE = "charge_schedule"
CLARITY_CLIMATE_SCHEDULE = "climate_schedule"

# Name the dashboard's evStatus.commandStatusInfo.command uses for each one.
CLARITY_COMMAND_STATUS_NAMES = {
    CLARITY_REFRESH: "VEHICLE_STATUS",
    CLARITY_CLIMATE_ON: "START_AC",
    CLARITY_CLIMATE_OFF: "STOP_AC",
    CLARITY_CHARGE_START: "START_CHARGE",
    CLARITY_CHARGE_STOP: "STOP_CHARGE",
}

# Block of the RegisterRemoteList reply that carries result_substatus.
_CLARITY_RESULT_INFO = {
    CLARITY_REFRESH: "status_update_info",
    CLARITY_CLIMATE_ON: "start_acon_info",
    CLARITY_CLIMATE_OFF: "stop_acon_info",
    CLARITY_CHARGE_START: "start_charge_info",
    CLARITY_CHARGE_STOP: "stop_charge_info",
    CLARITY_CHARGE_SCHEDULE: "charge_timer_info",
}

# RegisterRemoteList result_status values the app treats as failures (dm/b.O0).
_GTC_FAILED_RESULT_STATUSES = ("100", "101", "102", "200", "304")
# AconTimerSettingUpdate: accepted, or refused (g30/b).
_GTC_ACCEPTED_RESULT_STATUSES = ("001", "010")
_GTC_REGISTER_REMOTE_LIST = "/api/GW/VinService/RegisterRemoteList"
_GTC_ACON_TIMER_UPDATE = "/api/GW/VinService/AconTimerSettingUpdate"


def clarity_requestdata(command: str, vin: str) -> dict[str, Any]:
    """requestdata for a Clarity remote command. Refresh is the app's Find My Car request."""
    if command == CLARITY_REFRESH:
        return {"rmt_request": {"req_type": "status_update", "set_notice": {"delivery": "on"}}}
    if command == CLARITY_CLIMATE_ON:
        return {"VIN": vin, "rmt_request": {"req_type": "start_acon", "set_start_acon": {"acon_type": "force"}}}
    req_type = {
        CLARITY_CLIMATE_OFF: "stop_acon",
        CLARITY_CHARGE_START: "start_charge",
        CLARITY_CHARGE_STOP: "stop_charge",
    }[command]
    return {"VIN": vin, "rmt_request": {"req_type": req_type}}


def gtc_service_key(now: datetime | None = None) -> str:
    day = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%d")
    return hashlib.sha256((GTC_SERVICE_KEY_SALT + day).encode()).hexdigest()

_DYNAMIC_BACKEND_ERROR_CODE = "0x01130009"
_INVALID_SCOPE_ERROR_CODE = "0001-01-1150"
# Gateway "invalid request" rejection. /CIG/dbd/latest returns it when the body
# does not match the vehicle's platform, e.g. a Clarity sent the CIG body
# instead of the evInfoRequest body (issue #4).
_INVALID_REQUEST_ERROR_CODE = "0001-01-1151"


class HondaLinkError(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        status: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error_code = error_code


class HondaLinkAuthError(HondaLinkError):
    pass


class HondaLinkCommandError(HondaLinkError):
    pass


class HondaLinkUnsupportedVehicleError(HondaLinkError):
    """The dashboard API rejected both the CIG and the EV (Clarity) request for this vehicle."""


@dataclass
class HondaLinkCommandResult:
    request_id: str | None
    response: dict[str, Any]


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lower_status(value: Any) -> str:
    return str(value or "").strip().lower()


def _is_dynamic_backend_error(err: Exception) -> bool:
    text = str(err)
    return _DYNAMIC_BACKEND_ERROR_CODE in text or "Dynamic backend host not specified" in text


def _is_invalid_scope_error(err: Exception) -> bool:
    text = str(err)
    return _INVALID_SCOPE_ERROR_CODE in text or "requested scope is invalid" in text.lower()


def _is_invalid_request_error(err: HondaLinkError) -> bool:
    if err.error_code:
        return err.error_code == _INVALID_REQUEST_ERROR_CODE
    return _INVALID_REQUEST_ERROR_CODE in str(err)


def _payload_error_code(payload: Any) -> str | None:
    """Return the gateway error code from any of the envelope shapes Honda uses."""
    if not isinstance(payload, dict):
        return None
    candidates = (
        payload.get("errorCode"),
        payload.get("ErrorCode"),
        (payload.get("responseBody") or {}).get("errorCode") if isinstance(payload.get("responseBody"), dict) else None,
        (payload.get("Header") or {}).get("ErrorCode") if isinstance(payload.get("Header"), dict) else None,
    )
    for code in candidates:
        if code not in (None, ""):
            return str(code)
    return None


def telematics_platform(vehicle_info: dict[str, Any] | None) -> str | None:
    """Return the vehicle record's TelematicsPlatform value (e.g. "MY21"), if any."""
    if not isinstance(vehicle_info, dict):
        return None
    value = vehicle_info.get("TelematicsPlatform")
    if value is None:
        return None
    return str(value).strip() or None


def _redact_payload(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in {
                "access_token",
                "refresh_token",
                "password",
                "pin",
                "client_reg_key",
            }:
                redacted[key] = "**REDACTED**"
            else:
                redacted[key] = _redact_payload(item)
        return redacted
    if isinstance(value, list):
        return [_redact_payload(item) for item in value]
    return value


class HondaLinkAPI:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        email: str,
        password: str,
        pin: str | None,
        vin: str | None = None,
        client_reg_key: str | None = None,
        access_token: str | None = None,
        refresh_token: str | None = None,
        expires_at: float | None = None,
        country: str = DEFAULT_COUNTRY,
        language: str = DEFAULT_LANGUAGE,
        hidas_ident: str | None = None,
        device_id: str | None = None,
        session_id: str | None = None,
        lock_command: str = DEFAULT_LOCK_COMMAND,
        unlock_command: str = DEFAULT_UNLOCK_COMMAND,
        telematics_platform: str | None = None,
    ) -> None:
        self.session = session
        self.email = email
        self.password = password
        self.pin = pin or ""
        self.vin = vin
        self.client_reg_key = client_reg_key
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.expires_at = expires_at or 0
        self.country = country or DEFAULT_COUNTRY
        self.language = language or DEFAULT_LANGUAGE
        self.hidas_ident = hidas_ident
        self.device_id = device_id or str(uuid.uuid4())
        self.session_id = session_id or str(uuid.uuid4())
        self.lock_command = lock_command or DEFAULT_LOCK_COMMAND
        self.unlock_command = unlock_command or DEFAULT_UNLOCK_COMMAND
        self.telematics_platform: str | None = None
        # Which /CIG/dbd/latest request this vehicle answers; None until known.
        self.dashboard_mode: str | None = None
        self.set_telematics_platform(telematics_platform)
        # One Clarity command at a time: each needs its own GTC session cookies.
        self._gtc_lock = asyncio.Lock()

    def set_telematics_platform(self, platform: str | None) -> None:
        self.telematics_platform = (platform or "").strip() or None
        if self.telematics_platform in EV_DASHBOARD_PLATFORMS:
            self.dashboard_mode = DASHBOARD_MODE_EV

    @property
    def ev_dashboard(self) -> bool:
        return self.dashboard_mode == DASHBOARD_MODE_EV

    def ev_dashboard_body(self) -> dict[str, Any]:
        """The body the HondaLink app sends for a Clarity (com.honda.common.utils.d1.a)."""
        if str(self.country).upper() == "CA":
            units = {"dist": "km", "temp": "C"}
        else:
            units = {"dist": "mile", "temp": "F"}
        return {"evInfoRequest": {"reqType": "all_info", "setUnit": units}}

    async def async_register_client(self) -> str:
        data = await self._request_identity(
            "POST",
            "/hidas/rs/client/register",
            data={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET},
        )
        try:
            self.client_reg_key = data["clientregistrationkey"]["client_reg_key"]
        except (KeyError, TypeError) as err:
            raise HondaLinkAuthError(f"Client registration failed: {_redact_payload(data)}") from err
        return self.client_reg_key

    async def async_login(self) -> None:
        if not self.client_reg_key:
            await self.async_register_client()

        data = await self._request_identity(
            "POST",
            "/hidas/rs/token/generate",
            data={
                "username": self.email,
                "password": self.password,
                "description": DEVICE_DESCRIPTION,
                "client_reg_key": self.client_reg_key,
            },
        )

        if data.get("request_status") != "success":
            raise HondaLinkAuthError(f"Login failed: {_redact_payload(data)}")

        token = data.get("token") or {}
        user = data.get("user") or {}
        access_token = token.get("access_token")
        if not access_token:
            raise HondaLinkAuthError(f"Login did not return access_token: {_redact_payload(data)}")

        self.access_token = access_token
        self.refresh_token = token.get("refresh_token")
        expires_in = int(token.get("expires_in") or 0)
        self.expires_at = time.time() + max(expires_in - 300, 60)
        self.country = user.get("country_code") or self.country or DEFAULT_COUNTRY
        self.language = user.get("language_code") or self.language or DEFAULT_LANGUAGE
        self.hidas_ident = user.get("hidas_ident") or self.hidas_ident

    async def async_ensure_login(self) -> None:
        if self.access_token and self.expires_at > time.time() and self.hidas_ident:
            return
        await self.async_login()

    def export_auth_data(self) -> dict[str, Any]:
        return {
            CONF_CLIENT_REG_KEY: self.client_reg_key,
            CONF_ACCESS_TOKEN: self.access_token,
            CONF_REFRESH_TOKEN: self.refresh_token,
            CONF_EXPIRES_AT: self.expires_at,
            CONF_COUNTRY: self.country,
            CONF_LANGUAGE: self.language,
            CONF_HIDAS_IDENT: self.hidas_ident,
            CONF_DEVICE_ID: self.device_id,
            CONF_SESSION_ID: self.session_id,
        }

    async def async_get_vehicles(self) -> list[dict[str, Any]]:
        data = await self._request_api("GET", "/REST/NGT/MyVehicle/1.0")
        if _lower_status(data.get("status")) not in ("success", ""):
            raise HondaLinkError(f"Vehicle lookup failed: {_redact_payload(data)}")
        vehicles = data.get("vehicleInfo") or []
        return vehicles if isinstance(vehicles, list) else []

    async def async_get_vehicle_by_vin(self, vin: str) -> dict[str, Any] | None:
        data = await self._request_api("GET", f"/REST/NGT/MyVehicle/1.0/{vin}")
        vehicles = data.get("vehicleInfo") or []
        if isinstance(vehicles, list) and vehicles:
            return vehicles[0]
        return None

    async def async_get_profile(self, vin: str) -> dict[str, Any]:
        return await self._request_api("GET", f"/REST/NGT/myProfile/1.0/{vin}")

    async def async_get_dashboard_latest(self, vin: str | None = None) -> dict[str, Any]:
        vin = vin or self.vin
        if not vin:
            raise HondaLinkError("VIN is required")
        if self.dashboard_mode == DASHBOARD_MODE_EV:
            order = (DASHBOARD_MODE_EV, DASHBOARD_MODE_CIG)
        else:
            order = (DASHBOARD_MODE_CIG, DASHBOARD_MODE_EV)
        rejection: HondaLinkError | None = None
        for mode in order:
            try:
                data = await self._request_dashboard_latest(vin, mode)
            except HondaLinkAuthError:
                raise
            except HondaLinkError as err:
                # 400 / 0001-01-1151 means this body does not fit the vehicle's
                # platform; try the other one once before giving up.
                if err.status == 400 and _is_invalid_request_error(err):
                    rejection = err
                    continue
                raise
            self.dashboard_mode = mode
            break
        else:
            if rejection is None:
                raise HondaLinkError("Dashboard request failed")
            raise HondaLinkUnsupportedVehicleError(
                str(rejection), status=rejection.status, error_code=rejection.error_code
            ) from rejection
        if _lower_status(data.get("status")) != "success":
            raise HondaLinkError(f"Dashboard request failed: {_redact_payload(data)}")
        return data

    async def _request_dashboard_latest(self, vin: str, mode: str) -> dict[str, Any]:
        if mode == DASHBOARD_MODE_EV:
            return await self._request_api(
                "POST",
                f"/REST/NGT/CIG/dbd/latest/{vin}",
                json_body=self.ev_dashboard_body(),
                bearer_token_header=True,
            )
        return await self._request_api(
            "POST",
            f"/REST/NGT/CIG/dbd/latest/{vin}",
            json_body={"fromDate": "", "toDate": ""},
        )

    async def async_request_dashboard_update(self, vin: str | None = None) -> HondaLinkCommandResult:
        vin = vin or self.vin
        if not vin:
            raise HondaLinkError("VIN is required")
        last_error: HondaLinkError | None = None
        for filters in DASHBOARD_FILTER_SETS:
            body: dict[str, Any] = {"device": vin}
            if filters:
                body["filters"] = filters
            try:
                data = await self._request_api(
                    "POST",
                    "/REST/NGT/CIG/dbd/async",
                    json_body=body,
                )
                break
            except HondaLinkError as err:
                if not _is_invalid_scope_error(err):
                    raise
                last_error = err
        else:
            if last_error:
                raise last_error
            raise HondaLinkError("Dashboard refresh request failed")

        response_body = data.get("responseBody") or {}
        request_id = response_body.get("cigServiceRequestId")
        status = _lower_status(data.get("status"))

        if status not in ("success", "in_progress", ""):
            message = response_body.get("errorMessage") or str(data)
            raise HondaLinkCommandError(message)

        if not request_id:
            return HondaLinkCommandResult(None, data)

        result = await self._poll_cig_result("dbd", request_id, timeout=60, poll_interval=3)
        return HondaLinkCommandResult(request_id, result)

    async def async_start_engine(self, *, extend: bool = False) -> HondaLinkCommandResult:
        return await self._async_cig_command(
            "eng",
            "srt",
            {"device": self._vin(), "pin": self._pin(), "extend": bool(extend)},
        )

    async def async_stop_engine(self) -> HondaLinkCommandResult:
        return await self._async_cig_command(
            "eng",
            "sop",
            {"device": self._vin(), "pin": self._pin(), "extend": False},
        )

    async def async_lock(self) -> HondaLinkCommandResult:
        body = {"device": self._vin(), "pin": self._pin()}
        if self.lock_command == DEFAULT_LOCK_COMMAND:
            body["delay"] = {"unit": "Minutes", "value": 2}
        try:
            return await self._async_cig_command("lk", self.lock_command, body)
        except HondaLinkCommandError as err:
            if self.lock_command != LEGACY_LOCK_COMMAND or not _is_dynamic_backend_error(err):
                raise
        return await self._async_cig_command(
            "lk",
            DEFAULT_LOCK_COMMAND,
            {"device": self._vin(), "pin": self._pin(), "delay": {"unit": "Minutes", "value": 2}},
        )

    async def async_unlock(self) -> HondaLinkCommandResult:
        try:
            return await self._async_cig_command(
                "lk",
                self.unlock_command,
                {"device": self._vin(), "pin": self._pin()},
            )
        except HondaLinkCommandError as err:
            if self.unlock_command != LEGACY_UNLOCK_COMMAND or not _is_dynamic_backend_error(err):
                raise
        return await self._async_cig_command(
            "lk",
            DEFAULT_UNLOCK_COMMAND,
            {"device": self._vin(), "pin": self._pin()},
        )

    async def async_horn(self) -> HondaLinkCommandResult:
        return await self._async_cig_command(
            "cfhl",
            "hrn",
            {"device": self._vin(), "pin": self._pin()},
        )

    async def async_lights(self) -> HondaLinkCommandResult:
        return await self._async_cig_command(
            "cfhl",
            "lgt",
            {"device": self._vin(), "pin": self._pin()},
        )

    async def async_stop_horn_lights(self) -> HondaLinkCommandResult:
        return await self._async_cig_command(
            "cfhl",
            "sop",
            {"device": self._vin(), "pin": self._pin()},
        )

    async def async_send_clarity_command(
        self, command: str, requestdata: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Send a Clarity remote command; returns once Honda's server has accepted it.

        The car carries it out afterwards. Its result shows up in the EV
        dashboard's evStatus.commandStatusInfo, which the coordinator polls.
        Raises HondaLinkCommandError if the server refuses the command.
        """
        vin = self._vin()
        if requestdata is None:
            requestdata = clarity_requestdata(command, vin)
        payload = await self._gtc_send(_GTC_REGISTER_REMOTE_LIST, vin, requestdata)

        rmt = payload.get("rmt_data") if isinstance(payload, dict) else None
        if not isinstance(rmt, dict):
            raise HondaLinkCommandError(f"Unexpected reply to the remote command: {_redact_payload(payload)}")
        result_status = str(rmt.get("result_status") or "")
        info = rmt.get(_CLARITY_RESULT_INFO[command])
        substatus = str(info.get("result_substatus") or "") if isinstance(info, dict) else ""
        if substatus == "plug_out":
            raise HondaLinkCommandError("The car isn't plugged in")
        if substatus == "running":
            raise HondaLinkCommandError("The car declined the command (it reported 'running')")
        if not result_status or result_status in _GTC_FAILED_RESULT_STATUSES:
            raise HondaLinkCommandError(f"HondaLink did not accept the command (result {result_status or 'missing'})")
        return rmt

    async def async_set_clarity_climate_schedule(self, acon_timer_request: dict[str, Any]) -> dict[str, Any]:
        """Save the Clarity's climate schedule (AconTimerSettingUpdate).

        Honda's server answers at once; the app then re-reads the dashboard's
        evStatus.acOnTimerInfo to confirm, and so does the coordinator.
        """
        vin = self._vin()
        payload = await self._gtc_send(
            _GTC_ACON_TIMER_UPDATE, vin, {"VIN": vin, "acon_timer_request": acon_timer_request}
        )
        data = payload.get("acon_timer_data") if isinstance(payload, dict) else None
        result_status = str(data.get("result_status") or "") if isinstance(data, dict) else ""
        if result_status not in _GTC_ACCEPTED_RESULT_STATUSES:
            raise HondaLinkCommandError(
                f"HondaLink did not accept the climate schedule (result {result_status or 'missing'})"
            )
        return data

    async def _gtc_send(self, path: str, vin: str, requestdata: dict[str, Any]) -> dict[str, Any]:
        """Handshake and POST one GTC request, logging in again once if the token was rejected."""
        async with self._gtc_lock:
            await self.async_ensure_login()
            try:
                return await retry_unsent(lambda: self._gtc_post(path, vin, requestdata))
            except HondaLinkAuthError as err:
                if err.status != 401:
                    raise
                _LOGGER.debug("HondaLink rejected the saved token for a remote command; logging in again")
                self.access_token = None
                self.client_reg_key = None
                await self.async_login()
                return await retry_unsent(lambda: self._gtc_post(path, vin, requestdata))

    async def _gtc_post(self, path: str, vin: str, requestdata: dict[str, Any]) -> dict[str, Any]:
        cookies = await self._gtc_handshake()
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": APP_USER_AGENT,
            "X-App-Id": "com.honda.hondalink.connect",
            "X-App-Version": GTC_APP_VERSION,
            "X-Device-Id": self.device_id,
            "X-Vin-Auth-Date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),  # noqa: DTZ005 - local time, as the app sends
            "X-Vin": vin,
            "BearerToken": self.access_token or "",
        }
        form = {"requestdata": json.dumps(requestdata, separators=(",", ":")), "VIN": vin}
        return await self._send(
            "POST",
            f"{GTC_BASE}{path}",
            headers=headers,
            data=form,
            cookies=cookies,
        )

    async def _gtc_handshake(self) -> dict[str, str]:
        """GET /api/VinServiceAuth; returns the session cookies (HICSESSIONKEY, AWSELB)."""
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": APP_USER_AGENT,
            "X-Service-Key": gtc_service_key(),
            "X-App-Id": "hondalink.android",
            "X-App-Version": "1.0",
            "X-Device-Id": self.device_id,
        }
        async with self.session.get(f"{GTC_BASE}/api/VinServiceAuth", headers=headers) as response:
            await response.read()
            if response.status != 200:
                raise HondaLinkCommandError(
                    f"HondaLink remote-command sign-in failed: HTTP {response.status}",
                    status=response.status,
                )
            return {name: morsel.value for name, morsel in response.cookies.items()}

    async def _async_cig_command(
        self,
        engine: str,
        command: str,
        body: dict[str, Any],
        *,
        timeout: int = 75,
        poll_interval: int = 3,
    ) -> HondaLinkCommandResult:
        try:
            data = await self._request_api(
                "POST",
                f"/REST/NGT/CIG/{engine}/async/{command}",
                json_body=body,
            )
        except HondaLinkError as err:
            raise HondaLinkCommandError(str(err)) from err
        response_body = data.get("responseBody") or {}
        request_id = response_body.get("cigServiceRequestId")
        status = _lower_status(data.get("status"))

        if status not in ("success", ""):
            message = response_body.get("errorMessage") or str(data)
            raise HondaLinkCommandError(message)

        if not request_id:
            return HondaLinkCommandResult(None, data)

        result = await self._poll_cig_result(engine, request_id, timeout, poll_interval)
        return HondaLinkCommandResult(request_id, result)

    async def _poll_cig_result(
        self,
        engine: str,
        request_id: str,
        timeout: int,
        poll_interval: int,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last_data: dict[str, Any] = {}

        while time.monotonic() < deadline:
            data = await self._request_api(
                "GET",
                f"/REST/NGT/CIG/{engine}/results/{request_id}",
            )
            last_data = data
            response_body = data.get("responseBody") or {}
            status = _lower_status(data.get("status") or response_body.get("status") or response_body.get("commandStatus"))

            if status in ("success", "completed", "complete", "ok"):
                return data
            if status in ("failure", "failed", "error"):
                message = response_body.get("errorMessage") or str(data)
                raise HondaLinkCommandError(message)

            await asyncio.sleep(poll_interval)

        raise HondaLinkCommandError(f"Command timed out waiting for completion: {last_data}")

    async def _request_identity(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{IDENTITY_BASE}{path}"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": APP_USER_AGENT,
        }
        return await self._send(method, url, headers=headers, data=data)

    async def _request_api(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        retry: bool = True,
        bearer_token_header: bool = False,
    ) -> dict[str, Any]:
        await self.async_ensure_login()
        url = f"{API_BASE}{path}"
        headers = self._api_headers(bearer_token_header=bearer_token_header)
        try:
            data = await self._send(method, url, headers=headers, json_body=json_body)
        except HondaLinkAuthError as err:
            if not retry or err.status != 401:
                raise
            # Honda stopped accepting the saved token before its saved expiry.
            # Without this, every setup retry reused the same dead token and
            # failed with "Request not authorized" until it expired. Start over
            # the way first setup does: new client registration, new login.
            _LOGGER.debug("HondaLink rejected the saved token (HTTP 401); logging in again")
            self.access_token = None
            self.client_reg_key = None
            await self.async_login()
            headers = self._api_headers(bearer_token_header=bearer_token_header)
            return await self._send(method, url, headers=headers, json_body=json_body)

        error_code = str((data.get("Header") or {}).get("ErrorCode") or "")
        if retry and error_code == "401":
            self.access_token = None
            await self.async_login()
            headers = self._api_headers(bearer_token_header=bearer_token_header)
            data = await self._send(method, url, headers=headers, json_body=json_body)

        return data

    async def _send(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        data: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        cookies: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        extra: dict[str, Any] = {"cookies": cookies} if cookies else {}
        async with self.session.request(
            method,
            url,
            headers=headers,
            data=data,
            json=json_body,
            **extra,
        ) as response:
            text = await response.text()
            try:
                payload = json.loads(text) if text else {}
            except json.JSONDecodeError as err:
                raise HondaLinkError(f"Invalid JSON from HondaLink: {response.status} {text}") from err

            error_code = _payload_error_code(payload)
            if response.status in (401, 403):
                raise HondaLinkAuthError(
                    f"HondaLink authorization failed: {_redact_payload(payload)}",
                    status=response.status,
                    error_code=error_code,
                )
            if response.status >= 400:
                raise HondaLinkError(
                    f"HondaLink request failed: HTTP {response.status} {_redact_payload(payload)}",
                    status=response.status,
                    error_code=error_code,
                )
            return payload

    def _api_headers(self, *, bearer_token_header: bool = False) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": APP_USER_AGENT,
            "hondaHeaderType.version": HONDA_HEADER_VERSION,
            "hondaHeaderType.messageId": str(uuid.uuid4()),
            "hondaHeaderType.siteId": self.client_reg_key or "",
            "hondaHeaderType.businessId": HONDALINK_BUSINESS_ID,
            "hondaHeaderType.systemId": HONDALINK_SYSTEM_ID,
            "hondaHeaderType.collectedTimestamp": utc_timestamp(),
            "hondaHeaderType.collectedTimeStamp": utc_timestamp(),
            "hondaHeaderType.clientType": "Mobile",
            "hondaHeaderType.deviceID": self.device_id,
            "hondaHeaderType.sessionID": self.session_id,
            "hondaHeaderType.country_code": self.country,
            "hondaHeaderType.language_code": self.language,
        }
        if self.hidas_ident:
            headers["hondaHeaderType.userId"] = self.hidas_ident
            headers["hondaHeaderType.hidasId"] = self.hidas_ident
        if bearer_token_header:
            # The app's Clarity dashboard client also sends the token in this header.
            headers["bearerToken"] = self.access_token or ""
        return headers

    def _vin(self) -> str:
        if not self.vin:
            raise HondaLinkCommandError("VIN is required")
        return self.vin

    def _pin(self) -> str:
        if not self.pin:
            raise HondaLinkCommandError("Remote PIN is required")
        return self.pin
