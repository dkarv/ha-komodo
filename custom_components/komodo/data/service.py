from komodo_api.types import (
    StackServiceWithUpdate,
    ContainerListItem,
    ContainerStateStatusEnum,
    ContainerStats,
)
from releaseprobe import (
    InvalidImageReferenceError,
    UnknownVersionError,
    UpdateCheck,
    probe_labels,
    short_digest,
)
from releaseprobe.changelog import ReleaseNote

from ..utils import parse_docker_percent, parse_docker_size, split_docker_pair


def _format_release_notes(notes: list[ReleaseNote]) -> str:
    """Render pending release notes as markdown, newest first."""
    sections = []
    for note in reversed(notes):
        header = f"## {note.name or note.version}"
        if note.url:
            header += f"\n{note.url}"
        sections.append(f"{header}\n\n{note.body or ''}".strip())
    return "\n\n---\n\n".join(sections)


# How long a probe result is reused before releaseprobe is asked again.
UPDATE_INFO_TTL = 7200
# Retry delays after transient probe failures (network errors, registry rate
# limits), doubling per consecutive failure up to UPDATE_INFO_TTL.
FAILURE_RETRY_BASE = 300


class KomodoUpdateInfo:
    """Update information for a service."""

    current_version: str
    new_version: str
    info_updated_at: float
    refresh_after: float
    failures: int
    release_summary: str | None
    release_url: str | None
    release_notes: str | None

    def __init__(
        self,
        updated_at: float,
        failures: int = 0,
        container: tuple[str | None, str] | None = None,
    ):
        self.info_updated_at = updated_at
        self.refresh_after = UPDATE_INFO_TTL
        # Consecutive transient failures of earlier probes, for the backoff.
        self.failures = failures
        # The (container id, image) this info was probed for, so a result is
        # only carried into a reprobe of that same container.
        self.container = container
        # True once a probe has resolved current_version: from then on it
        # beats the raw label (see reprobe and apply_labels).
        self.version_resolved = False
        self._clear_result()

    def _clear_result(self) -> None:
        """Show placeholders until a probe result is applied."""
        self.current_version = "0"
        self.new_version = "update available"
        self.release_summary = None
        self.release_url = None
        self.release_notes = None

    def reprobe(self, updated_at: float) -> "KomodoUpdateInfo":
        """New info for probing the same container again once this one expired.

        It shows this info's result until the new probe's result is applied,
        so the entity doesn't fall back to the placeholders (and the label
        version) for as long as the probe takes, every UPDATE_INFO_TTL.
        """
        info = KomodoUpdateInfo(updated_at, self.failures, self.container)
        info.version_resolved = self.version_resolved
        info.current_version = self.current_version
        info.new_version = self.new_version
        info.release_summary = self.release_summary
        info.release_url = self.release_url
        info.release_notes = self.release_notes
        return info

    def probed_for(self, container_id: str | None, image: str) -> bool:
        """True when this info was probed for this container and image."""
        return self.container is not None and self.container == (container_id, image)

    def is_fresh(self, now: float) -> bool:
        """True while this info may be reused instead of probing again."""
        return (now - self.info_updated_at) < self.refresh_after

    def apply_labels(self, labels: dict[str, str]) -> None:
        """Show the container's labeled version until the probe has checked it."""
        if self.version_resolved:
            # A probe's resolved version is better than the raw label.
            return
        self.current_version = labels.get("org.opencontainers.image.version", "0")

    def apply_release_info(self, check: UpdateCheck) -> None:
        """Apply the result of a releaseprobe update check."""
        self._clear_result()
        self.version_resolved = True
        self.failures = 0
        # The version releaseprobe actually compared, not the raw label
        # (which may be the base image's, e.g. `24.04`, or a branch name).
        self.current_version = check.current_version
        if check.latest_version:
            self.new_version = check.latest_version
        if check.release_notes:
            latest_note = check.release_notes[-1]
            self.release_summary = latest_note.name or latest_note.version
            self.release_notes = _format_release_notes(check.release_notes) or None
            # Prefer the specific release page over the generic repo URL.
            self.release_url = latest_note.url
        elif not check.latest_version:
            # Komodo sees a newer image, but its version is the installed one:
            # a rebuild of the same version (or revision) under the same tag.
            self.release_summary = "New image build, no new version or release notes"
        if self.release_url is None and check.latest_info:
            self.release_url = check.latest_info.release_notes_url()
        if self.release_url is None:
            self.release_url = check.current_info.release_notes_url()

    def apply_unknown_version(self, err: UnknownVersionError, labels: dict[str, str]) -> None:
        """The installed version can't be determined: say so instead of guessing."""
        current_info = err.current_info or probe_labels(labels)
        self._apply_unknown(err.installed_version, err.reason, current_info.release_notes_url())

    def apply_invalid_image(
        self, err: InvalidImageReferenceError, labels: dict[str, str], digests: list[str]
    ) -> None:
        """The image reference has no tag to check (e.g. pinned by digest only)."""
        installed = next((short for d in digests if (short := short_digest(d))), "unknown")
        self._apply_unknown(installed, str(err), probe_labels(labels).release_notes_url())

    def _apply_unknown(self, installed: str, reason: str, release_url: str | None) -> None:
        self._clear_result()
        self.version_resolved = True
        self.failures = 0
        self.current_version = installed
        self.release_summary = f"Couldn't determine the installed version ({reason})"
        self.release_url = release_url

    def apply_failure(self, labels: dict[str, str], reason: str) -> None:
        """A transient failure: show it and retry sooner than the regular TTL."""
        self.release_summary = f"Couldn't look up the new version: {reason}"
        self.release_url = probe_labels(labels).release_notes_url()
        self.refresh_after = min(FAILURE_RETRY_BASE * 2**self.failures, UPDATE_INFO_TTL)
        self.failures += 1


class KomodoService:
    """Wrapper for a stack service (container)."""

    name: str
    image: str
    update_available: bool
    state: ContainerStateStatusEnum | None
    container_id: str | None
    stats: ContainerStats | None
    update_info: KomodoUpdateInfo | None

    def __init__(self, item: StackServiceWithUpdate, update_info: KomodoUpdateInfo | None = None):
        self.name = item.service
        self.image = item.image
        self.update_available = item.update_available
        self.state = None
        self.container_id = None
        self.stats = None
        if item.update_available:
            self.update_info = update_info
        else:
            self.update_info = None

    @property
    def has_container(self) -> bool:
        """True when Komodo reported a container for this service."""
        return self.state is not None

    def apply_container(self, container: ContainerListItem) -> None:
        """Apply the container summary from ListAllStackServices.

        Note: Komodo core never sends `labels` in container list items (too
        big, skip_serializing on the Rust side), so those have to come from
        inspectStackContainer - see KomodoCoordinator._fetch_container_labels.
        """
        self.state = container.state
        self.container_id = container.id
        self.stats = container.stats
        if container.image:
            self.image = container.image

    def _stats_pair(self, field: str) -> tuple[float | None, float | None]:
        """Parse a 'a / b' docker stats field into two byte values."""
        if self.stats is None:
            return None, None
        first, second = split_docker_pair(getattr(self.stats, field))
        return parse_docker_size(first), parse_docker_size(second)

    @property
    def cpu_percent(self) -> float | None:
        """CPU usage of the container in percent (can exceed 100 on multi-core)."""
        if self.stats is None:
            return None
        return parse_docker_percent(self.stats.cpu_perc)

    @property
    def memory_used_bytes(self) -> float | None:
        """Memory used by the container, in bytes."""
        return self._stats_pair("mem_usage")[0]

    @property
    def network_rx_bytes(self) -> float | None:
        """Network bytes received by the container."""
        return self._stats_pair("net_io")[0]

    @property
    def network_tx_bytes(self) -> float | None:
        """Network bytes sent by the container."""
        return self._stats_pair("net_io")[1]

    @property
    def block_read_bytes(self) -> float | None:
        """Bytes read from block devices by the container."""
        return self._stats_pair("block_io")[0]

    @property
    def block_write_bytes(self) -> float | None:
        """Bytes written to block devices by the container."""
        return self._stats_pair("block_io")[1]

    def apply_update_info(
        self,
        update_info: KomodoUpdateInfo,
    ) -> None:
        """Apply new update info."""
        self.update_info = update_info
