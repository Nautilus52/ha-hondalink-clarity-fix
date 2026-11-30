from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any


def get_path(data: dict[str, Any], path: str, default: Any = None) -> Any:
    cur: Any = data
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return default
        if cur is None:
            return default
    return cur


def status_body(data: dict[str, Any]) -> dict[str, Any]:
    body = data.get("responseBody")
    return body if isinstance(body, dict) else {}


def to_int(value: Any) -> int | None:
    try:
        if value in (None, "", "unknown"):
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def to_float(value: Any) -> float | None:
    try:
        if value in (None, "", "unknown"):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def first_path(data: dict[str, Any], paths: tuple[str, ...]) -> Any:
    for path in paths:
        value = get_path(data, path)
        if value not in (None, "", "unknown"):
            return value
    return None


def value_from_status_node(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    for key in (
        "status",
        "state",
        "condition",
        "value",
        "text",
        "displayValue",
        "message",
        "messageText",
        "statusText",
        "displayText",
        "description",
    ):
        item = value.get(key)
        if item not in (None, "", "unknown"):
            return value_from_status_node(item)
    return None


def find_12v_battery_status(data: dict[str, Any]) -> Any:
    warning_lamp_status = _find_12v_warning_lamp_status(data)
    if warning_lamp_status not in (None, "", "unknown"):
        return warning_lamp_status

    direct = first_path(
        data,
        (
            "12VBatteryStatus",
            "12VBattery.status",
            "12VBattery.value",
            "twelveVoltBatteryStatus",
            "twelveVoltBattery.status",
            "twelveVoltBattery.value",
            "auxBatteryStatus",
            "auxBattery.status",
            "auxBattery.value",
            "auxiliaryBatteryStatus",
            "auxiliaryBattery.status",
            "auxiliaryBattery.value",
            "battery12VStatus",
            "battery12V.status",
            "battery12V.value",
            "batteryStatus12V",
            "batteryVoltageStatus",
            "batteryStatus.batteryVoltageStatus",
            "batteryStatus.batteryChargeStatus",
            "batteryStatus.status",
            "batteryStatus.value",
        ),
    )
    if direct not in (None, "", "unknown"):
        return value_from_status_node(direct)
    text_status = _find_12v_text_status(data)
    if text_status not in (None, "", "unknown"):
        return text_status
    return _find_12v_battery_status(data)


def find_12v_battery_candidates(data: dict[str, Any]) -> dict[str, Any]:
    candidates: dict[str, Any] = {}
    _collect_12v_battery_candidates(data, "", candidates)
    return candidates


def leaf_paths(data: dict[str, Any], *, limit: int = 300) -> list[str]:
    paths: list[str] = []
    _collect_leaf_paths(data, "", paths, limit)
    return paths


def _find_12v_warning_lamp_status(data: dict[str, Any]) -> Any:
    for group in get_path(data, "warningLamps.data", []) or []:
        if not isinstance(group, dict):
            continue
        for message in group.get("messages", []) or []:
            if not isinstance(message, dict):
                continue
            text = " ".join(str(value) for value in message.values() if isinstance(value, str))
            text_lower = text.lower()
            has_12v = "12v" in text_lower or "12 v" in text_lower or "12 volt" in text_lower
            has_battery = "battery" in text_lower or "batt" in text_lower
            if has_12v and has_battery:
                return (
                    message.get("condition")
                    or message.get("status")
                    or message.get("state")
                    or message.get("value")
                    or message.get("message")
                    or message.get("messageText")
                    or message.get("text")
                    or "Detected"
                )
    return None


def _find_12v_text_status(value: Any) -> Any:
    if isinstance(value, dict):
        text = " ".join(str(item) for item in value.values() if isinstance(item, str))
        if _text_mentions_12v_battery(text):
            status = value_from_status_node(value)
            if status not in (None, "", "unknown") and not _text_mentions_12v_battery(str(status)):
                return status
            for key in (
                "normal",
                "ok",
                "active",
                "on",
                "off",
                "severity",
                "alertState",
                "lampState",
                "indicator",
                "available",
            ):
                item = value.get(key)
                if item not in (None, "", "unknown"):
                    return item
            return "Detected"
        for item in value.values():
            status = _find_12v_text_status(item)
            if status not in (None, "", "unknown"):
                return status
    elif isinstance(value, list):
        for item in value:
            status = _find_12v_text_status(item)
            if status not in (None, "", "unknown"):
                return status
    elif isinstance(value, str) and _text_mentions_12v_battery(value):
        return value
    return None


def _find_12v_battery_status(value: Any) -> Any:
    if isinstance(value, dict):
        for key, item in value.items():
            if _looks_like_12v_battery_key(str(key)):
                status = value_from_status_node(item)
                if status not in (None, "", "unknown"):
                    return status
            status = _find_12v_battery_status(item)
            if status not in (None, "", "unknown"):
                return status
    if isinstance(value, list):
        for item in value:
            status = _find_12v_battery_status(item)
            if status not in (None, "", "unknown"):
                return status
    return None


def _collect_12v_battery_candidates(value: Any, path: str, candidates: dict[str, Any]) -> None:
    if len(candidates) >= 20:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            item_path = f"{path}.{key}" if path else str(key)
            if _looks_like_12v_battery_key(str(key)) or (
                isinstance(item, str) and _text_mentions_12v_battery(item)
            ):
                candidate = value_from_status_node(item)
                candidates[item_path] = _attribute_safe_value(candidate if candidate is not None else item)
            _collect_12v_battery_candidates(item, item_path, candidates)
    elif isinstance(value, list):
        for index, item in enumerate(value[:20]):
            _collect_12v_battery_candidates(item, f"{path}.{index}" if path else str(index), candidates)


def _collect_leaf_paths(value: Any, path: str, paths: list[str], limit: int) -> None:
    if len(paths) >= limit:
        return
    if isinstance(value, dict):
        if not value and path:
            paths.append(path)
            return
        for key, item in value.items():
            item_path = f"{path}.{key}" if path else str(key)
            _collect_leaf_paths(item, item_path, paths, limit)
    elif isinstance(value, list):
        if not value and path:
            paths.append(path)
            return
        for index, item in enumerate(value[:20]):
            item_path = f"{path}.{index}" if path else str(index)
            _collect_leaf_paths(item, item_path, paths, limit)
    elif path:
        paths.append(path)


def _looks_like_12v_battery_key(key: str) -> bool:
    key_lower = key.lower()
    has_12v = "12v" in key_lower or "12_v" in key_lower or "twelvevolt" in key_lower or "twelve_volt" in key_lower
    has_battery = "battery" in key_lower or "batt" in key_lower
    has_voltage = "volt" in key_lower
    has_status = "status" in key_lower or "state" in key_lower or "condition" in key_lower
    has_aux = "aux" in key_lower or "auxiliary" in key_lower
    has_power_supply = "powersupply" in key_lower or "power_supply" in key_lower
    return (
        has_12v
        or (has_aux and (has_battery or has_voltage or has_status))
        or (has_battery and (has_status or has_voltage))
        or (has_voltage and has_status)
        or has_power_supply
    )


def _text_mentions_12v_battery(text: str) -> bool:
    text_lower = text.lower()
    has_12v = "12v" in text_lower or "12 v" in text_lower or "12 volt" in text_lower
    has_battery = "battery" in text_lower or "batt" in text_lower
    return has_12v and has_battery


def _attribute_safe_value(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        safe: dict[str, Any] = {}
        for key, item in list(value.items())[:10]:
            safe[str(key)] = _attribute_safe_value(item)
        return safe
    if isinstance(value, list):
        return [_attribute_safe_value(item) for item in value[:10]]
    return str(value)


def ev_info(body: dict[str, Any]) -> dict[str, Any]:
    """responseBody.evStatus.vehicleInfo from the EV (Clarity) dashboard, or {}."""
    info = get_path(body, "evStatus.vehicleInfo")
    return info if isinstance(info, dict) else {}


def has_ev_info(body: dict[str, Any]) -> bool:
    return bool(ev_info(body))


def _ev_node_valid(node: dict[str, Any]) -> bool:
    valid = node.get("valid", node.get("isvalid", True))
    return str(valid).strip().lower() not in ("false", "0", "no", "")


def ev_value(body: dict[str, Any], key: str) -> Any:
    """Value of an EV vehicleInfo field such as {"valid": true, "value": "32.0", "unit": "%"}.

    Returns None when the field is missing, flagged invalid, or empty.
    """
    node = ev_info(body).get(key)
    if isinstance(node, dict):
        if not _ev_node_valid(node):
            return None
        node = node.get("value")
    if node in (None, "", "unknown"):
        return None
    return node


def ev_unit(body: dict[str, Any], key: str) -> str | None:
    node = ev_info(body).get(key)
    if isinstance(node, dict) and node.get("unit"):
        return str(node["unit"]).strip()
    return None


def ev_flag(body: dict[str, Any], key: str, *, on: tuple[str, ...] = ("1",), off: tuple[str, ...] | None = None) -> bool | None:
    """Interpret an EV status code. `off=None` means anything not in `on` is off."""
    value = ev_value(body, key)
    if value is None:
        return None
    text = str(value).strip()
    if text in on:
        return True
    if off is None or text in off:
        return False
    return None


def ev_total_range(body: dict[str, Any]) -> float | None:
    total = to_float(ev_value(body, "totalRange"))
    if total is not None:
        return total
    ev_range = to_float(ev_value(body, "evRange"))
    gas_range = to_float(ev_value(body, "petRange"))
    if ev_range is None or gas_range is None:
        return None
    return ev_range + gas_range


def hhmm(value: Any) -> str | None:
    text = str(value or "").strip()
    if len(text) == 4 and text.isdigit():
        return f"{text[:2]}:{text[2:]}"
    return text or None


def parse_compact_utc(value: Any) -> datetime | None:
    """Parse EV vehicleInfo.updTime, e.g. "20261115161336" (UTC, per the app)."""
    text = str(value or "").strip()
    if len(text) != 14 or not text.isdigit():
        return None
    try:
        return datetime.strptime(text, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_iso_datetime(value: Any) -> datetime | None:
    if not value or value == "unknown":
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def dms_to_decimal(value: Any) -> float | None:
    if not value or value == "unknown":
        return None
    try:
        parts = str(value).split(",")
        if len(parts) != 3:
            return None
        degrees = float(parts[0])
        sign = -1 if degrees < 0 else 1
        minutes = float(parts[1])
        seconds = float(parts[2])
        return sign * (abs(degrees) + minutes / 60 + seconds / 3600)
    except (TypeError, ValueError):
        return None


def all_door_locks_locked(body: dict[str, Any]) -> bool | None:
    doors = get_path(body, "doorStatus", {})
    if not isinstance(doors, dict):
        return None
    states: list[str] = []
    for key in ("firstRowDriver", "firstRowPassenger", "secondRowDriver", "secondRowPassenger"):
        state = get_path(doors, f"{key}.lockState")
        if state:
            states.append(str(state))
    if not states:
        return None
    return all(state.lower() == "lock" for state in states)


def any_open_state(body: dict[str, Any], base: str, keys: list[str], state_key: str = "openState") -> bool | None:
    found = False
    for key in keys:
        value = get_path(body, f"{base}.{key}.{state_key}")
        if value is not None:
            found = True
            if str(value).lower() != "closed":
                return True
    return False if found else None


def any_light_on(body: dict[str, Any]) -> bool | None:
    lights = get_path(body, "lightStatus", {})
    if not isinstance(lights, dict):
        return None
    found = False
    for item in lights.values():
        if isinstance(item, dict) and "lightState" in item:
            found = True
            if str(item.get("lightState")).upper() != "OFF":
                return True
    return False if found else None


# --- Clarity schedules -------------------------------------------------------
# Times are stored in UTC as "HHMM"; "9999" means not set. The app shows them in
# the phone's time zone, converting with today's date (com.honda.common.utils.d1).

INVALID_SCHEDULE_TIME = "9999"
# The car stores the climate schedule time 30 minutes after the time the app
# shows and asks for (d1.u adds 30 minutes, d1.w subtracts them for display).
CLIMATE_SCHEDULE_SHIFT = timedelta(minutes=-30)

SCHEDULE_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_FIELDS = {day: f"item{day.capitalize()}" for day in SCHEDULE_DAYS}


def schedule_time_to_local(value: Any, tz: tzinfo, today: date, shift: timedelta = timedelta()) -> time | None:
    """Stored "HHMM" (UTC) to local time of day, plus shift; None if not set."""
    text = str(value or "").strip()
    if len(text) != 4 or not text.isdigit() or text == INVALID_SCHEDULE_TIME:
        return None
    hour, minute = int(text[:2]), int(text[2:])
    if hour > 23 or minute > 59:
        return None
    stored = datetime.combine(today, time(hour, minute), tzinfo=timezone.utc)
    return (stored.astimezone(tz) + shift).time().replace(second=0, microsecond=0)


def local_to_schedule_time(value: time, tz: tzinfo, today: date, shift: timedelta = timedelta()) -> str:
    """Local time of day to stored "HHMM" (UTC); the inverse of schedule_time_to_local."""
    local = datetime.combine(today, time(value.hour, value.minute), tzinfo=tz) - shift
    return local.astimezone(timezone.utc).strftime("%H%M")


def _raw_text(value: Any) -> str:
    return str(value).strip() if value not in (None, "") else ""


def charge_schedule(body: dict[str, Any], tz: tzinfo, today: date) -> dict[str, Any]:
    """The Clarity's daily charge schedule from the EV dashboard (vehicleInfo)."""
    start_raw = _raw_text(ev_value(body, "chargeStartTime1"))
    end_raw = _raw_text(ev_value(body, "chargeEndTime1"))
    setting = ev_value(body, "currentTimerSetting")
    mode = ev_value(body, "chargeMode1")
    return {
        "enabled": None if setting is None else str(setting) == "1",
        "start": schedule_time_to_local(start_raw, tz, today),
        "end": schedule_time_to_local(end_raw, tz, today),
        # chargeMode1 "0": charging ends when the battery is full; otherwise at the end time.
        "ends_when_full": None if mode is None else str(mode) == "0",
        "start_raw": start_raw,
        "end_raw": end_raw,
    }


def _on(value: Any) -> bool:
    return str(value or "").strip().lower() in ("on", "true", "1")


def climate_schedule_info(body: dict[str, Any]) -> dict[str, Any]:
    info = get_path(body, "evStatus.acOnTimerInfo")
    return info if isinstance(info, dict) else {}


def climate_schedule(body: dict[str, Any], tz: tzinfo, today: date) -> dict[str, Any]:
    """The Clarity's climate schedule from the EV dashboard (evStatus.acOnTimerInfo).

    The app uses one time ("weekday" program) and marks each chosen day "weekday".
    """
    info = climate_schedule_info(body)
    weekday = info.get("itemWeekday") if isinstance(info.get("itemWeekday"), dict) else {}
    week = info.get("acCurrentTimerWeek") if isinstance(info.get("acCurrentTimerWeek"), dict) else {}
    soc = info.get("acOnStartSOC") if isinstance(info.get("acOnStartSOC"), dict) else {}
    start_raw = _raw_text(weekday.get("startTime"))
    return {
        "available": bool(info),
        "enabled": _on(weekday.get("valid")) if weekday else None,
        "time": schedule_time_to_local(start_raw, tz, today, CLIMATE_SCHEDULE_SHIFT),
        "start_raw": start_raw,
        "days": {day: str(week.get(field) or "").lower() == "weekday" for day, field in _DAY_FIELDS.items()},
        "soc": soc,
    }


def climate_schedule_request(
    schedule: dict[str, Any], *, enabled: bool, start_raw: str, days: dict[str, bool]
) -> dict[str, Any]:
    """acon_timer_request as the app builds it (g30/b.u)."""
    soc = schedule.get("soc") or {}
    try:
        soc_value = int(float(soc.get("value")))
    except (TypeError, ValueError):
        soc_value = 0
    return {
        "acon_current_timer_week": {
            f"item_{day}": "weekday" if days.get(day) else "holiday" for day in SCHEDULE_DAYS
        },
        "acon_start_soc_condition": {
            "unit": soc.get("unit") or "%",
            "valid": "on" if _on(soc.get("valid")) else "off",
            "value": soc_value,
        },
        "item_holiday": {"start_time": start_raw, "valid": "off"},
        "item_weekday": {"start_time": start_raw, "valid": "on" if enabled else "off"},
    }


# chargeMode while charging, as the app labels it (tm/a): 0 = 120 V, 1 = 240 V, 2 = rapid.
_CHARGING_LEVELS = {"0": "level_1", "1": "level_2", "2": "dc_fast"}


def ev_charging_level(body: dict[str, Any]) -> str | None:
    if "chargeStatus" not in ev_info(body):
        return None
    if str(ev_value(body, "chargeStatus")) != "1":
        return "not_charging"
    return _CHARGING_LEVELS.get(str(ev_value(body, "chargeMode")))


def ev_time_to_full(body: dict[str, Any]) -> float | None:
    """Minutes until the battery is full, while charging.

    A 2021 Clarity sends {"unit": "114", "isvalid": true}: the number sits in
    "unit" and there is no "value". Take whichever of the two is a number.
    """
    if str(ev_value(body, "chargeStatus")) != "1":
        return None
    node = ev_info(body).get("timeToTargetSoc")
    if not isinstance(node, dict) or not _ev_node_valid(node):
        return None
    for key in ("value", "unit"):
        minutes = to_float(node.get(key))
        if minutes is not None and 0 <= minutes < 10000:
            return minutes
    return None
