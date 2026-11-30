"""Update entities for Komodo."""

from __future__ import annotations
import logging
from collections.abc import Iterable
from typing import Any
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from komodo_api.types import CheckStackForUpdate, DeployStack, Update

from .utils import wait_for_completion, create_stack_device_info

from .const import DOMAIN
from .base import KomodoBase
from .coordinator import KomodoCoordinator
from .data.service import KomodoService
from .data.stack import KomodoStack
from .entities import async_add_entities_on_update

_LOGGER = logging.getLogger(__name__)


class KomodoUpdateEntity(CoordinatorEntity[KomodoCoordinator], UpdateEntity):
    """Update entity for a service in a stack."""

    _attr_supported_features = UpdateEntityFeature.INSTALL

    def __init__(
        self,
        coordinator: KomodoCoordinator,
        item_id: str,
        stack_id: str,
        stack_name: str,
        service_name: str,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the update entity."""
        super().__init__(coordinator)
        self._stack_id = stack_id
        self._stack_name = stack_name
        self._service_name = service_name

        self._attr_unique_id = f"{item_id}_update"
        self._attr_device_info = device_info
        self._attr_name = service_name

        self._update_attrs()

    def _find_service(self) -> KomodoService | None:
        """Find the service in the coordinator data."""
        return self.coordinator.data.find_service(self._stack_id, self._service_name)

    @property
    def available(self) -> bool:
        """Return if the coordinator works and the service still exists."""
        return super().available and self._find_service() is not None

    def _update_attrs(self) -> None:
        """Update entity attributes from coordinator data."""
        service = self._find_service()
        if service and service.update_info:
            self._attr_installed_version = service.update_info.current_version
            self._attr_latest_version = service.update_info.new_version
            self._attr_title = f"{self._service_name}: "
            self._attr_release_summary = service.update_info.release_summary
            self._attr_release_url = service.update_info.release_url
            # Only offer the release notes dialog if there's something to show.
            self._attr_supported_features = (
                UpdateEntityFeature.INSTALL | UpdateEntityFeature.RELEASE_NOTES
                if service.update_info.release_notes
                else UpdateEntityFeature.INSTALL
            )
        else:
            self._attr_installed_version = "0"
            self._attr_latest_version = "0"
            self._attr_title = None
            self._attr_release_summary = None
            self._attr_release_url = None
            self._attr_supported_features = UpdateEntityFeature.INSTALL

    def release_notes(self) -> str | None:
        """Return full release notes markdown for the pending update."""
        service = self._find_service()
        if service and service.update_info:
            return service.update_info.release_notes
        return None

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install an update."""
        update: Update = await self.coordinator.my_api.execute.deployStack(
            DeployStack(stack=self._stack_id, services=[self._service_name])
        )
        update = await wait_for_completion(
            self.coordinator.my_api,
            update,
            f"Update of {self._stack_name}/{self._service_name}",
        )
        await self._recheck_stack_for_updates()
        await self.coordinator.async_refresh()

    async def _recheck_stack_for_updates(self) -> None:
        """Make Komodo re-check the stack's images after deploying one service.

        Deploying a stack (even just one of its services) clears Komodo's
        cached "update available" flags for all of its services until its
        next scheduled check. Without this, the other services' pending
        updates would vanish for a few minutes, as if the whole stack had
        been updated.
        """
        try:
            await self.coordinator.my_api.write.checkStackForUpdate(
                CheckStackForUpdate(stack=self._stack_id, skip_auto_update=True)
            )
        except Exception as e:  # noqa: BLE001
            _LOGGER.debug(
                "Failed to re-check stack %s for updates: %s", self._stack_name, e
            )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._update_attrs()
        self.async_write_ha_state()


def create_update_entities_for_services(
    coordinator: KomodoCoordinator,
    entry_id: str,
    services: Iterable[tuple[KomodoStack, KomodoService]],
) -> list[KomodoUpdateEntity]:
    """Create an update entity for each stack service."""
    entities: list[KomodoUpdateEntity] = []

    for stack, service in services:
        device_info = create_stack_device_info(
            stack, coordinator.server_device_ids, base_url=coordinator.host_url
        )
        entity = KomodoUpdateEntity(
            coordinator=coordinator,
            item_id=f"{entry_id}_{stack.id}_{service.name}",
            stack_id=stack.id,
            stack_name=stack.name,
            service_name=service.name,
            device_info=device_info,
        )
        entities.append(entity)

    return entities


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Setup update platform."""
    komodo: KomodoBase = hass.data[DOMAIN][entry.entry_id]

    async_add_entities_on_update(
        entry,
        komodo.coordinator,
        async_add_entities,
        lambda new: create_update_entities_for_services(
            komodo.coordinator, entry.entry_id, new.services
        ),
    )
