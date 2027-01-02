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
    CHOICE_NEVER,
    CHOICE_NO_TIME,
    CONF_CHANGE_TIMES,
    CONF_DUID,
    CONF_ENABLE_ART_SETTINGS,
    CONF_MATTE_COLOR,
    CONF_MATTE_ENABLED,
    CONF_MATTE_STYLE,
    CONF_MOUNT_COLOR,
    CONF_MOUNT_CUSTOM,
    CONF_PHOTOS_EACH_DAY,
    CONF_PORTRAITS_TOGETHER,
    CONF_SLIDESHOW_ENABLED,
    CONF_SLIDESHOW_INTERVAL,
    CONF_SLIDESHOW_SOURCE_TYPE,
    DEFAULT_ENABLE_ART_SETTINGS,
    DEFAULT_MATTE_COLOR,
    DEFAULT_MATTE_STYLE,
    DEFAULT_SLIDESHOW_INTERVAL,
    DOMAIN,
    INTERVAL_MINUTES,
    MATTE_COLORS,
    MATTE_STYLE_NONE,
    MATTE_STYLES,
    PHOTOS_EACH_DAY_OPTIONS,
    PORTRAITS_TOGETHER_OPTIONS,
    SLIDESHOW_SOURCE_FOLDER,
    SLIDESHOW_SOURCE_LIBRARY,
    SLIDESHOW_SOURCE_TAGS,
    interval_label,
    parse_change_times,
    photos_each_day,
    portraits_together,
)
from .framing import DEFAULT_MOUNT, MOUNT_CUSTOM, MOUNT_OPTIONS
from .runtime import SamsungFrameConfigEntry
from .tv_setting import TvSettingMixin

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
        SamsungFrameIntervalSelect(entry),
        SamsungFrameChangeTimeSelect(entry),
        SamsungFramePhotosEachDaySelect(entry),
        SamsungFrameMountColorSelect(entry),
        SamsungFramePortraitsSelect(entry),
        SamsungFrameSlideshowSourceSelect(entry),
        SamsungFrameMatteStyleSelect(entry),
        SamsungFrameMatteColorSelect(entry),
    ]
    if entry.options.get(CONF_ENABLE_ART_SETTINGS, DEFAULT_ENABLE_ART_SETTINGS):
        entities.append(SamsungFrameMotionTimerSelect(entry, client))
    async_add_entities(entities, True)


class _SamsungFrameChoice(SelectEntity):
    """A ready-made choice kept in the entry options."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: ConfigEntry, suffix: str) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{suffix}"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    async def async_added_to_hass(self) -> None:
        # The same setting can also be changed elsewhere.
        async def _updated(_hass, _entry) -> None:
            self.async_write_ha_state()

        self.async_on_remove(self._entry.add_update_listener(_updated))

    def _save(self, **changes) -> None:
        self.hass.config_entries.async_update_entry(self._entry, options={**self._entry.options, **changes})
        self.async_write_ha_state()


class SamsungFrameIntervalSelect(_SamsungFrameChoice):
    """How long each photo stays; covers the slideshow switch and its minutes."""

    _attr_name = "Change Photo Every"
    _attr_icon = "mdi:timer-refresh"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "photo_interval")

    def _minutes(self) -> float:
        """Return the minutes in use, or 0 when photos do not change."""
        if not self._entry.options.get(CONF_SLIDESHOW_ENABLED, False):
            return 0
        return max(0, self._entry.options.get(CONF_SLIDESHOW_INTERVAL, DEFAULT_SLIDESHOW_INTERVAL))

    def _choices(self) -> dict[str, float]:
        # Keep any other number of minutes that was set before.
        minutes = sorted({*INTERVAL_MINUTES, self._minutes()} - {0})
        return {CHOICE_NEVER: 0, **{interval_label(value): value for value in minutes}}

    @property
    def options(self) -> list[str]:
        return list(self._choices())

    @property
    def current_option(self) -> str | None:
        minutes = self._minutes()
        return interval_label(minutes) if minutes else CHOICE_NEVER

    async def async_select_option(self, option: str) -> None:
        minutes = self._choices()[option]
        if minutes:
            self._save(**{CONF_SLIDESHOW_ENABLED: True, CONF_SLIDESHOW_INTERVAL: minutes})
        else:
            self._save(**{CONF_SLIDESHOW_ENABLED: False})


class SamsungFrameChangeTimeSelect(_SamsungFrameChoice):
    """A time of day to change the photo as well."""

    _attr_name = "Also Change At"
    _attr_icon = "mdi:clock-outline"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "change_time")

    @property
    def options(self) -> list[str]:
        times = {f"{hour:02}:{minute:02}" for hour in range(24) for minute in (0, 30)}
        # Keep any other time, or list of times, that was set before.
        return [CHOICE_NO_TIME, *sorted(times | ({self.current_option} - {CHOICE_NO_TIME}))]

    @property
    def current_option(self) -> str | None:
        times = parse_change_times(self._entry.options.get(CONF_CHANGE_TIMES))
        return ", ".join(f"{hour:02}:{minute:02}" for hour, minute in times) or CHOICE_NO_TIME

    async def async_select_option(self, option: str) -> None:
        self._save(**{CONF_CHANGE_TIMES: "" if option == CHOICE_NO_TIME else option})


class SamsungFramePhotosEachDaySelect(_SamsungFrameChoice):
    """How many photos take part each day, so a large album need not all be on the TV."""

    _attr_name = "Photos Each Day"
    _attr_icon = "mdi:calendar-today"
    _attr_options = PHOTOS_EACH_DAY_OPTIONS

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "photos_each_day")

    @property
    def current_option(self) -> str | None:
        return photos_each_day(self._entry.options)

    async def async_select_option(self, option: str) -> None:
        self._save(**{CONF_PHOTOS_EACH_DAY: option})


class SamsungFrameMountColorSelect(SelectEntity):
    """Choose the colour of the mount drawn around each photo."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Border Colour"
    _attr_icon = "mdi:palette-swatch"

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
    def options(self) -> list[str]:
        """Offer Custom only once there is a custom colour to use."""
        custom = self._entry.options.get(CONF_MOUNT_CUSTOM) or self.current_option == MOUNT_CUSTOM
        return [option for option in MOUNT_OPTIONS if custom or option != MOUNT_CUSTOM]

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
    _attr_name = "Portraits Side by Side"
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


class SamsungFrameMotionTimerSelect(TvSettingMixin, SelectEntity):
    """Art Mode motion timer (auto-off after motion). Backed by the TV."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Motion Timer"
    _attr_icon = "mdi:timer-outline"
    _attr_options = ART_MOTION_TIMER_OPTIONS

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

    async def _async_read(self) -> None:
        val = await self._client.async_get_artmode_setting("motion_timer")
        val = str(val) if val is not None else None
        self._current = val if val in self._attr_options else None

    async def async_select_option(self, option: str) -> None:
        await self._client.async_set_motion_timer(option)
        self._current = option
        self.async_write_ha_state()
