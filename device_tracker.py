from __future__ import annotations

from homeassistant.components.device_tracker.config_entry import TrackerEntity
from homeassistant.components.device_tracker.const import SourceType
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DATA_COORDINATOR, DOMAIN
from .entity import HondaLinkEntity
from .util import dms_to_decimal, ev_value, get_path, status_body, to_float


def _ev_position(body: dict) -> tuple[float | None, float | None]:
    # EV dashboard: evStatus.vehicleInfo.curPosLat/curPosLon, "+DD,MM,SS.ss" strings.
    return dms_to_decimal(ev_value(body, "curPosLat")), dms_to_decimal(ev_value(body, "curPosLon"))


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    # Clarity: the dashboard may not include a position until the car answers a
    # Refresh (the app's Find My Car), so the tracker can start out unknown.
    async_add_entities([HondaLinkDeviceTracker(coordinator, entry)])


class HondaLinkDeviceTracker(HondaLinkEntity, TrackerEntity):
    _attr_translation_key = "location"

    def __init__(self, coordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "location")

    @property
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def latitude(self) -> float | None:
        body = status_body(self.coordinator.data or {})
        if self.coordinator.ev_dashboard:
            return _ev_position(body)[0]
        return dms_to_decimal(get_path(body, "gpsData.coordinate.latitude"))

    @property
    def longitude(self) -> float | None:
        body = status_body(self.coordinator.data or {})
        if self.coordinator.ev_dashboard:
            return _ev_position(body)[1]
        return dms_to_decimal(get_path(body, "gpsData.coordinate.longitude"))

    @property
    def location_accuracy(self) -> int | None:
        body = status_body(self.coordinator.data or {})
        radius = to_float(get_path(body, "gpsData.accuracy.radius"))
        return int(radius) if radius is not None else None
