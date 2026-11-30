"""Add entities for Komodo resources that appear after setup."""

from collections.abc import Callable, Iterable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import KomodoCoordinator


@callback
def async_add_entities_on_update(
    entry: ConfigEntry,
    coordinator: KomodoCoordinator,
    async_add_entities: AddEntitiesCallback,
    create_entities: Callable[[], Iterable[Entity]],
) -> None:
    """Add a platform's entities now and whenever new ones show up.

    The entity factories build entities from the coordinator data. Running them
    only at setup misses everything Komodo doesn't report yet at that moment:
    stacks or services added later, and the services of stacks whose server
    wasn't connected yet (e.g. Home Assistant starting together with the
    server it runs on). So run them again after every refresh and add the
    entities whose unique id hasn't been added before.
    """
    added: set[str] = set()

    @callback
    def _add_new_entities() -> None:
        new_entities = [
            entity for entity in create_entities() if entity.unique_id not in added
        ]
        if new_entities:
            added.update(entity.unique_id for entity in new_entities)
            async_add_entities(new_entities)

    _add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))
