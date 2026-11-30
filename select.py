"""Clarity schedule choices: when charging ends, and which days climate runs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import CLARITY_CHARGE_SCHEDULE, CLARITY_CLIMATE_SCHEDULE
from .const import DATA_COORDINATOR, DOMAIN
from .coordinator import HondaLinkDataUpdateCoordinator
from .entity import HondaLinkEntity
from .util import SCHEDULE_DAYS

CHARGE_ENDS_FULL = "full"
CHARGE_ENDS_END_TIME = "end_time"

# The app picks days one by one; these cover the common sets. "custom" shows a
# set made in the app and can't be chosen here.
DAYS_PRESETS: dict[str, tuple[str, ...]] = {
    "every_day": SCHEDULE_DAYS,
    "weekdays": ("mon", "tue", "wed", "thu", "fri"),
    "weekends": ("sat", "sun"),
}
DAYS_CUSTOM = "custom"


def _charge_ends(coordinator: HondaLinkDataUpdateCoordinator) -> str | None:
    full = coordinator.charge_schedule()["ends_when_full"]
    if full is None:
        return None
    return CHARGE_ENDS_FULL if full else CHARGE_ENDS_END_TIME


def _climate_days(coordinator: HondaLinkDataUpdateCoordinator) -> str | None:
    schedule = coordinator.climate_schedule()
    if not schedule["available"]:
        return None
    chosen = {day for day, on in schedule["days"].items() if on}
    for option, days in DAYS_PRESETS.items():
        if chosen == set(days):
            return option
    return DAYS_CUSTOM


async def _set_climate_days(coordinator: HondaLinkDataUpdateCoordinator, option: str) -> None:
    if option not in DAYS_PRESETS:
        raise HomeAssistantError("Choose Every day, Weekdays or Weekends; other sets of days can be made in the HondaLink app")
    chosen = DAYS_PRESETS[option]
    await coordinator.async_set_climate_schedule(days={day: day in chosen for day in SCHEDULE_DAYS})


@dataclass(frozen=True, kw_only=True)
class HondaLinkSelectDescription(SelectEntityDescription):
    value_fn: Callable[[HondaLinkDataUpdateCoordinator], str | None]
    set_fn: Callable[[HondaLinkDataUpdateCoordinator, str], Awaitable[None]]
    command: str


SELECTS: tuple[HondaLinkSelectDescription, ...] = (
    HondaLinkSelectDescription(
        key="charge_schedule_ends",
        translation_key="charge_schedule_ends",
        icon="mdi:battery-clock",
        options=[CHARGE_ENDS_FULL, CHARGE_ENDS_END_TIME],
        value_fn=_charge_ends,
        set_fn=lambda c, option: c.async_set_charge_schedule(ends_when_full=option == CHARGE_ENDS_FULL),
        command=CLARITY_CHARGE_SCHEDULE,
    ),
    HondaLinkSelectDescription(
        key="climate_schedule_days",
        translation_key="climate_schedule_days",
        icon="mdi:calendar-week",
        options=[*DAYS_PRESETS, DAYS_CUSTOM],
        value_fn=_climate_days,
        set_fn=_set_climate_days,
        command=CLARITY_CLIMATE_SCHEDULE,
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: HondaLinkDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    if not coordinator.ev_dashboard:
        return
    async_add_entities(HondaLinkSelect(coordinator, entry, description) for description in SELECTS)


class HondaLinkSelect(HondaLinkEntity, SelectEntity):
    entity_description: HondaLinkSelectDescription

    def __init__(self, coordinator: HondaLinkDataUpdateCoordinator, entry: ConfigEntry, description: HondaLinkSelectDescription) -> None:
        super().__init__(coordinator, entry, description.key)
        self.entity_description = description

    @property
    def current_option(self) -> str | None:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attributes: dict[str, Any] = {"waiting_for_car": self.coordinator.pending_command == self.entity_description.command}
        if self.entity_description.key == "climate_schedule_days":
            schedule = self.coordinator.climate_schedule()
            attributes["days"] = [day for day in SCHEDULE_DAYS if schedule["days"].get(day)]
        return attributes

    async def async_select_option(self, option: str) -> None:
        await self.entity_description.set_fn(self.coordinator, option)
