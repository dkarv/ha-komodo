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
from .entities import NewResources, async_add_entities_on_update

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Komodo sensors from config entry."""
    komodo: KomodoBase = hass.data[DOMAIN][entry.entry_id]

    # The global alert sensors don't belong to a resource.
    async_add_entities(create_alert_sensors(komodo.coordinator, entry.entry_id))

    def create_entities(new: NewResources):
        coordinator = komodo.coordinator
        return (
            create_server_sensors(coordinator, entry.entry_id, new.servers)
            + create_stack_sensors(coordinator, entry.entry_id, new.stacks)
            + create_build_sensors(coordinator, entry.entry_id, new.builds)
            + create_automation_sensors(
                coordinator, entry.entry_id, new.procedures, new.actions
            )
            + create_container_sensors(
                coordinator,
                entry.entry_id,
                enabled_container_categories(entry.options),
                new.services,
            )
        )

    async_add_entities_on_update(
        entry, komodo.coordinator, async_add_entities, create_entities
    )
