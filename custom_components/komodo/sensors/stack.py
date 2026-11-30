from collections.abc import Iterable

from ..coordinator import KomodoCoordinator
from ..data.stack import KomodoStack
from .common import KomodoSensor, KomodoOptionSensor, KomodoEntity
from komodo_api.types import StackState
from ..utils import create_stack_device_info


def create_stack_sensors(
    coordinator: KomodoCoordinator,
    entry_id: str,
    stacks: Iterable[KomodoStack],
) -> list[KomodoSensor]:
    """
    Returns a list of sensors.
    """
    sensors: list[KomodoSensor] = []
    for stack in stacks:
        device_info = create_stack_device_info(
            stack, coordinator.server_device_ids, base_url=coordinator.host_url
        )

        item_id = f"{entry_id}_{stack.id}"

        def resource(data, sid=stack.id):
            return data.stacks.get(sid)

        def alerts_resource(data, sid=stack.id):
            return data.stacks.get(sid) if data.alerts_listed else None

        def extractor(data, sid=stack.id):
            stk = data.stacks[sid]
            return stk.state.name

        def joiner(data, sid=stack.id):
            stk = data.stacks[sid]
            if stk.alerts:
                return ", ".join(stk.alerts)
            return ""

        sensors.append(
            KomodoOptionSensor(
                coordinator=coordinator,
                item_id=item_id,
                extractor=extractor,
                key="stack_state",
                device_info=device_info,
                resource=resource,
                options=[state.name for state in StackState],
            )
        )
        sensors.append(
            KomodoSensor(
                coordinator=coordinator,
                item_id=item_id,
                extractor=joiner,
                key="alert_list",
                device_info=device_info,
                resource=alerts_resource,
            )
        )

    return sensors
