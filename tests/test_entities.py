from unittest.mock import AsyncMock, MagicMock

from homeassistant.helpers import device_registry as dr
from komodo_api.types import StackServiceWithUpdate
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.komodo.sensor as sensor
import custom_components.komodo.update as update
from custom_components.komodo import _async_sync_server_devices
from custom_components.komodo.const import DOMAIN
from custom_components.komodo.coordinator import KomodoCoordinator
from custom_components.komodo.data.komodo_data import KomodoData
from custom_components.komodo.entities import (
    ResourceTracker,
    async_add_entities_on_update,
)


def _server_item(server_id, name=None, version="2.3.3"):
    item = MagicMock(id=server_id)
    item.name = name or server_id
    item.info.version = version
    item.info.stats = None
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
    data.add_alerts(MagicMock(alerts=[], next_page=None))
    return data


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
        self.entities: dict[str, object] = {}

    def __call__(self, entities, update_before_add=False):
        entities = list(entities)
        self.calls.append([entity.unique_id for entity in entities])
        self.entities.update((entity.unique_id, entity) for entity in entities)


def test_tracker_hands_out_each_resource_once():
    tracker = ResourceTracker()
    new = tracker.new_resources(_data([_stack_item("s1", ["web"])]))
    assert [s.id for s in new.servers] == ["srv1"]
    assert [s.id for s in new.stacks] == ["s1"]
    assert [(st.id, sv.name) for st, sv in new.services] == [("s1", "web")]

    assert not tracker.new_resources(_data([_stack_item("s1", ["web"])]))

    # A known stack gaining a service only hands out the service.
    new = tracker.new_resources(_data([_stack_item("s1", ["web", "db"])]))
    assert new.stacks == []
    assert [(st.id, sv.name) for st, sv in new.services] == [("s1", "db")]

    # A resource that disappears and comes back isn't new: its entities
    # still exist (unavailable meanwhile).
    assert not tracker.new_resources(_data([], servers=()))
    assert not tracker.new_resources(_data([_stack_item("s1", ["web", "db"])]))


async def test_factories_only_run_for_new_resources(hass):
    entry, coordinator, _ = await _setup(hass, _data([_stack_item("s1", [])]))
    created = []
    added = _Recorder()

    def create_entities(new):
        created.append([s.id for s in new.stacks])
        return [MagicMock(unique_id=f"{s.id}_x") for s in new.stacks]

    async_add_entities_on_update(entry, coordinator, added, create_entities)
    assert added.calls == [["s1_x"]]

    # A refresh without new resources doesn't build any entities.
    coordinator.async_set_updated_data(_data([_stack_item("s1", [])]))
    assert created == [["s1"]]

    coordinator.async_set_updated_data(_data([_stack_item("s1", []), _stack_item("s2", [])]))
    assert created == [["s1"], ["s2"]]
    assert added.calls == [["s1_x"], ["s2_x"]]


async def test_stops_adding_after_unload(hass):
    entry, coordinator, _ = await _setup(hass, _data([_stack_item("s1", [])]))
    added = _Recorder()

    async_add_entities_on_update(
        entry,
        coordinator,
        added,
        lambda new: [MagicMock(unique_id=s.id) for s in new.stacks],
    )
    # MockConfigEntry isn't loaded through HA here, so run the unload
    # callbacks the way HA does when the entry is unloaded.
    for unload in entry._on_unload or []:
        unload()

    coordinator.async_set_updated_data(_data([_stack_item("s1", []), _stack_item("s2", [])]))
    assert added.calls == [["s1"]]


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


async def test_deleted_resources_make_entities_unavailable(hass):
    entry, coordinator, _ = await _setup(hass, _data([_stack_item("s1", ["web"])]))
    added = _Recorder()
    await sensor.async_setup_entry(hass, entry, added)

    stack_state = added.entities["entry_s1_stack_state"]
    server_cpu = added.entities["entry_srv1_cpu_usage"]
    container_cpu = added.entities["entry_s1_web_container_cpu_usage"]
    alerts = added.entities["entry_global_alert_count"]
    assert stack_state.available and server_cpu.available and container_cpu.available

    # Stack and server deleted in Komodo: no placeholders, no crash.
    coordinator.async_set_updated_data(_data([], servers=()))
    assert coordinator.data.servers == {} and coordinator.data.stacks == {}
    assert not stack_state.available
    assert not server_cpu.available
    assert not container_cpu.available
    assert stack_state._extract() is None
    assert alerts.available

    coordinator.async_set_updated_data(_data([_stack_item("s1", ["web"])]))
    assert stack_state.available and server_cpu.available and container_cpu.available
    # Coming back doesn't add the entities a second time.
    assert len(added.calls) == 2  # alert sensors, then the resources' sensors


async def test_server_devices_follow_the_listed_servers(hass):
    entry, coordinator, komodo = await _setup(hass, _data([], servers=("srv1",)))
    device_reg = dr.async_get(hass)

    _async_sync_server_devices(hass, entry, komodo)
    assert set(coordinator.server_device_ids) == {"srv1"}
    srv1_device = coordinator.server_device_ids["srv1"]

    # A new server gets a device; a stack on a server Komodo doesn't list
    # doesn't create one.
    coordinator.data = _data([_stack_item("s1", [], server_id="gone")], servers=("srv1", "srv2"))
    _async_sync_server_devices(hass, entry, komodo)
    assert set(coordinator.server_device_ids) == {"srv1", "srv2"}
    assert coordinator.server_device_ids["srv1"] == srv1_device
    assert all(
        (DOMAIN, "gone") not in device.identifiers
        for device in dr.async_entries_for_config_entry(device_reg, entry.entry_id)
    )

    # Renamed and upgraded in Komodo: the device follows.
    data = KomodoData()
    data.add_servers([_server_item("srv1", name="vm-renamed", version="2.4.0")])
    coordinator.data = data
    _async_sync_server_devices(hass, entry, komodo)
    device = device_reg.async_get(srv1_device)
    assert device.name == "vm-renamed"
    assert device.sw_version == "2.4.0"


async def test_failed_listing_makes_its_entities_unavailable(hass):
    entry, coordinator, _ = await _setup(hass, None)
    read = coordinator.my_api.read
    read.listServers = AsyncMock(return_value=[_server_item("srv1")])
    read.listStacks = AsyncMock(return_value=[_stack_item("s1", ["web"])])
    read.listAlerts = AsyncMock(return_value=MagicMock(alerts=[], next_page=None))
    read.listAllStackServices = AsyncMock(return_value=[])
    read.listBuilds = AsyncMock(return_value=[])
    read.listProcedures = AsyncMock(return_value=[])
    read.listActions = AsyncMock(return_value=[])

    coordinator.data = await coordinator._async_update_data()
    added = _Recorder()
    await sensor.async_setup_entry(hass, entry, added)
    entities = added.entities
    stack_state = entities["entry_s1_stack_state"]
    server_cpu = entities["entry_srv1_cpu_usage"]
    stack_count = entities["entry_srv1_stack_count"]
    service_count = entities["entry_srv1_service_count"]
    server_alerts = entities["entry_srv1_alert_list"]
    stack_alerts = entities["entry_s1_alert_list"]
    alert_count = entities["entry_global_alert_count"]
    alert_list = entities["entry_global_alert_list"]
    derived = (stack_count, service_count, server_alerts, stack_alerts, alert_count, alert_list)
    assert all(e.available for e in (stack_state, server_cpu, *derived))
    assert stack_count.native_value == 1

    # Stacks and alerts failed, servers were listed: no old values shown as
    # current, and no false zero counts or cleared alerts.
    read.listStacks.side_effect = Exception("boom")
    read.listAlerts.side_effect = Exception("boom")
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    assert coordinator.data.stacks == {}
    assert server_cpu.available
    assert not stack_state.available
    assert not any(e.available for e in derived)
    assert stack_count._extract() is None

    # Both back: everything is available again, without duplicate entities.
    read.listStacks.side_effect = None
    read.listAlerts.side_effect = None
    calls = len(added.calls)
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    assert all(e.available for e in (stack_state, server_cpu, *derived))
    assert stack_count._extract() == 1
    assert len(added.calls) == calls


async def test_update_info_survives_a_failed_stacks_listing(hass):
    from custom_components.komodo.data.service import KomodoUpdateInfo

    _, coordinator, _ = await _setup(hass, None)
    with_update = _stack_item("s1", [])
    with_update.info.services = [
        StackServiceWithUpdate(service="web", image="web:1", update_available=True)
    ]
    read = coordinator.my_api.read
    read.listServers = AsyncMock(return_value=[_server_item("srv1")])
    read.listStacks = AsyncMock(return_value=[with_update])
    read.listAlerts = AsyncMock(return_value=MagicMock(alerts=[], next_page=None))
    read.listAllStackServices = AsyncMock(return_value=[])
    read.listBuilds = AsyncMock(return_value=[])
    read.listProcedures = AsyncMock(return_value=[])
    read.listActions = AsyncMock(return_value=[])

    # The service has no container, so its update info is only carried over.
    info = KomodoUpdateInfo(0, 0)
    coordinator._last_listed_stacks = _data([with_update]).stacks
    coordinator._last_listed_stacks["s1"].services["web"].update_info = info

    read.listStacks.side_effect = Exception("boom")
    coordinator.data = await coordinator._async_update_data()
    assert coordinator.data.stacks == {}

    read.listStacks.side_effect = None
    data = await coordinator._async_update_data()
    assert data.stacks["s1"].services["web"].update_info is info
