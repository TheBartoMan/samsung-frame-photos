"""Per-config-entry runtime state for Samsung Frame Art Director."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry

if TYPE_CHECKING:
    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

    from .api import SamsungFrameClient
    from .folder_show import FolderShow


@dataclass(slots=True)
class SamsungFrameRuntimeData:
    """Resources owned by one loaded Samsung Frame config entry."""

    client: SamsungFrameClient
    coordinator: DataUpdateCoordinator[dict[str, Any]] | None = None
    timer_unsub: Callable[[], None] | None = None
    slideshow_running: bool = False
    show: FolderShow | None = None
    look: str | None = None
    time_unsubs: list[Callable[[], None]] = field(default_factory=list)
    # A set time passed while no art was on screen: change it when art returns.
    change_due: bool = False
    # The TV has not been reached since startup: its saved sign-in is still to be checked.
    waiting: bool = False
    # Handshakes in a row that a TV left hanging while it was awake.
    unanswered: int = 0
    # When the TV was last tidied, on the monotonic clock.
    tidied: float | None = None


type SamsungFrameConfigEntry = ConfigEntry[SamsungFrameRuntimeData]
