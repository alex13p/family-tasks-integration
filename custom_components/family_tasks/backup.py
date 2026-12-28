"""Makes the task database safe to copy while Home Assistant backs itself up."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .household import NotRunning, async_household


async def async_pre_backup(hass: HomeAssistant) -> None:
    """Prepare for a backup."""
    try:
        engine = async_household(hass).engine
    except NotRunning:
        return
    await hass.async_add_executor_job(engine.begin_backup)


async def async_post_backup(hass: HomeAssistant) -> None:
    """Return to normal after a backup."""
    try:
        engine = async_household(hass).engine
    except NotRunning:
        return
    await hass.async_add_executor_job(engine.end_backup)
