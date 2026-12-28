"""Connects the task rules to this Home Assistant: its people, its clock and its folder."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from homeassistant.auth.models import User
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .calendars import Calendars
from .const import DATABASE, DOMAIN, FOLDER, PHOTOS
from .engine import Actor, TaskEngine
from .notifier import Notifier
from .photos import PhotoFolder
from .watcher import Watcher

SIGNAL_CHANGED = f"{DOMAIN}_changed"


class NotRunning(HomeAssistantError):
    """Family Tasks has not been added, or is still starting."""


class Household:
    """The open task database and photo folder."""

    signal = SIGNAL_CHANGED

    def __init__(self, hass: HomeAssistant) -> None:
        """Open the files. This reads and writes the disk, so it runs in a worker thread."""
        folder = Path(hass.config.path(FOLDER))
        folder.mkdir(mode=0o700, exist_ok=True)
        self._hass = hass
        self.engine = TaskEngine(str(folder / DATABASE), dt_util.now)
        self.photos = PhotoFolder(folder / PHOTOS)
        self.notifier = Notifier(hass, self)
        self.watcher = Watcher(hass, self)
        self.calendars = Calendars(hass, self)
        for photo_id in self.engine.tidy():
            self.photos.remove(photo_id)

    async def async_apply(self, actor: Actor, operation: Mapping[str, Any]) -> dict[str, Any]:
        """Apply one operation, then tell every open app that something changed."""
        result = await self._hass.async_add_executor_job(self.engine.apply, actor, operation)
        if result["status"] == "applied":
            async_dispatcher_send(self._hass, SIGNAL_CHANGED)
            fields = result["task"]["fields"] if "task" in result else {}
            if fields.get("kind") == "asset" or fields.get("schedule"):
                await self.async_add_due_jobs()
        return result

    @callback
    def async_people(self) -> list[dict[str, Any]]:
        """Return the people in Home Assistant."""
        return async_people(self._hass)

    @callback
    def async_actor(self, user: User, source: str) -> Actor:
        """Describe who is asking."""
        return async_actor(self._hass, user, source)

    async def async_add_due_jobs(self, *_: Any) -> None:
        """Add the maintenance tasks whose time has come."""
        if await self._hass.async_add_executor_job(self.engine.add_due_jobs):
            async_dispatcher_send(self._hass, SIGNAL_CHANGED)


@callback
def async_household(hass: HomeAssistant) -> Household:
    """Return the open household."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise NotRunning("Family Tasks is not running")
    return entries[0].runtime_data


def _picture(url: str | None) -> dict[str, str] | None:
    """Return a person's picture, if this Home Assistant holds it. A new one has a new ID."""
    if not url or not url.startswith(("/api/image/serve/", "/local/")):
        return None
    return {"id": hashlib.sha256(url.encode()).hexdigest()[:32], "url": url}


@callback
def async_people(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return the people in Home Assistant. A person does not need a login."""
    return [
        {
            "id": state.attributes["id"],
            "entity_id": state.entity_id,
            "name": state.name,
            "user_id": state.attributes.get("user_id"),
            "picture": _picture(state.attributes.get("entity_picture")),
        }
        for state in hass.states.async_all("person")
        if state.attributes.get("id")
    ]


@callback
def async_actor(hass: HomeAssistant, user: User | None, source: str) -> Actor:
    """Describe who is asking. An automation has no user, so it sees no private tasks."""
    if user is None:
        return Actor(None, source)
    person = next((p["id"] for p in async_people(hass) if p["user_id"] == user.id), None)
    return Actor(user.id, source, admin=user.is_admin, person=person)
