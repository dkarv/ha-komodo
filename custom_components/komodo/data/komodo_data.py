# Arrange servers into a mapping where the key is the name property
from typing import List, Mapping, Optional

from komodo_api.types import (
    ListActionsResponse,
    ListAlertsResponse,
    ListAllStackServicesResponse,
    ListBuildsResponse,
    ListProceduresResponse,
    ListServersResponse,
    ListStacksResponse,
    ResourceTargetServer,
    ResourceTargetStack,
)

from .automation import KomodoAction, KomodoProcedure
from .build import KomodoBuild
from .server import KomodoServer
from .service import KomodoService
from .stack import KomodoStack


class KomodoData:
    """Wrapper to represent all data fetched from the API.

    Only holds resources Komodo listed. A collection whose listing failed is
    carried over from the previous refresh (keep_*), so a failed request
    doesn't make its resources disappear for a minute.
    """

    servers: Mapping[str, KomodoServer]
    stacks: Mapping[str, KomodoStack]
    builds: Mapping[str, KomodoBuild]
    procedures: Mapping[str, KomodoProcedure]
    actions: Mapping[str, KomodoAction]
    alert_count: Optional[int]
    alert_list: Optional[List[str]]

    def __init__(self):
        self.servers = {}
        self.stacks = {}
        self.builds = {}
        self.procedures = {}
        self.actions = {}
        self.alert_count = None
        self.alert_list = None

    def add_servers(self, servers: ListServersResponse):
        """Add servers from response."""
        for server in servers:
            self.servers[server.id] = KomodoServer(server)

    def keep_servers(self, previous: Optional["KomodoData"]) -> None:
        """Keep the previous refresh's servers, for when listing them failed."""
        if previous is not None:
            self.servers = {
                sid: server.carried_over() for sid, server in previous.servers.items()
            }

    def add_stacks(self, stacks: ListStacksResponse):
        """Add stacks from response. Must run after the servers are set."""
        for _stack in stacks:
            stack = KomodoStack(_stack)
            self.stacks[_stack.id] = stack
            for service in _stack.info.services:
                stack.add_service(KomodoService(service))
        self._count_server_stacks()

    def keep_stacks(self, previous: Optional["KomodoData"]) -> None:
        """Keep the previous refresh's stacks, for when listing them failed.

        Their services keep the container state of the previous refresh, so
        add_stack_services must be skipped for them.
        """
        if previous is not None:
            self.stacks = {
                sid: stack.carried_over() for sid, stack in previous.stacks.items()
            }
        self._count_server_stacks()

    def _count_server_stacks(self) -> None:
        """Count the stacks and services of every known server.

        Stacks on a server Komodo didn't list (deleted, or listing the servers
        failed without previous data) count nowhere.
        """
        for server in self.servers.values():
            server.stack_count = 0
            server.service_count = 0
        for stack in self.stacks.values():
            if (server := self.servers.get(stack.server_id)) is not None:
                server.add_stack()
                server.add_services(len(stack.services))

    def add_builds(self, builds: ListBuildsResponse):
        """Add builds from response."""
        for build in builds:
            self.builds[build.id] = KomodoBuild(build)

    def keep(self, collection: str, previous: Optional["KomodoData"]) -> None:
        """Keep a previous collection of builds, procedures or actions.

        Their objects are never changed after creation, so they are shared.
        """
        if previous is not None:
            setattr(self, collection, dict(getattr(previous, collection)))

    def add_procedures(self, procedures: ListProceduresResponse):
        """Add procedures from response."""
        for procedure in procedures:
            self.procedures[procedure.id] = KomodoProcedure(procedure)

    def add_actions(self, actions: ListActionsResponse):
        """Add actions from response."""
        for action in actions:
            self.actions[action.id] = KomodoAction(action)

    def add_stack_services(self, services: ListAllStackServicesResponse):
        """Attach container state/image/labels to the services from add_stacks.

        Must run after add_stacks. Services without a container (stack down,
        server unreachable, swarm mode) keep state None.
        """
        for item in services:
            stack = self.stacks.get(item.stack_id)
            if stack is None or item.container is None:
                continue
            service = stack.services.get(item.service)
            if service is not None:
                service.apply_container(item.container)

    def find_service(self, stack_id: str, name: str) -> Optional[KomodoService]:
        """Return a stack's service, None if either doesn't exist."""
        stack = self.stacks.get(stack_id)
        return stack.services.get(name) if stack is not None else None

    def add_alerts(self, alerts: ListAlertsResponse):
        """Add alerts from response. Must run after the servers and stacks are set.

        An alert on a server or stack Komodo didn't list counts towards the
        global alerts only.
        """
        self.alert_count = len(alerts.alerts) + (0 if alerts.next_page is None else 99)
        self.alert_list = [alert.data.type for alert in alerts.alerts]
        for alert in alerts.alerts:
            if isinstance(alert.target, ResourceTargetServer):
                target = self.servers.get(alert.target.id)
            elif isinstance(alert.target, ResourceTargetStack):
                target = self.stacks.get(alert.target.id)
            else:
                continue
            if target is not None:
                target.add_alert(alert)
