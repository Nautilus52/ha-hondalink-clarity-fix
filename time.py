"""Clarity schedule times, in Home Assistant's time zone.

Honda stores them in UTC; see util.schedule_time_to_local. The climate schedule
time is the one the HondaLink app shows (the car stores it 30 minutes later).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import time
from typing import Any

from homeassistant.components.time import TimeEntity, TimeEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import CLARITY_CHARGE_SCHEDULE, CLARITY_CLIMATE_SCHEDULE
from .const import DATA_COORDINATOR, DOMAIN
from .coordinator import HondaLinkDataUpdateCoordinator
from .entity import HondaLinkEntity


@dataclass(frozen=True, kw_only=True)
class HondaLinkTimeDescription(TimeEntityDescription):
    value_fn: Callable[[HondaLinkDataUpdateCoordinator], time | None]
    set_fn: Callable[[HondaLinkDataUpdateCoordinator, time], Awaitable[None]]
    command: str


TIMES: tuple[HondaLinkTimeDescription, ...] = (
    HondaLinkTimeDescription(
        key="charge_schedule_start",
        translation_key="charge_schedule_start",
        icon="mdi:clock-start",
        value_fn=lambda c: c.charge_schedule()["start"],
        set_fn=lambda c, value: c.async_set_charge_schedule(start=value),
        command=CLARITY_CHARGE_SCHEDULE,
    ),
    HondaLinkTimeDescription(
        key="charge_schedule_end",
        translation_key="charge_schedule_end",
        icon="mdi:clock-end",
        value_fn=lambda c: c.charge_schedule()["end"],
        set_fn=lambda c, value: c.async_set_charge_schedule(end=value),
        command=CLARITY_CHARGE_SCHEDULE,
    ),
    HondaLinkTimeDescription(
        key="climate_schedule_time",
        translation_key="climate_schedule_time",
        icon="mdi:clock-outline",
        value_fn=lambda c: c.climate_schedule()["time"],
        set_fn=lambda c, value: c.async_set_climate_schedule(start=value),
        command=CLARITY_CLIMATE_SCHEDULE,
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: HondaLinkDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    if not coordinator.ev_dashboard:
        return
    async_add_entities(HondaLinkTime(coordinator, entry, description) for description in TIMES)


class HondaLinkTime(HondaLinkEntity, TimeEntity):
    entity_description: HondaLinkTimeDescription

    def __init__(self, coordinator: HondaLinkDataUpdateCoordinator, entry: ConfigEntry, description: HondaLinkTimeDescription) -> None:
        super().__init__(coordinator, entry, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> time | None:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"waiting_for_car": self.coordinator.pending_command == self.entity_description.command}

    async def async_set_value(self, value: time) -> None:
        await self.entity_description.set_fn(self.coordinator, value)
