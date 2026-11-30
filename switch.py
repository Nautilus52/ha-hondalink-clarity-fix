"""Clarity remote climate and charging, as switches.

Each switch shows what the car last reported (acStatus, chargeStatus). While a
command is on its way to the car, it shows the requested state instead; if the
car then reports failure, it falls back to the reported state.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import (
    CLARITY_CHARGE_START,
    CLARITY_CHARGE_STOP,
    CLARITY_CLIMATE_OFF,
    CLARITY_CLIMATE_ON,
)
from .const import DATA_COORDINATOR, DOMAIN
from .coordinator import HondaLinkDataUpdateCoordinator
from .entity import HondaLinkEntity
from .util import ev_value, status_body


@dataclass(frozen=True, kw_only=True)
class HondaLinkSwitchDescription(SwitchEntityDescription):
    status_key: str
    on_command: str
    off_command: str


SWITCHES: tuple[HondaLinkSwitchDescription, ...] = (
    HondaLinkSwitchDescription(
        key="climate",
        translation_key="climate",
        icon="mdi:fan",
        status_key="acStatus",
        on_command=CLARITY_CLIMATE_ON,
        off_command=CLARITY_CLIMATE_OFF,
    ),
    HondaLinkSwitchDescription(
        key="charging_control",
        translation_key="charging_control",
        icon="mdi:ev-station",
        status_key="chargeStatus",
        on_command=CLARITY_CHARGE_START,
        off_command=CLARITY_CHARGE_STOP,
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
        pending = self.coordinator.pending_command
        if pending == self.entity_description.on_command:
            return True
        if pending == self.entity_description.off_command:
            return False
        value = ev_value(status_body(self.coordinator.data or {}), self.entity_description.status_key)
        if value is None:
            return None
        return str(value) == "1"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        pending = self.coordinator.pending_command
        return {
            "waiting_for_car": pending in (self.entity_description.on_command, self.entity_description.off_command),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_clarity_command(self.entity_description.on_command)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_clarity_command(self.entity_description.off_command)
