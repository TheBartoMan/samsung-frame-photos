"""Show a folder of framed photos on one TV, and keep that TV tidy."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api import canonical_source_identity
from .const import (
    CONF_LIBRARY_DIR,
    CONF_MOUNT_COLOR,
    CONF_MOUNT_CUSTOM,
    CONF_RESIZE_MODE,
    DB_DIR,
    DEFAULT_LIBRARY_DIR,
    DEFAULT_RESIZE_MODE,
    DOMAIN,
    PHOTOS_EACH_DAY_ALL,
    photos_each_day,
    portraits_together,
    resolve_matte,
)
from .faces import FACE_REQUIREMENT, find_people
from .file_access import UnsafeLocalPathError, ensure_allowed_local_path
from .framing import (
    DEFAULT_MOUNT,
    FolderFramer,
    FrameSettings,
    FramingError,
    Item,
    Photo,
    render,
)

if TYPE_CHECKING:
    from .api import SamsungFrameClient

_LOGGER = logging.getLogger(__name__)
MAX_ATTEMPTS = 5


def frame_settings(options) -> FrameSettings:
    """Read the framing choices from the entry options."""
    daily = photos_each_day(options)
    return FrameSettings(
        mount=options.get(CONF_MOUNT_COLOR, DEFAULT_MOUNT),
        custom=options.get(CONF_MOUNT_CUSTOM, ""),
        together=int(portraits_together(options)),
        resize=options.get(CONF_RESIZE_MODE, DEFAULT_RESIZE_MODE),
        daily=0 if daily == PHOTOS_EACH_DAY_ALL else int(daily),
        day=dt_util.now().date().isoformat(),
    )


class FolderShow:
    """Own the photo order and uploads for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SamsungFrameClient) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._framers: dict[str, FolderFramer] = {}
        self._detector_checked = False
        self._preparing: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    @property
    def settings(self) -> FrameSettings:
        return frame_settings(self._entry.options)

    def _allowed(self, path: str) -> bool:
        try:
            ensure_allowed_local_path(self._hass, path)
        except UnsafeLocalPathError:
            return False
        return True

    async def _async_framer(self, folder: str | None = None) -> FolderFramer | None:
        folder = folder or self._entry.options.get(CONF_LIBRARY_DIR) or DEFAULT_LIBRARY_DIR

        def _create() -> FolderFramer | None:
            path = os.path.expanduser(folder)
            if not os.path.isabs(path):
                path = os.path.join(DEFAULT_LIBRARY_DIR, path)
            try:
                path = str(ensure_allowed_local_path(self._hass, path))
            except UnsafeLocalPathError:
                _LOGGER.error("The photo folder is outside the allowed media folders")
                return None
            if path not in self._framers:
                name = hashlib.sha256(path.encode()).hexdigest()[:8]
                state = self._hass.config.path(DB_DIR, f"photo_order_{self._entry.entry_id}_{name}.json")
                self._framers[path] = FolderFramer(path, state, self._allowed, find_people)
            return self._framers[path]

        return await asyncio.to_thread(_create)

    async def _async_send(self, framer: FolderFramer, item: Item, only_over_art: bool = False) -> str | None:
        settings = self.settings

        async def _draw() -> bytes:
            return await asyncio.to_thread(
                render, [photo.path for photo in item.photos], settings, [photo.people for photo in item.photos]
            )

        return await self._client.async_upload_image(
            _draw,
            # The mount is part of the picture, so never add the TV's own too.
            matte="none" if settings.framed else resolve_matte(self._entry.options),
            source_file=framer.identity(item, settings),
            only_over_art=only_over_art,
        )

    def prepare_soon(self) -> None:
        """Start preparing new portraits unless that is already under way."""
        if self._preparing is None or self._preparing.done():
            self._preparing = self._entry.async_create_background_task(
                self._hass, self.async_prepare(), "samsung_frame_prepare"
            )

    async def async_prepare(self) -> None:
        """Get new portraits ready in the background, a few at a time."""
        if self.settings.together < 2 or not self.settings.framed:
            return
        if self.settings.together == 3:
            await self._async_install_detector()
        while (framer := await self._async_framer()) is not None:
            await asyncio.to_thread(framer.prepare)
            await asyncio.to_thread(framer.plan, self.settings)
            if not framer.remaining:
                return
            await asyncio.sleep(1)

    async def _async_install_detector(self) -> None:
        """Install the face detector once; without it nothing is cropped."""
        if self._detector_checked:
            return
        self._detector_checked = True
        from homeassistant.requirements import async_process_requirements

        try:
            await async_process_requirements(self._hass, DOMAIN, [FACE_REQUIREMENT])
        except Exception as err:  # noqa: BLE001 - photos must show without it
            _LOGGER.warning("The face detector could not be installed: %s", err)

    async def async_show_next(self, folder: str | None = None, only_over_art: bool = False) -> bool:
        """Show the next photo or group. Unreadable photos are skipped.

        ``only_over_art`` gives up if somebody starts watching meanwhile.
        """
        async with self._lock:
            if self.settings.together == 3:
                await self._async_install_detector()
            if (framer := await self._async_framer(folder)) is None:
                return False
            for _ in range(MAX_ATTEMPTS):
                item = await asyncio.to_thread(framer.next_item, self.settings)
                if item is None:
                    _LOGGER.warning("No photos to show in %s", framer.folder)
                    return False
                try:
                    content_id = await self._async_send(framer, item, only_over_art)
                except FramingError as err:
                    _LOGGER.debug("Could not draw %s", err)
                    await asyncio.to_thread(framer.mark_unreadable, item)
                    continue
                if not content_id:
                    return False
                await asyncio.to_thread(framer.mark_shown, item)
                return True
            _LOGGER.warning("None of the last %s pictures could be drawn, so the photo stays as it is", MAX_ATTEMPTS)
            return False

    async def async_refresh_current(self) -> bool:
        """Redraw the picture on screen, such as after a colour change."""
        async with self._lock:
            if (framer := await self._async_framer()) is None:
                return False
            item = await asyncio.to_thread(framer.last_item, self.settings)
            if item is None:
                return False
            try:
                return bool(await self._async_send(framer, item, only_over_art=True))
            except FramingError as err:
                _LOGGER.warning("Could not draw %s", err)
                return False

    async def async_show_file(self, path: str) -> str | None:
        """Show one chosen photo, such as from the gallery, in its own mount."""
        async with self._lock:
            framer = await self._async_framer()
            if framer is None:
                return None

            def _item() -> Item:
                stat = os.stat(path)
                return Item((Photo(path, path, stat.st_size, stat.st_mtime_ns, 0, False, 0),))

            return await self._async_send(framer, await asyncio.to_thread(_item))

    async def async_cleanup(self, params: dict) -> dict:
        """Tidy the TV: removed or re-framed photos first, then the limit."""
        framer = await self._async_framer()
        stale = None
        if framer is not None:
            settings = self.settings

            def _live() -> set[str]:
                return {
                    canonical_source_identity(self._hass, framer.identity(item, settings))
                    for item in framer.plan(settings)
                }

            live = await asyncio.to_thread(_live)
            root, folder = framer.identity_root, framer.folder + os.sep
            # An empty plan may just be a network folder that is offline.
            if live:

                def stale(source: str) -> bool:
                    if source.startswith(root):
                        return source not in live
                    return source.startswith(folder) and not os.path.exists(source)

        return await self._client.async_cleanup_storage(**params, stale_source=stale)
