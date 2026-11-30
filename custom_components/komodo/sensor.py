"""Example integration using DataUpdateCoordinator."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from .sensors.alert import create_alert_sensors
from .sensors.automation import create_automation_sensors
from .sensors.build import create_build_sensors
from .sensors.container import create_container_sensors
from .sensors.server import create_server_sensors
from .sensors.stack import create_stack_sensors

from .const import DOMAIN, enabled_container_categories
from .base import KomodoBase
from .entities import async_add_entities_on_update

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Komodo sensors from config entry."""
    komodo: KomodoBase = hass.data[DOMAIN][entry.entry_id]

    def create_entities():
        return (
            create_server_sensors(komodo.coordinator, entry.entry_id)
            + create_stack_sensors(komodo.coordinator, entry.entry_id)
            + create_alert_sensors(komodo.coordinator, entry.entry_id)
            + create_build_sensors(komodo.coordinator, entry.entry_id)
            + create_automation_sensors(komodo.coordinator, entry.entry_id)
            + create_container_sensors(
                komodo.coordinator,
                entry.entry_id,
                enabled_container_categories(entry.options),
            )
        )

    async_add_entities_on_update(
        entry, komodo.coordinator, async_add_entities, create_entities
    )
