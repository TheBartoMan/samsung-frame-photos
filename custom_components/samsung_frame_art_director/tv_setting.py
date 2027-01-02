"""Settings kept on the TV itself: read when it is within reach, unavailable when not."""

from __future__ import annotations

from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import signal_tv_changed


class TvSettingMixin:
    """Read a setting once whenever the TV comes within reach.

    There is no regular polling, to save connections to the TV, so a change made
    with the remote shows after the TV has next been switched off and on.
    """

    _attr_should_poll = False

    @property
    def available(self) -> bool:
        return self._client.is_connected

    async def _async_read(self) -> None:
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal_tv_changed(self._entry.entry_id), self._async_tv_changed)
        )
        await self._async_tv_changed()

    async def _async_tv_changed(self) -> None:
        if self._client.is_connected:
            await self._async_read()
        self.async_write_ha_state()
