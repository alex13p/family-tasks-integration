"""Sends reminders to phones through Home Assistant's own app, and acts on the buttons."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .reminders import DEFAULTS, Household, Message, Reminders, is_quiet, moved_to, news, weekend

if TYPE_CHECKING:
    from . import household as houses

_LOGGER = logging.getLogger(__name__)

ACTION_EVENT = "mobile_app_notification_action"
_PREFIX = "family_tasks"
_BUTTONS = (("done", "Done"), ("tomorrow", "Tomorrow"), ("weekend", "Weekend"))


@callback
def async_phones(hass: HomeAssistant, person: str) -> list[str]:
    """Return the notify services of the phones that follow a person."""
    entities = er.async_get(hass)
    found = []
    for state in hass.states.async_all("person"):
        if state.attributes.get("id") != person:
            continue
        for tracker in state.attributes.get("device_trackers", ()):
            known = entities.async_get(tracker)
            entry = known and hass.config_entries.async_get_entry(known.config_entry_id or "")
            if not entry or entry.domain != "mobile_app":
                continue
            service = slugify(f"mobile_app_{entry.data.get('device_name', '')}")
            if hass.services.has_service("notify", service):
                found.append(service)
    return found


class Notifier:
    """Looks once a minute at what should be sent."""

    def __init__(self, hass: HomeAssistant, household: houses.Household) -> None:
        """Remember where the tasks are."""
        self._hass, self._household = hass, household
        self._busy = False

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start looking. Returns what stops it."""
        stops = [
            async_track_time_change(self._hass, self.async_look, second=20),
            self._hass.bus.async_listen(ACTION_EVENT, self._async_answered),
        ]

        @callback
        def stop() -> None:
            for one in stops:
                one()

        return stop

    @callback
    def _home(self, settings: dict[str, Any] | None) -> Household:
        people = self._household.async_people()
        with_phone = [p["id"] for p in people if async_phones(self._hass, p["id"])]
        return Household(
            {person["user_id"]: person["id"] for person in people if person["user_id"]},
            {person["id"]: person["name"] for person in people},
            settings or {},
            frozenset(with_phone),
        )

    async def async_look(self, *_: Any) -> None:
        """Send whatever should be sent now."""
        if self._busy:
            return
        self._busy = True
        try:
            for message in await self._async_find():
                await self.async_send(message)
        finally:
            self._busy = False

    async def _async_find(self) -> list[Message]:
        run, engine = self._hass.async_add_executor_job, self._household.engine
        home = self._home(await run(engine.setting, "reminders"))
        now = dt_util.now()

        def find() -> list[Message]:
            tasks = engine.every_task()
            sent = engine.setting("reminders_sent") or {}
            before = dict(sent)
            found = Reminders(tasks, home, sent, now).due_now()
            if sent != before:
                engine.set_setting("reminders_sent", sent)
            return [*found, *self._news(tasks, home)]

        return await run(find)

    def _news(self, tasks: list[dict[str, Any]], home: Household) -> list[Message]:
        """What people did since last time. It is kept until nobody's phone is meant to be quiet."""
        engine, now = self._household.engine, dt_util.now()
        last = engine.last_change()
        since = engine.setting("reminders_news")
        waiting = engine.setting("reminders_later") or []
        fresh = []
        if since is not None and last > since:
            fresh = news(engine.changes_since(since), {t["id"]: t for t in tasks}, home)
        if since != last:
            engine.set_setting("reminders_news", last)
        ready, later = [], []
        for message in [*(Message(**kept) for kept in waiting), *fresh]:
            quiet = (
                home.chose(message.person, "quiet_from"),
                home.chose(message.person, "quiet_to"),
            )
            (later if is_quiet(*quiet, now) else ready).append(message)
        kept = [vars(message) for message in later]
        if kept != waiting:
            engine.set_setting("reminders_later", kept)
        return ready

    async def async_send(self, message: Message) -> bool:
        """Send one message to every phone of its person. Returns whether any took it."""
        data: dict[str, Any] = {"tag": f"{_PREFIX}-{message.tag}"}
        if not message.clear:
            link = f"task/{message.task_id}" if message.task_id else "open/mine"
            data |= {
                "channel": "Family Tasks",
                "group": _PREFIX,
                "visibility": "private" if message.private else "public",
                "clickAction": f"deep-link://familytasks://{link}",
            }
        if message.can_answer:
            data["actions"] = [
                {
                    "action": f"{_PREFIX}|{key}|{message.occurrence}|{message.task_id}",
                    "title": name,
                }
                for key, name in _BUTTONS
            ]
        content = {"message": "clear_notification" if message.clear else message.text, "data": data}
        if message.title:
            content["title"] = message.title
        sent = False
        for service in async_phones(self._hass, message.person):
            try:
                await self._hass.services.async_call("notify", service, content, blocking=True)
                sent = True
            except HomeAssistantError as err:
                _LOGGER.warning("Could not send a reminder through %s: %s", service, err)
        return sent

    async def _async_answered(self, event: Event) -> None:
        """Someone tapped a button on a reminder."""
        parts = str(event.data.get("action", "")).split("|", 3)
        if len(parts) != 4 or parts[0] != _PREFIX or event.context.user_id is None:
            return
        _, key, occurrence, task_id = parts
        user = await self._hass.auth.async_get_user(event.context.user_id)
        if user is None:
            return
        actor = self._household.async_actor(user, "notification")
        task = await self._hass.async_add_executor_job(self._household.engine.task, actor, task_id)
        if task is None or task["done"] or str(task["occurrence"]) != occurrence:
            return
        operation = {"op_id": str(uuid4()), "task_id": task_id}
        if key == "done":
            operation |= {"type": "complete", "occurrence": task["occurrence"]}
        else:
            today = dt_util.now().date()
            day = weekend(today) if key == "weekend" else today + timedelta(days=1)
            fields = moved_to(task["fields"], day)
            operation |= {"type": "set", "base": task["seq"], "fields": fields}
        await self._household.async_apply(actor, operation)


def checked(settings: dict[str, Any]) -> dict[str, Any]:
    """Keep only what can be chosen."""
    return {name: settings.get(name, value) for name, value in DEFAULTS.items()}
