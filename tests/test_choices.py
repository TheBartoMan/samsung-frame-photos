"""Pick-lists that replace typing numbers, times and colours."""
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.samsung_frame_art_director.const import DOMAIN
from custom_components.samsung_frame_art_director.framing import MOUNT_COLORS, parse_hex
from custom_components.samsung_frame_art_director.select import (
    SamsungFrameChangeTimeSelect,
    SamsungFrameIntervalSelect,
    SamsungFrameMountColorSelect,
)


def _make(hass, kind, **options):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options=options)
    entry.add_to_hass(hass)
    entity = kind(entry)
    entity.hass = hass
    entity.async_write_ha_state = lambda: None
    return entry, entity


@pytest.mark.parametrize(
    ("options", "shown"),
    [
        ({}, "Never"),
        ({"slideshow_enabled": False, "slideshow_interval": 5}, "Never"),
        ({"slideshow_enabled": True, "slideshow_interval": 0}, "Never"),
        ({"slideshow_enabled": True}, "15 minutes"),
        ({"slideshow_enabled": True, "slideshow_interval": 0.5}, "30 seconds"),
        ({"slideshow_enabled": True, "slideshow_interval": 3}, "3 minutes"),
        ({"slideshow_enabled": True, "slideshow_interval": 60}, "1 hour"),
        ({"slideshow_enabled": True, "slideshow_interval": 1440}, "1 day"),
        ({"slideshow_enabled": True, "slideshow_interval": 7}, "7 minutes"),
    ],
)
async def test_interval_shows_what_is_set(hass, options, shown):
    _, entity = _make(hass, SamsungFrameIntervalSelect, **options)
    assert entity.current_option == shown
    assert shown in entity.options
    assert len(set(entity.options)) == len(entity.options)


async def test_interval_sets_switch_and_minutes(hass):
    entry, entity = _make(hass, SamsungFrameIntervalSelect, mount_color="Navy")
    for option in entity.options[1:]:
        await entity.async_select_option(option)
        assert entry.options["slideshow_enabled"] is True
        assert entity.current_option == option
    await entity.async_select_option("2 hours")
    assert entry.options["slideshow_interval"] == 120
    await entity.async_select_option("Never")
    assert entry.options["slideshow_enabled"] is False
    assert entry.options["slideshow_interval"] == 120
    assert entry.options["mount_color"] == "Navy"


async def test_change_time(hass):
    entry, entity = _make(hass, SamsungFrameChangeTimeSelect)
    assert entity.current_option == "No set time"
    assert len(entity.options) == 49
    await entity.async_select_option("18:30")
    assert entry.options["change_times"] == "18:30"
    assert entity.current_option == "18:30"
    await entity.async_select_option("No set time")
    assert entry.options["change_times"] == ""


async def test_times_typed_before_are_kept(hass):
    _, entity = _make(hass, SamsungFrameChangeTimeSelect, change_times="18:05, 8:00")
    assert entity.current_option == "08:00, 18:05"
    assert entity.current_option in entity.options


async def test_custom_colour_is_offered_only_when_there_is_one(hass):
    _, entity = _make(hass, SamsungFrameMountColorSelect)
    assert "Custom" not in entity.options
    _, entity = _make(hass, SamsungFrameMountColorSelect, mount_custom_color="#335544")
    assert "Custom" in entity.options
    _, entity = _make(hass, SamsungFrameMountColorSelect, mount_color="Custom")
    assert entity.current_option in entity.options
    assert all(parse_hex(value) for value in MOUNT_COLORS.values())
