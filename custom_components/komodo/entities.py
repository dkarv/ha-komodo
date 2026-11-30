"""Add entities for Komodo resources that appear after setup."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import KomodoCoordinator
from .data.automation import KomodoAction, KomodoProcedure
from .data.build import KomodoBuild
from .data.komodo_data import KomodoData
from .data.server import KomodoServer
from .data.service import KomodoService
from .data.stack import KomodoStack


@dataclass
class NewResources:
    """The resources of a refresh that a platform hasn't seen before."""

    servers: list[KomodoServer] = field(default_factory=list)
    stacks: list[KomodoStack] = field(default_factory=list)
    # A service is new on its own: a known stack can gain services, e.g. once
    # Komodo sees the containers of a server that was offline at setup.
    services: list[tuple[KomodoStack, KomodoService]] = field(default_factory=list)
    builds: list[KomodoBuild] = field(default_factory=list)
    procedures: list[KomodoProcedure] = field(default_factory=list)
    actions: list[KomodoAction] = field(default_factory=list)

    def __bool__(self) -> bool:
        return any(getattr(self, f.name) for f in fields(self))


_COLLECTIONS = ("servers", "stacks", "builds", "procedures", "actions")


class ResourceTracker:
    """Hands out every resource of the coordinator data once."""

    def __init__(self) -> None:
        self._seen: set[tuple[str, ...]] = set()

    def _first_time(self, key: tuple[str, ...]) -> bool:
        if key in self._seen:
            return False
        self._seen.add(key)
        return True

    def new_resources(self, data: KomodoData) -> NewResources:
        """Return the resources of data not returned before."""
        new = NewResources()
        for collection in _COLLECTIONS:
            for resource_id, resource in getattr(data, collection).items():
                if self._first_time((collection, resource_id)):
                    getattr(new, collection).append(resource)
        for stack in data.stacks.values():
            for name, service in stack.services.items():
                if self._first_time(("services", stack.id, name)):
                    new.services.append((stack, service))
        return new


@callback
def async_add_entities_on_update(
    entry: ConfigEntry,
    coordinator: KomodoCoordinator,
    async_add_entities: AddEntitiesCallback,
    create_entities: Callable[[NewResources], Iterable[Entity]],
) -> None:
    """Add a platform's entities now and whenever new resources show up.

    Komodo may not report everything yet at setup: stacks or services added
    later, and the services of stacks whose server wasn't connected yet (e.g.
    Home Assistant starting together with the server it runs on). So after
    every refresh, create_entities builds the entities of the resources that
    are new since the last one. A resource that disappears keeps its entities
    (unavailable) and doesn't count as new when it comes back.
    """
    tracker = ResourceTracker()

    @callback
    def _add_new_entities() -> None:
        new = tracker.new_resources(coordinator.data)
        if new and (entities := list(create_entities(new))):
            async_add_entities(entities)

    _add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))
