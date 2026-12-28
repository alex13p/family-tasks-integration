"""Family Tasks."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType

from . import http, services, websocket
from .const import DOMAIN
from .household import Household

type FamilyTasksConfigEntry = ConfigEntry[Household]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register what the apps, Claude and automations use."""
    websocket.async_register(hass)
    http.async_register(hass)
    await http.async_add_wall(hass)
    services.async_register(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FamilyTasksConfigEntry) -> bool:
    """Open the task database."""
    try:
        entry.runtime_data = await hass.async_add_executor_job(Household, hass)
    except OSError as err:
        raise ConfigEntryNotReady(f"Could not open the task folder: {err}") from err
    household = entry.runtime_data
    await household.async_add_due_jobs()
    # Just after midnight, when the date has changed.
    entry.async_on_unload(
        async_track_time_change(hass, household.async_add_due_jobs, hour=0, minute=1, second=0)
    )
    entry.async_on_unload(household.notifier.async_start())
    entry.async_on_unload(household.watcher.async_start())
    entry.async_on_unload(household.calendars.async_start())
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FamilyTasksConfigEntry) -> bool:
    """Close the task database. The tasks are kept, even if the integration is removed."""
    await entry.runtime_data.calendars.async_stop()
    await hass.async_add_executor_job(entry.runtime_data.engine.close)
    return True
