"""Example integration using DataUpdateCoordinator."""

import logging
from collections.abc import Callable

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ..const import DOMAIN
from ..coordinator import KomodoCoordinator
from ..data.komodo_data import KomodoData

_LOGGER = logging.getLogger(__name__)


class KomodoEntity(CoordinatorEntity[KomodoCoordinator], Entity):
    """Basic entity with common functionality.

    resource looks up the Komodo resource the entity belongs to. While it
    returns None (the resource was deleted), the entity is unavailable and
    its extractors aren't called, so they can rely on the resource existing.
    Entities without one (the global alert sensors) are always available.
    """

    def __init__(
        self,
        item_id,
        coordinator,
        extractor,
        key: str,
        device_info: DeviceInfo | None,
        attributes_extractor=None,
        resource: Callable[[KomodoData], object | None] | None = None,
    ) -> None:
        """Initialize the common functionality."""
        super().__init__(coordinator)
        self._extractor = extractor
        self._attributes_extractor = attributes_extractor
        self._resource = resource
        self._attr_translation_key = key
        self._attr_has_entity_name = True
        self._attr_unique_id = f"{item_id}_{key}"
        self._attr_device_info = device_info

    def _resource_exists(self) -> bool:
        return self._resource is None or self._resource(self.coordinator.data) is not None

    @property
    def available(self) -> bool:
        """Return if the coordinator works and the resource still exists."""
        return super().available and self._resource_exists()

    def _extract(self):
        """Return the extractor's value, None while the resource is gone."""
        if not self._resource_exists():
            return None
        return self._extractor(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict | None:
        """Return extra attributes from the optional attributes extractor."""
        if self._attributes_extractor is None or not self._resource_exists():
            return None
        return self._attributes_extractor(self.coordinator.data)


class KomodoSensor(KomodoEntity, SensorEntity):
    """Basic sensor with common functionality."""

    def __init__(
        self,
        item_id,
        coordinator,
        extractor,
        key: str,
        device_info: DeviceInfo | None = None,
        native_unit_of_measurement: str | None = None,
        device_class: SensorDeviceClass | None = None,
        state_class: SensorStateClass | None = None,
        suggested_display_precision: int | None = None,
        suggested_unit_of_measurement: str | None = None,
        entity_category: EntityCategory | None = None,
        enabled_default: bool = True,
        translation_placeholders: dict[str, str] | None = None,
        attributes_extractor=None,
        resource=None,
    ) -> None:
        """Initialize the sensor with the common coordinator."""
        KomodoEntity.__init__(
            self,
            item_id=item_id,
            coordinator=coordinator,
            extractor=extractor,
            key=key,
            device_info=device_info,
            attributes_extractor=attributes_extractor,
            resource=resource,
        )
        self._attr_native_unit_of_measurement = native_unit_of_measurement
        if device_class is not None:
            self._attr_device_class = device_class
        self._attr_state_class = state_class
        self._attr_suggested_display_precision = suggested_display_precision
        if suggested_unit_of_measurement is not None:
            self._attr_suggested_unit_of_measurement = suggested_unit_of_measurement
        if entity_category is not None:
            self._attr_entity_category = entity_category
        self._attr_entity_registry_enabled_default = enabled_default
        if translation_placeholders is not None:
            self._attr_translation_placeholders = translation_placeholders
        self._attr_native_value = self._extract()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        new_value = self._extract()
        _LOGGER.debug("%s : %s", self._attr_unique_id, new_value)
        self._attr_native_value = new_value
        self.async_write_ha_state()


class KomodoBinarySensor(KomodoEntity, BinarySensorEntity):
    """Binary sensor."""

    def __init__(
        self,
        item_id,
        coordinator,
        extractor,
        key: str,
        device_info: DeviceInfo,
        resource=None,
    ) -> None:
        """Initialize the sensor with the coordinator."""
        KomodoEntity.__init__(
            self,
            item_id=item_id,
            coordinator=coordinator,
            extractor=extractor,
            key=key,
            device_info=device_info,
            resource=resource,
        )
        self.is_on = self._extract()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        val = self._extract()
        _LOGGER.debug("%s : %s", self._attr_unique_id, val)
        self.is_on = val
        self.async_write_ha_state()


class KomodoOptionSensor(KomodoSensor):
    """Option sensor."""

    def __init__(
        self,
        item_id,
        coordinator,
        extractor,
        key: str,
        device_info: DeviceInfo,
        options: list[str],
        enabled_default: bool = True,
        attributes_extractor=None,
        resource=None,
    ) -> None:
        """Initialize the parent sensor."""
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_options = options
        super().__init__(
            item_id=item_id,
            coordinator=coordinator,
            extractor=extractor,
            key=key,
            device_info=device_info,
            enabled_default=enabled_default,
            attributes_extractor=attributes_extractor,
            resource=resource,
        )
