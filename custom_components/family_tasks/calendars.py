"""Keeps each person's task calendar and their tasks the same, in both directions.

It uses the calendars that Home Assistant already has, such as those of its Google
connection. Home Assistant can add and delete entries there but not edit them, so an entry
that changes is added again and the old one is deleted. It says nothing about the entry it
added either, so a line in the notes says which task it is. After that, the entry's own
hidden ID is what it is followed by.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from homeassistant.components.calendar import CalendarEntity, CalendarEntityFeature, CalendarEvent
from homeassistant.components.calendar.const import DATA_COMPONENT
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .calendar_rules import Entry, Place, change_to_task, cleared, new_task, read_mark, wanted
from .engine import Actor
from .fields import InvalidOperation

if TYPE_CHECKING:
    from .household import Household

_LOGGER = logging.getLogger(__name__)

_EVERY = timedelta(minutes=5)
# Several changes in a row are written together.
_SETTLE = 5
_PAST, _FUTURE = timedelta(days=400), timedelta(days=3700)
# An entry must stay away this long before it counts as deleted. A new one has longer to
# turn up, because it may have to come back from Google first.
_GONE_AFTER, _LOST_AFTER = timedelta(minutes=4), timedelta(minutes=40)
# If this many entries all vanish at once, the calendar is more likely to be at fault.
_SUSPICIOUS = 4
# This many entries that are not tasks yet mean that it is a calendar for something else.
_TOO_MANY = 20
_GOOGLE_OWN = "@group.calendar.google.com"
_ACTOR = Actor(None, "calendar", admin=True)
_NOTE = "From Family Tasks. Keep the next line, so that changes here reach the task."
_BOTH = CalendarEntityFeature.CREATE_EVENT | CalendarEntityFeature.DELETE_EVENT


@dataclass
class _Record:
    """What is known about one entry."""

    uid: str = ""
    # What the task asked for when it was last written, and how the entry last looked.
    wrote: Entry | None = None
    seen: Entry | None = None
    # When it was added or went missing, while that is still open.
    since: str = ""
    # Entries it replaced, until they are gone.
    old: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, saved: dict[str, Any]) -> _Record:
        """Read a saved record."""
        wrote, seen = (saved[k] and Entry(**saved[k]) for k in ("wrote", "seen"))
        return cls(saved["uid"], wrote, seen, saved["since"], saved["old"])

    def dump(self) -> dict[str, Any]:
        """Return it in a form that can be saved."""
        return {
            "uid": self.uid,
            "wrote": self.wrote and self.wrote.as_dict(),
            "seen": self.seen and self.seen.as_dict(),
            "since": self.since,
            "old": self.old,
        }

    def older_than(self, age: timedelta) -> bool:
        """Whether it has been missing for longer than this."""
        return dt_util.utcnow() - datetime.fromisoformat(self.since) >= age

    @property
    def awaited(self) -> bool:
        """Whether it was added but has not turned up yet."""
        added = bool(not self.uid and self.wrote and self.since)
        return added and not self.older_than(_LOST_AFTER)


@dataclass
class _Shelf:
    """The entries that one calendar holds, by their hidden ID."""

    events: dict[str, CalendarEvent]

    def marked(self, place: Place, but: list[str]) -> str:
        """Return an entry whose notes name this task."""
        for uid, event in self.events.items():
            if uid not in but and read_mark(event.description) == (place.task, place.part):
                return uid
        return ""

    def entry(self, uid: str) -> Entry | None:
        """Return an entry, or nothing if it is not there."""
        event = self.events.get(uid)
        return event and Entry(event.summary or "", _text(event.start), _text(event.end))


def _text(moment: date | datetime) -> str:
    if isinstance(moment, datetime):
        return dt_util.as_local(moment).strftime("%Y-%m-%dT%H:%M")
    return moment.isoformat()


def _moment(text: str) -> date | datetime:
    if "T" in text:
        return datetime.fromisoformat(text).replace(tzinfo=dt_util.get_default_time_zone())
    return date.fromisoformat(text)


def _task_id(calendar: str, uid: str) -> str:
    """Return the same ID each time, so that one entry never becomes two tasks."""
    return "calendar-" + hashlib.sha256(f"{calendar} {uid}".encode()).hexdigest()[:32]


@callback
def _async_entity(hass: HomeAssistant, entity_id: str) -> CalendarEntity | None:
    component = hass.data.get(DATA_COMPONENT)
    return component.get_entity(entity_id) if component else None


def _suits(entity: CalendarEntity) -> bool:
    """Whether tasks may go there. Somebody's main Google calendar never does."""
    if (entity.supported_features or 0) & _BOTH != _BOTH:
        return False
    return entity.platform.platform_name != "google" or str(entity.unique_id).endswith(_GOOGLE_OWN)


@callback
def async_choices(hass: HomeAssistant) -> list[dict[str, str]]:
    """Return the calendars that tasks can go into."""
    component = hass.data.get(DATA_COMPONENT)
    found = []
    for entity in component.entities if component else ():
        if _suits(entity):
            state = hass.states.get(entity.entity_id)
            found.append(
                {"id": entity.entity_id, "name": state.name if state else str(entity.name)}
            )
    return sorted(found, key=lambda one: one["name"].casefold())


class Calendars:
    """Compares the tasks and the calendars every few minutes, and soon after a change."""

    def __init__(self, hass: HomeAssistant, household: Household) -> None:
        """Remember where the tasks are."""
        self._hass, self._household = hass, household
        self._lock = asyncio.Lock()
        self._records: dict[Place, _Record] = {}
        self._told: set[str] = set()
        self._too_full: set[str] = set()
        self._stopped = False

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start comparing. Returns what stops it."""
        soon = Debouncer(
            self._hass, _LOGGER, cooldown=_SETTLE, immediate=False, function=self.async_sync
        )
        stops = [
            async_dispatcher_connect(self._hass, self._household.signal, soon.async_schedule_call),
            async_track_time_interval(self._hass, self.async_sync, _EVERY),
            soon.async_shutdown,
        ]

        @callback
        def stop() -> None:
            for one in stops:
                one()

        return stop

    async def async_stop(self) -> None:
        """Finish what is being written, and start nothing new."""
        self._stopped = True
        async with self._lock:
            pass

    async def async_chosen(self) -> dict[str, str]:
        """Return each person's calendar."""
        engine = self._household.engine
        return await self._hass.async_add_executor_job(engine.setting, "calendars") or {}

    async def async_choose(self, chosen: dict[str, str]) -> None:
        """Save each person's calendar. What was in a calendar they no longer use goes away."""
        people = {person["id"] for person in self._household.async_people()}
        allowed = {one["id"] for one in async_choices(self._hass)}
        before = await self.async_chosen()
        for person, calendar in chosen.items():
            if person not in people:
                raise InvalidOperation("that person is not in Home Assistant")
            if calendar not in allowed and before.get(person) != calendar:
                raise InvalidOperation("tasks can't go into that calendar")
        await self._save_setting("calendars", chosen)
        async_dispatcher_send(self._hass, self._household.signal)

    async def _save_setting(self, name: str, value: Any) -> None:
        engine = self._household.engine
        await self._hass.async_add_executor_job(engine.set_setting, name, value)

    async def _save_records(self) -> None:
        saved = [
            [place.calendar, place.task, place.part, record.dump()]
            for place, record in self._records.items()
        ]
        await self._save_setting("calendar_entries", saved)

    async def async_sync(self, *_: Any) -> None:
        """Compare everything once."""
        async with self._lock:
            if self._stopped:
                return
            engine = self._household.engine
            saved = await self._hass.async_add_executor_job(engine.setting, "calendar_entries")
            chosen = await self.async_chosen()
            if not saved and not chosen:
                return
            self._records = {Place(*where): _Record.load(record) for *where, record in saved or []}
            names = {*chosen.values(), *(place.calendar for place in self._records)}
            shelves = await self._async_read(names)
            self._find_new(shelves)
            await self._async_take_in(shelves, chosen)
            await self._async_add_tasks(shelves, chosen)
            if await self._async_write(shelves, chosen):
                self._find_new(await self._async_read(names))
            await self._save_records()

    async def _async_read(self, names: set[str]) -> dict[str, _Shelf]:
        """Read the calendars. One that can't be read now is left out, and left alone."""
        now, shelves = dt_util.now(), {}
        for name in names:
            entity = _async_entity(self._hass, name)
            if entity is None or not entity.available:
                continue
            try:
                events = await entity.async_get_events(self._hass, now - _PAST, now + _FUTURE)
            except Exception as err:  # noqa: BLE001 - whatever another integration raises
                _LOGGER.debug("Could not read %s: %s", name, err)
                continue
            shelf: dict[str, CalendarEvent] = {}
            # A repeating entry is listed many times. Its first time is what counts.
            for event in sorted(events, key=lambda one: _text(one.start)):
                if event.uid:
                    shelf.setdefault(event.uid, event)
            shelves[name] = _Shelf(shelf)
        return shelves

    def _find_new(self, shelves: dict[str, _Shelf]) -> None:
        """Learn the hidden ID of the entries that were added."""
        for place, record in self._records.items():
            shelf = shelves.get(place.calendar)
            if shelf and not record.uid and (uid := shelf.marked(place, record.old)):
                record.uid, record.seen, record.since = uid, shelf.entry(uid), ""

    async def _async_wanted(
        self, chosen: dict[str, str]
    ) -> tuple[dict[str, dict[str, Any]], dict[Place, Entry]]:
        tasks = await self._hass.async_add_executor_job(self._household.engine.every_task)
        return {task["id"]: task for task in tasks}, wanted(tasks, chosen, dt_util.now().date())

    # From the calendars to the tasks

    async def _async_take_in(self, shelves: dict[str, _Shelf], chosen: dict[str, str]) -> None:
        tasks, wants = await self._async_wanted(chosen)
        failing = self._failing(shelves)
        for place, record in self._records.items():
            shelf = shelves.get(place.calendar)
            if not shelf or not record.uid or not record.seen or place.calendar in failing:
                continue
            now = shelf.entry(record.uid)
            if now:
                record.since = ""
            if now == record.seen:
                continue
            if place not in wants or wants[place] != record.wrote:
                # The task changed as well, and it wins. It is written again further on.
                record.seen = now or record.seen
                if place in wants:
                    record.wrote = None
                if not now:
                    record.uid = ""
                continue
            task = tasks[place.task]
            if now:
                new = change_to_task(task["fields"], place.part, record.seen, now)
            elif not record.since:
                record.since = dt_util.utcnow().isoformat()
                continue
            elif not record.older_than(_GONE_AFTER):
                continue
            else:
                new = cleared(place.part)
            restyled = now and now.title != record.seen.title and "title" not in new
            if not restyled and (not new or await self._async_set(task, new)):
                tasks, wants = await self._async_wanted(chosen)
                record.wrote = wants.get(place)
            else:
                # Not something the task can take over, so the entry is written again.
                if restyled and new:
                    await self._async_set(task, new)
                    tasks, wants = await self._async_wanted(chosen)
                record.wrote = None
            if now:
                record.seen = now
            else:
                record.uid = ""

    async def _async_add_tasks(self, shelves: dict[str, _Shelf], chosen: dict[str, str]) -> None:
        """Turn what somebody typed into a task calendar into tasks that need details."""
        tasks, wants = await self._async_wanted(chosen)
        known = {uid for r in self._records.values() for uid in (r.uid, *r.old)}
        today = dt_util.now().date().isoformat()
        for name in sorted({*chosen.values()} & shelves.keys()):
            typed = [
                (uid, event)
                for uid, event in shelves[name].events.items()
                if uid not in known
                and not read_mark(event.description)
                # A repeating entry stays only in the calendar, and so does the past.
                and not (event.rrule or event.recurrence_id)
                and _text(event.end) > today
            ]
            new = [(uid, event) for uid, event in typed if _task_id(name, uid) not in tasks]
            if len(new) > _TOO_MANY:
                if name not in self._too_full:
                    _LOGGER.warning("%s holds too much to be a task calendar", name)
                    self._too_full.add(name)
                continue
            self._too_full.discard(name)
            people = sorted(person for person, calendar in chosen.items() if calendar == name)
            for uid, event in typed:
                task_id, entry = _task_id(name, uid), shelves[name].entry(uid)
                part, fields = new_task(entry, event.description, event.location)
                if task_id not in tasks:
                    await self._async_create(people, task_id, fields)
                    tasks, wants = await self._async_wanted(chosen)
                # The entry stays as it was typed, and is followed from now on.
                place = Place(name, task_id, part)
                if place in wants and place not in self._records:
                    self._records[place] = _Record(uid=uid, wrote=wants[place], seen=entry)
                    await self._save_records()

    async def _async_create(self, people: list[str], task_id: str, fields: dict[str, Any]) -> None:
        """Add a task, as the person whose calendar it is."""
        users = {one["id"]: one["user_id"] for one in self._household.async_people()}
        actor = Actor(None, "calendar")
        if len(people) == 1:
            actor = Actor(users.get(people[0]), "calendar", person=people[0])
        operation = {
            "op_id": str(uuid4()),
            "type": "create",
            "task_id": task_id,
            "fields": {**fields, "assignees": people},
        }
        try:
            await self._household.async_apply(actor, operation)
        except InvalidOperation as err:
            _LOGGER.warning("A calendar entry could not become a task: %s", err)

    def _failing(self, shelves: dict[str, _Shelf]) -> set[str]:
        """Return the calendars that lost everything at once. Nothing there counts as deleted."""
        failing = set()
        for name, shelf in shelves.items():
            known = [r.uid for p, r in self._records.items() if p.calendar == name and r.uid]
            if len(known) >= _SUSPICIOUS and not shelf.events.keys() & set(known):
                failing.add(name)
        for name in failing - self._told:
            _LOGGER.warning("Every task is missing from %s, so it is left alone", name)
        self._told = failing
        return failing

    async def _async_set(self, task: dict[str, Any], new: dict[str, str]) -> bool:
        """Change a task. False if it changed meanwhile, or can't hold what was asked."""
        operation = {
            "op_id": str(uuid4()),
            "type": "set",
            "task_id": task["id"],
            "base": task["seq"],
            "fields": new,
        }
        try:
            result = await self._household.async_apply(_ACTOR, operation)
        except InvalidOperation as err:
            _LOGGER.debug("A calendar change does not suit the task: %s", err)
            return False
        return result["status"] in ("applied", "unchanged")

    # From the tasks to the calendars

    async def _async_write(self, shelves: dict[str, _Shelf], chosen: dict[str, str]) -> bool:
        """Bring the calendars up to date. Returns whether anything was added."""
        _, wants = await self._async_wanted(chosen)
        failing, added = self._failing(shelves), False
        for place in sorted({*wants, *self._records}):
            shelf, want = shelves.get(place.calendar), wants.get(place)
            if place.calendar in failing:
                continue
            if shelf is None:
                # It is only given up on once nobody uses that calendar any more.
                gone = _async_entity(self._hass, place.calendar) is None
                if want is None and gone and place.calendar not in chosen.values():
                    self._records.pop(place, None)
                continue
            record = self._records.setdefault(place, _Record())
            if want is None:
                if record.uid:
                    record.old.append(record.uid)
                    record.uid, record.since = "", ""
            elif not self._is_current(place, record, shelf, want):
                if not await self._async_add(place, record, shelf, want):
                    continue
                added = True
            await self._async_clear(place, record, shelf)
            # One that was added but has not turned up yet is still to be deleted.
            if want is None and not record.old and not record.awaited:
                self._records.pop(place)
        return added

    @staticmethod
    def _is_current(place: Place, record: _Record, shelf: _Shelf, want: Entry) -> bool:
        if not record.uid and not record.wrote and (uid := shelf.marked(place, record.old)):
            # An entry from before this record, such as after a backup was put back.
            record.uid, record.seen = uid, shelf.entry(uid)
        if record.uid:
            if record.wrote is None and record.seen == want:
                record.wrote = want
            return record.wrote == want
        # While an entry has yet to turn up, a newer one would only be a second one.
        return record.awaited

    async def _async_add(self, place: Place, record: _Record, shelf: _Shelf, want: Entry) -> bool:
        entity = _async_entity(self._hass, place.calendar)
        before = shelf.events.get(record.uid)
        # Whatever somebody wrote in the notes is kept.
        notes = before.description if before and read_mark(before.description) else None
        details: dict[str, Any] = {
            "summary": want.title,
            "dtstart": _moment(want.start),
            "dtend": _moment(want.end),
            "description": notes or f"{_NOTE}\n{place.mark}",
        }
        if before and before.location:
            details["location"] = before.location
        try:
            await entity.async_create_event(**details)
        except Exception as err:  # noqa: BLE001 - whatever another integration raises
            _LOGGER.warning("Could not add a task to %s: %s", place.calendar, err)
            return False
        if record.uid:
            record.old.append(record.uid)
        record.uid, record.wrote, record.seen = "", want, None
        record.since = dt_util.utcnow().isoformat()
        # Saved at once, so that a restart does not add it twice.
        await self._save_records()
        return True

    async def _async_clear(self, place: Place, record: _Record, shelf: _Shelf) -> None:
        """Delete what an entry replaced, and forget it once it is no longer listed."""
        entity = _async_entity(self._hass, place.calendar)
        for uid in list(record.old):
            if uid not in shelf.events:
                record.old.remove(uid)
                continue
            try:
                await entity.async_delete_event(uid)
            except Exception as err:  # noqa: BLE001 - whatever another integration raises
                _LOGGER.warning("Could not delete from %s: %s", place.calendar, err)
