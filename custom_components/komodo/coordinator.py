"""Coordinator to fetch the data once for all sensors."""

import asyncio
import logging
import time
from datetime import timedelta
from functools import partial

from komodo_api.exceptions import KomodoException
from komodo_api.lib import KomodoClient
from komodo_api.types import (
    InspectImage,
    InspectStackContainer,
    ListActions,
    ListAlerts,
    ListAllStackServices,
    ListBuilds,
    ListProcedures,
    ListServers,
    ListStacks,
)

from releaseprobe import (
    InvalidImageReferenceError,
    UnknownVersionError,
    check_for_update,
    repository_name,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .data.komodo_data import KomodoData
from .data.service import KomodoService, KomodoUpdateInfo
from .data.stack import KomodoStack

_LOGGER = logging.getLogger(__name__)
_RELEASEPROBE_LOGGER = _LOGGER.getChild("releaseprobe")

# How many release probes may run at once. Each one pages through a
# registry's tag list and possibly GitHub's releases; starting all of them at
# once (e.g. right after setup) easily trips registry rate limits like GHCR's.
_MAX_CONCURRENT_PROBES = 2


class KomodoCoordinator(DataUpdateCoordinator[KomodoData]):
    """Komodo coordinator."""

    def __init__(self, hass: HomeAssistant, my_api: KomodoClient) -> None:
        """Initialize my coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            # Name of the data. For logging purposes.
            name="KomodoData",
            update_interval=timedelta(minutes=1),
        )
        self.my_api = my_api
        self.host_url: str | None = None
        self.komodo_version: str | None = None
        # Komodo server id -> device registry id, filled in during entry setup.
        self.server_device_ids: dict[str, str] = {}
        # The stacks of the last refresh that listed them. Their update info
        # survives a refresh whose stacks listing failed, so the services'
        # releases aren't all probed again once the stacks are back.
        self._last_listed_stacks: dict[str, KomodoStack] = {}
        self._probe_semaphore = asyncio.Semaphore(_MAX_CONCURRENT_PROBES)
        self._probe_repository_locks: dict[str, asyncio.Lock] = {}

    async def _async_update_data(self):
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """
        # Note: asyncio.TimeoutError and aiohttp.ClientError are already
        # handled by the data update coordinator.
        async with asyncio.timeout(10):
            tasks = [
                # limit=0 disables Komodo's default pagination (30 items per
                # page), so all resources are returned in a single response.
                self.my_api.read.listServers(ListServers(limit=0)),
                self.my_api.read.listStacks(ListStacks(limit=0)),
                self.my_api.read.listAlerts(
                    ListAlerts(
                        query={"resolved": False},
                    )
                ),
                # Container state, image and labels for every stack service,
                # from core's cached container list - one call instead of an
                # inspectStackContainer (live periphery query) per service.
                self.my_api.read.listAllStackServices(ListAllStackServices(limit=0)),
                # Builds (CI/CD pipelines)
                self.my_api.read.listBuilds(ListBuilds(limit=0)),
                # Procedures & Actions (Runbooks & Automations)
                self.my_api.read.listProcedures(ListProcedures(limit=0)),
                self.my_api.read.listActions(ListActions(limit=0)),
            ]
            responses = await asyncio.gather(*tasks, return_exceptions=True)
            _LOGGER.debug("Server response: %s", responses[0])
            _LOGGER.debug("Stack response: %s", responses[1])
            _LOGGER.debug("Alert response: %s", responses[2])
            _LOGGER.debug("Stack services response: %s", responses[3])
            _LOGGER.debug("Build response: %s", responses[4])
            _LOGGER.debug("Procedure response: %s", responses[5])
            _LOGGER.debug("Action response: %s", responses[6])
            # A failed listing leaves its collection empty: its entities are
            # unavailable until the next refresh, as when the whole refresh
            # fails, rather than showing old values as current.
            data = KomodoData()
            listings = (
                ("servers", data.add_servers),
                # Needs the servers set first, to count their stacks.
                ("stacks", data.add_stacks),
                # Needs the servers and stacks set first.
                # TODO we currently only fetch the first page of alerts
                ("alerts", data.add_alerts),
                # Needs the stacks set first.
                ("stack services", data.add_stack_services),
                ("builds", data.add_builds),
                ("procedures", data.add_procedures),
                ("actions", data.add_actions),
            )
            for (name, add), response in zip(listings, responses, strict=True):
                if isinstance(response, Exception):
                    _LOGGER.error("Error fetching %s", name, exc_info=response)
                else:
                    add(response)

        self._compute_update_info(data)
        return data

    def _compute_update_info(self, new_data: KomodoData):
        """Compute update info for services with a pending update."""
        now = time.time()
        # Tag listings shared by this round's probes, keyed by repository:
        # services running images of the same repository (e.g. immich-server
        # and immich-machine-learning) list its tags only once.
        tags_cache: dict[str, list[str]] = {}
        for stack_id, stack in new_data.stacks.items():
            previous_stack = self._last_listed_stacks.get(stack_id)
            for service_id, service in stack.services.items():
                if not service.update_available:
                    continue
                previous_service = previous_stack.services.get(service_id) if previous_stack else None
                previous_update_info = previous_service.update_info if previous_service else None
                if previous_update_info and previous_update_info.is_fresh(now):
                    service.update_info = previous_update_info
                elif service.has_container:
                    if previous_update_info and previous_update_info.probed_for(
                        service.container_id, service.image
                    ):
                        # The same container the result was probed for: keep
                        # its versions on show while it's probed again. (The
                        # info may have been carried onto a replacement
                        # container while fresh, so compare with its own
                        # identity, not the previous listing's.)
                        update_info = previous_update_info.reprobe(now)
                    else:
                        update_info = KomodoUpdateInfo(
                            now,
                            previous_update_info.failures if previous_update_info else 0,
                            (service.container_id, service.image),
                        )
                    service.update_info = update_info
                    self._schedule_release_probe(update_info, stack, service, tags_cache)
                else:
                    # No container (stack DOWN/UNKNOWN). Carry any cached
                    # update info forward so a pending update isn't lost while
                    # the stack is down and reported as installed=0/latest=0.
                    service.update_info = previous_update_info
        if new_data.stacks_listed:
            self._last_listed_stacks = new_data.stacks

    def _schedule_release_probe(
        self,
        update_info: KomodoUpdateInfo,
        stack: KomodoStack,
        service: KomodoService,
        tags_cache: dict[str, list[str]],
    ) -> None:
        """Kick off the container inspect + releaseprobe lookup in the background.

        The inspect is needed for the container labels (list items don't carry
        them), and is a live periphery query. releaseprobe hits external registries and (for GitHub-hosted images) the GitHub
        API to resolve the real new version and changelog, which can be slow
        or rate-limited. Running it as a background task keeps it off the
        coordinator's update cycle - and, on the first update, off config
        entry setup - so a slow/unreachable registry can't cause a setup
        timeout. update_info starts with placeholder values (or, when the same
        container is probed again, the previous probe's result) and is mutated
        in place once the probe completes; _compute_update_info carries the
        same object forward across refreshes (see its cache check), so the
        update is picked up regardless of which refresh is current by the
        time it lands.
        """
        self.hass.async_create_background_task(
            self._async_probe_release_info(
                update_info, stack.id, stack.server_id, service.name, service.image, tags_cache
            ),
            name=f"komodo_release_probe_{service.name}",
        )

    async def _async_probe_release_info(
        self,
        update_info: KomodoUpdateInfo,
        stack_id: str,
        server_id: str | None,
        service_name: str,
        image: str,
        tags_cache: dict[str, list[str]],
    ) -> None:
        """Inspect the container, run the release probe, and notify entities."""
        labels, image_id = await self._inspect_container(stack_id, service_name)
        update_info.apply_labels(labels)
        self.async_update_listeners()
        digests = (
            await self._fetch_repo_digests(server_id, image_id)
            if image_id and server_id
            else []
        )
        # Probes of the same repository run one after the other, so the
        # second one finds the tag listing of the first in tags_cache.
        repository_lock = self._probe_repository_locks.setdefault(
            repository_name(image), asyncio.Lock()
        )
        async with repository_lock, self._probe_semaphore:
            await self._probe_release_info(update_info, image, labels, digests, tags_cache)
        self.async_update_listeners()

    async def _inspect_container(
        self, stack_id: str, service_name: str
    ) -> tuple[dict[str, str], str | None]:
        """Get the labels (including image labels) and image ID of a service's container."""
        try:
            async with asyncio.timeout(10):
                response = await self.my_api.read.inspectStackContainer(
                    InspectStackContainer(stack=stack_id, service=service_name)
                )
        except KomodoException as e:
            _LOGGER.debug(
                "Failed to inspect service %s in stack %s: %s", service_name, stack_id, e.error
            )
            return {}, None
        except Exception as e:
            _LOGGER.debug(
                "Failed to inspect service %s in stack %s: %s", service_name, stack_id, e
            )
            return {}, None
        labels = (response.config.labels if response.config else None) or {}
        return labels, response.image

    async def _fetch_repo_digests(self, server_id: str, image_id: str) -> list[str]:
        """Get the manifest digests (RepoDigests) of the image a container runs.

        releaseprobe matches these against the registry's version tags when
        the image uses a floating tag and its labels carry no usable version
        (e.g. one inherited from the base image).
        """
        try:
            async with asyncio.timeout(10):
                response = await self.my_api.read.inspectImage(
                    InspectImage(server=server_id, image=image_id)
                )
        except KomodoException as e:
            _LOGGER.debug("Failed to inspect image %s on %s: %s", image_id, server_id, e.error)
            return []
        except Exception as e:
            _LOGGER.debug("Failed to inspect image %s on %s: %s", image_id, server_id, e)
            return []
        return response.repo_digests or []

    async def _probe_release_info(
        self,
        update_info: KomodoUpdateInfo,
        image: str,
        labels: dict[str, str],
        digests: list[str],
        tags_cache: dict[str, list[str]],
    ) -> None:
        """Query releaseprobe for the real new version and release notes."""
        if not image:
            return
        try:
            # Passing the container's own labels lets releaseprobe resolve
            # the current version for floating tags (e.g. `latest`) and
            # skips a redundant registry round-trip for pinned ones. The
            # image's digests are the fallback if the labels carry no usable
            # version.
            check = await self.hass.async_add_executor_job(
                partial(
                    check_for_update,
                    image,
                    labels,
                    logger=_RELEASEPROBE_LOGGER,
                    current_digests=digests,
                    tags_cache=tags_cache,
                )
            )
        except UnknownVersionError as e:
            # Not a transient failure: the image uses a floating tag (e.g.
            # `latest`), its version label is missing or unusable, its digest
            # matches none of the registry's version tags and it has no
            # comparable revision, so there's nothing to compare against.
            # The entity says so in its release summary.
            _LOGGER.info(
                "Cannot determine the installed version of %s, so no new version "
                "or release notes can be shown: %s",
                image,
                e.reason,
            )
            update_info.apply_unknown_version(e, labels)
            return
        except InvalidImageReferenceError as e:
            # Not transient either: an image without a tag (or pinned by
            # digest only) has no version to compare.
            _LOGGER.info(
                "Cannot check %s for a new version or release notes: %s", image, e
            )
            update_info.apply_invalid_image(e, labels, digests)
            return
        except Exception as e:
            update_info.apply_failure(labels, str(e))
            _LOGGER.warning(
                "Failed to look up the new version and release notes for %s, retrying in %.0f min: %s",
                image,
                update_info.refresh_after / 60,
                e,
            )
            return
        update_info.apply_release_info(check)
