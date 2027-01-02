"""Text platform for Samsung Frame Art Director."""
import logging

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CHANGE_TIMES_PATTERN,
    CONF_CHANGE_TIMES,
    CONF_DUID,
    CONF_MOUNT_COLOR,
    CONF_MOUNT_CUSTOM,
    CONF_SLIDESHOW_FILTER,
    DOMAIN,
)
from .framing import MOUNT_CUSTOM

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the text platform."""
    _LOGGER.debug("Setting up text platform for entry: %s", entry.entry_id)
    async_add_entities([SamsungFrameSlideshowFilterText(entry), SamsungFrameCustomMountText(entry), SamsungFrameChangeTimesText(entry)], True)


class SamsungFrameSlideshowFilterText(TextEntity):
    """Text entity to filter slideshow (Folder filters or Tag list)."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Slideshow Filter"
    _attr_icon = "mdi:filter-variant"
    _attr_native_min = 0
    _attr_native_max = 255

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the text entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_slideshow_filter"
        # Use duid for device identifiers to ensure all platforms group together
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def native_value(self) -> str:
        """Return the value reported by the text entity."""
        # Fallback for folder: use the old key if new filter is empty, for backward compatibility
        val = self._entry.options.get(CONF_SLIDESHOW_FILTER)
        if val is None:
            val = ""
        return val

    async def async_set_value(self, value: str) -> None:
        """Change the value."""
        new_data = {**self._entry.options}
        new_data[CONF_SLIDESHOW_FILTER] = value

        self.hass.config_entries.async_update_entry(
            self._entry, options=new_data
        )
        self.async_write_ha_state()


class SamsungFrameCustomMountText(TextEntity):
    """A mount colour of the user's own, such as #335544."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Own Border Colour"
    _attr_entity_registry_enabled_default = False  # the pick-list suits most people
    _attr_icon = "mdi:eyedropper"
    _attr_native_max = 7
    _attr_pattern = r"^(#?[0-9a-fA-F]{6})?$"

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_mount_custom_color"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def native_value(self) -> str:
        return self._entry.options.get(CONF_MOUNT_CUSTOM, "")

    async def async_set_value(self, value: str) -> None:
        """Save the colour and start using it."""
        options = {**self._entry.options, CONF_MOUNT_CUSTOM: value}
        if value:
            options[CONF_MOUNT_COLOR] = MOUNT_CUSTOM
        self.hass.config_entries.async_update_entry(self._entry, options=options)
        self.async_write_ha_state()


class SamsungFrameChangeTimesText(TextEntity):
    """Times of day to change the photo, such as 08:00, 18:00."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Change Photo At"
    _attr_entity_registry_enabled_default = False  # the pick-list suits most people
    _attr_icon = "mdi:clock-outline"
    _attr_native_max = 255
    _attr_pattern = CHANGE_TIMES_PATTERN

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_change_times"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def native_value(self) -> str:
        return self._entry.options.get(CONF_CHANGE_TIMES, "")

    async def async_set_value(self, value: str) -> None:
        """Save the times; blank turns this off."""
        self.hass.config_entries.async_update_entry(
            self._entry, options={**self._entry.options, CONF_CHANGE_TIMES: value.strip()}
        )
        self.async_write_ha_state()
