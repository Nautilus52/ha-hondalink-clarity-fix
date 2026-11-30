"""Clarity controls as switches: remote climate, charging, and the two schedules.

Each switch shows only what Honda reports, so it changes once the car (or, for
the climate schedule, Honda's server) has actually done it. While a command is
on its way, the waiting_for_car attribute is true; the Last remote command
sensor shows its progress.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import (
    CLARITY_CHARGE_SCHEDULE,
    CLARITY_CHARGE_START,
    CLARITY_CHARGE_STOP,
    CLARITY_CLIMATE_OFF,
    CLARITY_CLIMATE_ON,
    CLARITY_CLIMATE_SCHEDULE,
)
from .const import DATA_COORDINATOR, DOMAIN
from .coordinator import HondaLinkDataUpdateCoordinator
from .entity import HondaLinkEntity
from .util import ev_value, status_body


def _reported(key: str) -> Callable[[HondaLinkDataUpdateCoordinator], bool | None]:
    def value(coordinator: HondaLinkDataUpdateCoordinator) -> bool | None:
        reported = ev_value(status_body(coordinator.data or {}), key)
        return None if reported is None else str(reported) == "1"

    return value


@dataclass(frozen=True, kw_only=True)
class HondaLinkSwitchDescription(SwitchEntityDescription):
    value_fn: Callable[[HondaLinkDataUpdateCoordinator], bool | None]
    set_fn: Callable[[HondaLinkDataUpdateCoordinator, bool], Awaitable[None]]
    # Commands that count as "this switch is waiting for the car".
    commands: tuple[str, ...]


SWITCHES: tuple[HondaLinkSwitchDescription, ...] = (
    HondaLinkSwitchDescription(
        key="climate",
        translation_key="climate",
        icon="mdi:fan",
        value_fn=_reported("acStatus"),
        set_fn=lambda c, on: c.async_clarity_command(CLARITY_CLIMATE_ON if on else CLARITY_CLIMATE_OFF),
        commands=(CLARITY_CLIMATE_ON, CLARITY_CLIMATE_OFF),
    ),
    HondaLinkSwitchDescription(
        key="charging_control",
        translation_key="charging_control",
        icon="mdi:ev-station",
        value_fn=_reported("chargeStatus"),
        set_fn=lambda c, on: c.async_clarity_command(CLARITY_CHARGE_START if on else CLARITY_CHARGE_STOP),
        commands=(CLARITY_CHARGE_START, CLARITY_CHARGE_STOP),
    ),
    HondaLinkSwitchDescription(
        key="charge_schedule",
        translation_key="charge_schedule",
        icon="mdi:calendar-clock",
        value_fn=lambda c: c.charge_schedule()["enabled"],
        set_fn=lambda c, on: c.async_set_charge_schedule(enabled=on),
        commands=(CLARITY_CHARGE_SCHEDULE,),
    ),
    HondaLinkSwitchDescription(
        key="climate_schedule",
        translation_key="climate_schedule",
        icon="mdi:calendar-clock",
        value_fn=lambda c: c.climate_schedule()["enabled"],
        set_fn=lambda c, on: c.async_set_climate_schedule(enabled=on),
        commands=(CLARITY_CLIMATE_SCHEDULE,),
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: HondaLinkDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    if not coordinator.ev_dashboard:
        # Other vehicles' climate and charging commands use different requests.
        return
    async_add_entities(HondaLinkSwitch(coordinator, entry, description) for description in SWITCHES)


class HondaLinkSwitch(HondaLinkEntity, SwitchEntity):
    entity_description: HondaLinkSwitchDescription

    def __init__(self, coordinator: HondaLinkDataUpdateCoordinator, entry: ConfigEntry, description: HondaLinkSwitchDescription) -> None:
        super().__init__(coordinator, entry, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"waiting_for_car": self.coordinator.pending_command in self.entity_description.commands}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.entity_description.set_fn(self.coordinator, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.entity_description.set_fn(self.coordinator, False)
