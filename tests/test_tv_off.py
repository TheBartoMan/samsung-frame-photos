"""Starting while the TV is off, and finding it again when it comes on."""
import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.samsung_frame_art_director.api import (
    AuthenticationRejectedError,
    DeviceUnavailableError,
    PairingTimeoutError,
    SamsungFrameClient,
)
from custom_components.samsung_frame_art_director.const import DOMAIN


class Tv:
    """A TV that can be off, in standby or on."""

    def __init__(self):
        self.power, self.art, self.brightness = "off", "on", 4

    def module(self):
        tv = self

        class Art:
            def get_artmode(self):
                return tv.art

            def get_current(self):
                return {"content_id": "MY_F1"}

            def get_brightness(self):
                return {"value": tv.brightness}

            def get_color_temperature(self):
                return {"value": 0}

            def get_artmode_settings(self, _setting):
                raise ValueError("error number -9")

            def close(self):
                pass

        class SamsungTVWS:
            def __init__(self, *_args, **_kwargs):
                self.token = "t"

            def _check(self):
                if tv.power == "off":
                    raise OSError("unreachable")

            def art(self):
                self._check()
                return Art()

            def rest_device_info(self):
                self._check()
                return {"device": {"PowerState": tv.power}}

            def close(self):
                pass

        return SimpleNamespace(SamsungTVWS=SamsungTVWS)


@pytest.fixture
async def started(hass, tmp_path):
    tv = Tv()
    library = tmp_path / "library"
    library.mkdir()
    hass.config.media_dirs = {"local": str(library)}
    hass.config.config_dir = str(tmp_path / "config")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Samsung Frame",
        version=3,
        data={"host": "1.2.3.4", "token": "t"},
        options={"library_dir": str(library), "inbox_dir": str(tmp_path / "config" / "in"), "portraits_together": "1"},
    )
    entry.add_to_hass(hass)
    signed_in = AsyncMock(side_effect=DeviceUnavailableError("off"))
    with (
        patch.dict("sys.modules", {"samsungtvws": tv.module()}),
        patch.object(SamsungFrameClient, "async_connect_and_pair", signed_in),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        ids = {
            e.unique_id.removeprefix(f"{entry.entry_id}_"): e.entity_id for e in er.async_get(hass).entities.values()
        }

        async def poll():
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31 * (poll.count + 1)))
            poll.count += 1
            await hass.async_block_till_done(wait_background_tasks=True)

        poll.count = 0
        yield SimpleNamespace(
            entry=entry, tv=tv, signed_in=signed_in, poll=poll, state=lambda key: hass.states.get(ids[key]).state, ids=ids
        )
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


async def test_settings_work_while_the_tv_is_off(hass, started):
    assert started.entry.state is ConfigEntryState.LOADED
    assert started.state("mount_color") == "Off-white"
    assert started.state("art_brightness") == "unavailable"
    await hass.services.async_call(
        "select", "select_option", {"entity_id": started.ids["photo_interval"], "option": "10 minutes"}, blocking=True
    )
    assert started.entry.options["slideshow_interval"] == 10
    assert started.state("photo_interval") == "10 minutes"


async def test_tv_is_found_when_it_comes_on(hass, started, caplog):
    caplog.set_level(logging.INFO)
    for _ in range(4):
        await started.poll()
    asked = started.signed_in.await_count
    assert asked == 6  # at startup, straight after, and at every check since
    started.tv.power = "standby"
    await started.poll()
    assert started.signed_in.await_count == asked  # a sleeping TV is left alone
    assert not [r for r in caplog.records if r.levelname == "ERROR" and r.exc_info]

    started.signed_in.side_effect = None
    started.tv.power = "on"
    await started.poll()
    assert started.signed_in.await_count == asked + 1
    assert started.state("art_brightness") == "4"
    player = next(e for e in hass.states.async_all("media_player"))
    assert player.state == "on"

    started.tv.power = "off"
    await started.poll()
    assert started.state("art_brightness") == "unavailable"
    assert started.state("mount_color") == "Off-white"
    started.tv.power, started.tv.brightness = "on", 7
    await started.poll()
    assert started.state("art_brightness") == "7"  # read again, as it was changed with the remote
    assert started.signed_in.await_count == asked + 1


async def test_only_repeated_silence_or_a_rejection_asks_the_user(hass, started):
    def asking():
        return [flow for flow in hass.config_entries.flow.async_progress() if flow["context"]["source"] == "reauth"]

    started.tv.power = "on"
    started.signed_in.side_effect = PairingTimeoutError("hung")
    await started.poll()
    await started.poll()
    assert not asking()
    await started.poll()
    assert len(asking()) == 1


async def test_rejection_asks_at_once(hass, started):
    started.tv.power = "on"
    started.signed_in.side_effect = AuthenticationRejectedError("no")
    await started.poll()
    assert [flow for flow in hass.config_entries.flow.async_progress() if flow["context"]["source"] == "reauth"]
