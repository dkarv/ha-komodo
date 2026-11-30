from unittest.mock import MagicMock

from komodo_api.types import (
    ContainerListItem,
    ContainerStateStatusEnum,
    StackServiceState,
    StackServiceWithUpdate,
    StackService,
)

from custom_components.komodo.data.komodo_data import KomodoData
from custom_components.komodo.data.server import KomodoServer
from custom_components.komodo.data.service import KomodoUpdateInfo


def _stack_item(stack_id, services, server_id="server_id"):
    item = MagicMock()
    item.id = stack_id
    item.name = stack_id
    item.info.server_id = server_id
    item.info.services = [
        StackServiceWithUpdate(service=name, image=f"{name}:1", update_available=update)
        for name, update in services
    ]
    return item


def _stack_service(stack_id, service, container=None):
    return StackService(
        stack_id=stack_id,
        service=service,
        image=f"{service}:1",
        container=container,
        state=StackServiceState.RUNNING if container else StackServiceState.DOWN,
    )


def test_add_stack_services_applies_container():
    data = KomodoData()
    data.add_stacks([_stack_item("s1", [("web", True), ("db", False)])])
    data.add_stack_services([
        _stack_service("s1", "web", ContainerListItem(
            name="s1-web-1",
            id="abc",
            image="ghcr.io/org/web:latest",
            state=ContainerStateStatusEnum.RUNNING,
        )),
        _stack_service("s1", "db"),
        # Unknown stack / service are ignored
        _stack_service("other", "web", ContainerListItem(name="x", state=ContainerStateStatusEnum.RUNNING)),
        _stack_service("s1", "gone", ContainerListItem(name="y", state=ContainerStateStatusEnum.RUNNING)),
    ])

    web = data.stacks["s1"].services["web"]
    assert web.state == ContainerStateStatusEnum.RUNNING
    assert web.container_id == "abc"
    assert web.image == "ghcr.io/org/web:latest"
    assert web.has_container

    db = data.stacks["s1"].services["db"]
    assert db.state is None
    assert db.image == "db:1"
    assert not db.has_container


def test_update_info_current_version_from_labels():
    info = KomodoUpdateInfo(0)
    assert info.current_version == "0"
    info.apply_labels({"org.opencontainers.image.version": "1.2.3"})
    assert info.current_version == "1.2.3"
    info.apply_labels({})
    assert info.current_version == "0"


def test_server_stats_from_list_item():
    item = MagicMock()
    item.info.stats.cpu_perc = 12.5
    item.info.stats.mem_used_gb = 4.0
    item.info.stats.mem_total_gb = 16.0
    item.info.stats.disk_used_gb = 100.0
    item.info.stats.disk_total_gb = 400.0
    item.info.stats.load_average.one = 0.7
    server = KomodoServer(item)
    assert server.cpu_percent == 12.5
    assert server.memory_percent == 25.0
    assert server.disk_percent == 25.0
    assert server.disk_free_gb == 300.0
    assert server.load_average_1m == 0.7


def test_server_without_stats():
    item = MagicMock()
    item.info.stats = None
    server = KomodoServer(item)
    assert server.cpu_percent is None
    assert server.disk_percent is None


def test_unassigned_stack_creates_no_unknown_server():
    data = KomodoData()
    data.add_stacks([_stack_item("s1", [("web", False)], server_id="")])
    assert data.servers == {}
    assert data.stacks["s1"].server_id is None


def test_stack_on_missing_server_creates_no_placeholder():
    data = KomodoData()
    data.add_stacks([_stack_item("s1", [("web", False)], server_id="gone")])
    assert data.servers == {}
    assert data.stacks["s1"].server_id == "gone"


def test_alerts_on_missing_resources_only_count_globally():
    from komodo_api.types import ResourceTargetServer, ResourceTargetStack

    def alert(target, kind):
        item = MagicMock(target=target)
        item.data.type = kind
        return item

    data = KomodoData()
    data.add_stacks([_stack_item("s1", [("web", False)], server_id="gone")])
    data.add_alerts(MagicMock(next_page=None, alerts=[
        alert(ResourceTargetServer(id="gone"), "ServerUnreachable"),
        alert(ResourceTargetStack(id="deleted"), "StackStateChange"),
        alert(ResourceTargetStack(id="s1"), "StackImageUpdateAvailable"),
    ]))
    assert data.alert_count == 3
    assert data.servers == {}
    assert set(data.stacks) == {"s1"}
    assert data.stacks["s1"].alerts == ["StackImageUpdateAvailable"]


def _server_item(server_id):
    item = MagicMock(id=server_id)
    item.name = server_id
    item.info.stats = None
    return item


def test_kept_collections_are_recounted_and_lose_alerts():
    previous = KomodoData()
    previous.add_servers([_server_item("srv1")])
    previous.add_stacks([_stack_item("s1", [("web", False), ("db", False)], server_id="srv1")])
    previous.servers["srv1"].alerts.append("ServerCpu")
    previous.stacks["s1"].alerts.append("StackStateChange")

    # Listing the servers failed, stacks were listed: one stack moved away.
    data = KomodoData()
    data.keep_servers(previous)
    data.add_stacks([_stack_item("s2", [("web", False)], server_id="srv1")])
    assert data.servers["srv1"] is not previous.servers["srv1"]
    assert data.servers["srv1"].stack_count == 1
    assert data.servers["srv1"].service_count == 1
    assert data.servers["srv1"].alerts == []
    # The previous refresh's data is left alone.
    assert previous.servers["srv1"].stack_count == 1
    assert previous.servers["srv1"].service_count == 2
    assert previous.servers["srv1"].alerts == ["ServerCpu"]

    # Listing the stacks failed, servers were listed.
    data = KomodoData()
    data.add_servers([_server_item("srv1")])
    data.keep_stacks(previous)
    assert data.servers["srv1"].stack_count == 1
    assert data.servers["srv1"].service_count == 2
    assert set(data.stacks["s1"].services) == {"web", "db"}
    assert data.stacks["s1"].alerts == []
    assert previous.stacks["s1"].alerts == ["StackStateChange"]

    # Nothing to keep on the first refresh.
    data = KomodoData()
    data.keep_servers(None)
    data.keep_stacks(None)
    data.keep("builds", None)
    assert data.servers == {} and data.stacks == {} and data.builds == {}


def test_add_builds_and_sensor():
    from komodo_api.types import BuildState
    from custom_components.komodo.sensors.build import create_build_sensors
    from custom_components.komodo.sensors.common import KomodoOptionSensor

    data = KomodoData()
    mock_build = MagicMock()
    mock_build.id = "b123"
    mock_build.name = "jarvis-backend"
    mock_build.info.state = BuildState.OK
    mock_build.info.version = MagicMock(major=1, minor=0, patch=0)
    mock_build.info.built_hash = "abc12345"
    mock_build.info.latest_hash = "abc12345"
    mock_build.info.repo = "FaserF/Jarvis"
    mock_build.info.branch = "main"
    mock_build.info.repo_link = "https://github.com/FaserF/Jarvis"
    mock_build.info.last_built_at = 1793768400000  # 2026-11-04T05:00:00Z

    data.add_builds([mock_build])
    assert "b123" in data.builds
    b = data.builds["b123"]
    assert b.name == "jarvis-backend"
    assert b.version == "1.0.0"
    assert b.state == BuildState.OK

    coordinator = MagicMock()
    coordinator.data = data
    coordinator.host_url = "https://komodo.example.com"
    sensors = create_build_sensors(coordinator, "entry_1", data.builds.values())
    assert len(sensors) == 1
    sensor = sensors[0]
    assert isinstance(sensor, KomodoOptionSensor)
    assert sensor._attr_unique_id == "entry_1_b123_build_state"
    assert sensor._attr_entity_registry_enabled_default is False
    assert sensor.native_value == "OK"
    attrs = sensor.extra_state_attributes
    assert attrs["version"] == "1.0.0"
    assert attrs["built_hash"] == "abc12345"
    assert attrs["repo"] == "FaserF/Jarvis"
    assert attrs["last_built_at"] == "2026-11-04T05:00:00+00:00"

    # Build removed from Komodo: sensor becomes unavailable instead of failing.
    data.builds.clear()
    assert not sensor.available
    assert sensor._extract() is None
    assert sensor.extra_state_attributes is None


def test_unversioned_never_built_build():
    from komodo_api.types import BuildState

    data = KomodoData()
    mock_build = MagicMock()
    mock_build.id = "b1"
    mock_build.name = "x"
    mock_build.info.state = BuildState.UNKNOWN
    mock_build.info.version = MagicMock(major=0, minor=0, patch=0)
    mock_build.info.last_built_at = 0
    mock_build.info.built_hash = None
    mock_build.info.repo = ""
    mock_build.info.branch = ""
    mock_build.info.repo_link = ""
    data.add_builds([mock_build])
    b = data.builds["b1"]
    assert b.version is None
    assert b.last_built_at is None
    assert b.repo is None


def test_add_procedures_and_actions():
    from komodo_api.types import ActionState, ProcedureState
    from custom_components.komodo.sensors.automation import create_automation_sensors

    data = KomodoData()
    mock_proc = MagicMock()
    mock_proc.id = "p1"
    mock_proc.name = "backup-db"
    mock_proc.info.state = ProcedureState.OK
    mock_proc.info.last_run_at = 1793768400000  # 2026-11-04T05:00:00Z
    mock_proc.info.next_scheduled_run = 1793854800000  # 2026-11-05T05:00:00Z
    mock_proc.info.schedule_error = None
    mock_proc.info.stages = 3

    mock_act = MagicMock()
    mock_act.id = "a1"
    mock_act.name = "prune-cache"
    mock_act.info.state = ActionState.FAILED
    mock_act.info.last_run_at = None
    mock_act.info.next_scheduled_run = None
    mock_act.info.schedule_error = "bad cron"

    data.add_procedures([mock_proc])
    data.add_actions([mock_act])
    assert data.procedures["p1"].stages == 3
    assert data.actions["a1"].name == "prune-cache"

    coordinator = MagicMock()
    coordinator.data = data
    coordinator.host_url = "https://komodo.example.com"
    proc_sensor, act_sensor = create_automation_sensors(
        coordinator, "entry_1", data.procedures.values(), data.actions.values()
    )

    assert proc_sensor._attr_unique_id == "entry_1_p1_procedure_state"
    assert proc_sensor._attr_entity_registry_enabled_default is False
    assert proc_sensor.native_value == "OK"
    assert proc_sensor.extra_state_attributes == {
        "last_run_at": "2026-11-04T05:00:00+00:00",
        "next_scheduled_run": "2026-11-05T05:00:00+00:00",
        "schedule_error": None,
        "stages": 3,
    }

    assert act_sensor._attr_unique_id == "entry_1_a1_action_state"
    assert act_sensor.native_value == "FAILED"
    assert act_sensor.extra_state_attributes == {
        "last_run_at": None,
        "next_scheduled_run": None,
        "schedule_error": "bad cron",
    }

    # Procedure removed from Komodo: sensor becomes unavailable instead of failing.
    data.procedures.clear()
    assert not proc_sensor.available
    assert proc_sensor._extract() is None
    assert proc_sensor.extra_state_attributes is None
