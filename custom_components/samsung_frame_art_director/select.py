"""Select platform for Samsung Frame Art Director."""
import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    ART_MOTION_TIMER_OPTIONS,
    CONF_DUID,
    CONF_ENABLE_ART_SETTINGS,
    CONF_MATTE_COLOR,
    CONF_MATTE_ENABLED,
    CONF_MATTE_STYLE,
    CONF_MOUNT_COLOR,
    CONF_PORTRAITS_TOGETHER,
    CONF_SLIDESHOW_SOURCE_TYPE,
    DEFAULT_ENABLE_ART_SETTINGS,
    DEFAULT_MATTE_COLOR,
    DEFAULT_MATTE_STYLE,
    DOMAIN,
    MATTE_COLORS,
    MATTE_STYLE_NONE,
    MATTE_STYLES,
    PORTRAITS_TOGETHER_OPTIONS,
    SLIDESHOW_SOURCE_FOLDER,
    SLIDESHOW_SOURCE_LIBRARY,
    SLIDESHOW_SOURCE_TAGS,
    portraits_together,
)
from .framing import DEFAULT_MOUNT, MOUNT_OPTIONS
from .runtime import SamsungFrameConfigEntry

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the select platform."""
    _LOGGER.debug("Setting up select platform for entry: %s", entry.entry_id)
    client = entry.runtime_data.client
    entities = [
        SamsungFrameMountColorSelect(entry),
        SamsungFramePortraitsSelect(entry),
        SamsungFrameSlideshowSourceSelect(entry),
        SamsungFrameMatteStyleSelect(entry),
        SamsungFrameMatteColorSelect(entry),
    ]
    if entry.options.get(CONF_ENABLE_ART_SETTINGS, DEFAULT_ENABLE_ART_SETTINGS):
        entities.append(SamsungFrameMotionTimerSelect(entry, client))
    async_add_entities(entities, True)


class SamsungFrameMountColorSelect(SelectEntity):
    """Choose the colour of the mount drawn around each photo."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Mount Colour"
    _attr_icon = "mdi:palette-swatch"
    _attr_options = MOUNT_OPTIONS

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_mount_color"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    async def async_added_to_hass(self) -> None:
        # Entering a custom colour also changes this choice.
        async def _updated(_hass, _entry) -> None:
            self.async_write_ha_state()

        self.async_on_remove(self._entry.add_update_listener(_updated))

    @property
    def current_option(self) -> str | None:
        option = self._entry.options.get(CONF_MOUNT_COLOR, DEFAULT_MOUNT)
        return option if option in MOUNT_OPTIONS else DEFAULT_MOUNT

    async def async_select_option(self, option: str) -> None:
        self.hass.config_entries.async_update_entry(
            self._entry, options={**self._entry.options, CONF_MOUNT_COLOR: option}
        )
        self.async_write_ha_state()


class SamsungFramePortraitsSelect(SelectEntity):
    """Choose how many portraits share the screen."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Portraits Together"
    _attr_icon = "mdi:view-column"
    _attr_options = PORTRAITS_TOGETHER_OPTIONS

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_portraits_together"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        return portraits_together(self._entry.options)

    async def async_select_option(self, option: str) -> None:
        self.hass.config_entries.async_update_entry(
            self._entry, options={**self._entry.options, CONF_PORTRAITS_TOGETHER: option}
        )
        self.async_write_ha_state()


class SamsungFrameSlideshowSourceSelect(SelectEntity):
    """Select entity to choose slideshow source type."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Slideshow Source"
    _attr_icon = "mdi:source-branch"
    _attr_options = [SLIDESHOW_SOURCE_FOLDER, SLIDESHOW_SOURCE_TAGS, SLIDESHOW_SOURCE_LIBRARY]

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the select entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_slideshow_source"
        # Use duid for device identifiers to ensure all platforms group together
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        """Return the selected entity option."""
        return self._entry.options.get(CONF_SLIDESHOW_SOURCE_TYPE, SLIDESHOW_SOURCE_FOLDER)

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        new_data = {**self._entry.options}
        new_data[CONF_SLIDESHOW_SOURCE_TYPE] = option
        
        self.hass.config_entries.async_update_entry(
            self._entry, options=new_data
        )
        self.async_write_ha_state()


class SamsungFrameMatteStyleSelect(SelectEntity):
    """Select the matte (border) style. 'none' disables the matte."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Matte Style"
    _attr_icon = "mdi:image-frame"
    _attr_options = MATTE_STYLES

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the select entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_matte_style"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        """Return the selected matte style."""
        style = self._entry.options.get(CONF_MATTE_STYLE)
        if style is None:
            # Legacy installs only had the matte_enabled on/off switch.
            if self._entry.options.get(CONF_MATTE_ENABLED):
                return DEFAULT_MATTE_STYLE
            return MATTE_STYLE_NONE
        return style if style in self._attr_options else MATTE_STYLE_NONE

    async def async_select_option(self, option: str) -> None:
        """Change the selected matte style."""
        new_data = {**self._entry.options}
        new_data[CONF_MATTE_STYLE] = option
        self.hass.config_entries.async_update_entry(self._entry, options=new_data)
        self.async_write_ha_state()


class SamsungFrameMatteColorSelect(SelectEntity):
    """Select the matte (border) color. Ignored when the style is 'none'."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Matte Color"
    _attr_icon = "mdi:palette"
    _attr_options = MATTE_COLORS

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the select entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_matte_color"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        """Return the selected matte color."""
        return self._entry.options.get(CONF_MATTE_COLOR, DEFAULT_MATTE_COLOR)

    async def async_select_option(self, option: str) -> None:
        """Change the selected matte color."""
        new_data = {**self._entry.options}
        new_data[CONF_MATTE_COLOR] = option
        self.hass.config_entries.async_update_entry(self._entry, options=new_data)
        self.async_write_ha_state()


class SamsungFrameMotionTimerSelect(SelectEntity):
    """Art Mode motion timer (auto-off after motion). Backed by the TV."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Motion Timer"
    _attr_icon = "mdi:timer-outline"
    _attr_options = ART_MOTION_TIMER_OPTIONS
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, client) -> None:
        self._entry = entry
        self._client = client
        self._current: str | None = None
        self._attr_unique_id = f"{entry.entry_id}_motion_timer"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        return self._current

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        val = await self._client.async_get_artmode_setting("motion_timer")
        val = str(val) if val is not None else None
        self._current = val if val in self._attr_options else None
        self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        await self._client.async_set_motion_timer(option)
        self._current = option
        self.async_write_ha_state()
