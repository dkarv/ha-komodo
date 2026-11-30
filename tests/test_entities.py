from unittest.mock import MagicMock

from homeassistant.helpers import device_registry as dr
from komodo_api.types import StackServiceWithUpdate
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.komodo.update as update
from custom_components.komodo import _async_register_server_devices
from custom_components.komodo.const import DOMAIN
from custom_components.komodo.coordinator import KomodoCoordinator
from custom_components.komodo.data.komodo_data import KomodoData
from custom_components.komodo.entities import async_add_entities_on_update


def _server_item(server_id):
    item = MagicMock(id=server_id)
    item.name = server_id
    item.info.version = "2.3.3"
    return item


def _stack_item(stack_id, services, server_id="srv1"):
    item = MagicMock(id=stack_id)
    item.name = stack_id
    item.info.server_id = server_id
    item.info.deployed_hash = None
    item.info.branch = None
    item.info.services = [
        StackServiceWithUpdate(service=name, image=f"{name}:1", update_available=False)
        for name in services
    ]
    return item


def _data(stacks, servers=("srv1",)):
    data = KomodoData()
    data.add_servers([_server_item(s) for s in servers])
    data.add_stacks(stacks)
    return data


def _entity(unique_id):
    return MagicMock(unique_id=unique_id)


async def _setup(hass, data):
    entry = MockConfigEntry(domain=DOMAIN, entry_id="entry")
    entry.add_to_hass(hass)
    coordinator = KomodoCoordinator(hass, MagicMock())
    coordinator.data = data
    komodo = MagicMock(coordinator=coordinator)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = komodo
    return entry, coordinator, komodo


class _Recorder:
    """Stand-in for AddEntitiesCallback that records each call."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, entities, update_before_add=False):
        self.calls.append([entity.unique_id for entity in entities])


async def test_adds_only_new_entities(hass):
    entry, coordinator, _ = await _setup(hass, _data([]))
    current = [_entity("a")]
    added = _Recorder()

    async_add_entities_on_update(entry, coordinator, added, lambda: list(current))
    assert added.calls == [["a"]]

    # A refresh without new entities adds nothing.
    coordinator.async_set_updated_data(coordinator.data)
    assert added.calls == [["a"]]

    current.append(_entity("b"))
    coordinator.async_set_updated_data(coordinator.data)
    assert added.calls == [["a"], ["b"]]


async def test_stops_adding_after_unload(hass):
    entry, coordinator, _ = await _setup(hass, _data([]))
    current = [_entity("a")]
    added = _Recorder()

    async_add_entities_on_update(entry, coordinator, added, lambda: list(current))
    # MockConfigEntry isn't loaded through HA here, so run the unload
    # callbacks the way HA does when the entry is unloaded.
    for unload in entry._on_unload or []:
        unload()

    current.append(_entity("b"))
    coordinator.async_set_updated_data(coordinator.data)
    assert added.calls == [["a"]]


async def test_update_entities_for_services_reported_after_setup(hass):
    """Services Komodo reports only after setup still get update entities.

    E.g. Home Assistant starts together with the server it runs on: at setup,
    Komodo doesn't see that server's containers yet and lists its stacks
    without services.
    """
    entry, coordinator, _ = await _setup(
        hass, _data([_stack_item("s1", []), _stack_item("s2", ["db"])])
    )
    added = _Recorder()

    await update.async_setup_entry(hass, entry, added)
    assert added.calls == [["entry_s2_db_update"]]

    coordinator.async_set_updated_data(
        _data([_stack_item("s1", ["zwave-js"]), _stack_item("s2", ["db"])])
    )
    assert added.calls == [["entry_s2_db_update"], ["entry_s1_zwave-js_update"]]

    # A stack deployed after setup gets its entities too.
    coordinator.async_set_updated_data(
        _data(
            [
                _stack_item("s1", ["zwave-js"]),
                _stack_item("s2", ["db"]),
                _stack_item("s3", ["web"]),
            ]
        )
    )
    assert added.calls[-1] == ["entry_s3_web_update"]


async def test_server_devices_registered_when_servers_appear(hass):
    entry, coordinator, komodo = await _setup(hass, _data([], servers=("srv1",)))

    _async_register_server_devices(hass, entry, komodo)
    assert set(coordinator.server_device_ids) == {"srv1"}
    srv1_device = coordinator.server_device_ids["srv1"]

    coordinator.data = _data([], servers=("srv1", "srv2"))
    _async_register_server_devices(hass, entry, komodo)
    assert set(coordinator.server_device_ids) == {"srv1", "srv2"}
    assert coordinator.server_device_ids["srv1"] == srv1_device

    device = dr.async_get(hass).async_get(coordinator.server_device_ids["srv2"])
    assert device.identifiers == {(DOMAIN, "srv2")}
