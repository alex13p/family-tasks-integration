"""Decides who should be told what, and when. No Home Assistant imports.

Nothing here sends anything. notifier.py calls "due_now" every minute, sends what it
returns, and keeps the memory it gives back, so a restart never repeats a reminder.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from .dates import day_of

# When things are sent. Change the timings here.
ASK_AGAIN_AFTER = timedelta(hours=2)
ASK_DAILY_AT = time(9)
ASK_ABOUT_A_DAY_AT = time(19)
DUE_TOMORROW_AT = time(18)
DUE_TODAY_AT = time(9)
WEEKLY_DAY, WEEKLY_AT = 6, time(18)  # Sunday
TOO_MANY = 3

DEFAULTS: dict[str, Any] = {
    "plan": True,
    "due": True,
    "people": True,
    "weekly": True,
    "quiet_from": "21:00",
    "quiet_to": "08:00",
}

_LEAST_GAP = timedelta(hours=6)


@dataclass
class Message:
    """One notification for one person."""

    person: str
    tag: str
    title: str
    text: str
    task_id: str = ""
    occurrence: int = 0
    can_answer: bool = False
    private: bool = False
    clear: bool = field(default=False)


@dataclass(frozen=True)
class Household:
    """The people, as {user ID: person ID} and {person ID: name}, and what each one chose."""

    persons: Mapping[str, str]
    names: Mapping[str, str]
    settings: Mapping[str, Mapping[str, Any]]
    # Whoever has a phone to be told on. Nothing is noted as sent to anyone else.
    reachable: frozenset[str]

    def chose(self, person: str, name: str) -> Any:
        """Return what someone chose, or how it starts out."""
        return {**DEFAULTS, **self.settings.get(person, {})}[name]


def is_quiet(quiet_from: str, quiet_to: str, now: datetime) -> bool:
    """Whether it is between two times of day, which may be either side of midnight."""
    clock = now.strftime("%H:%M")
    if quiet_from <= quiet_to:
        return quiet_from <= clock < quiet_to
    return clock >= quiet_from or clock < quiet_to


def is_waiting(task: Mapping[str, Any], tasks: Mapping[str, Mapping[str, Any]]) -> bool:
    """Whether something holds a task up. Another task only does so while it is open."""
    fields = task["fields"]
    if fields["waiting"] != "task":
        return bool(fields["waiting"])
    other = tasks.get(fields["waiting_task"])
    return bool(other and not other["deleted"] and not other["done"])


def _moment(text: str, now: datetime, otherwise: time) -> datetime:
    """Return the moment a date stands for, at the household's own clock time."""
    clock = time.fromisoformat(text[11:]) if len(text) > len("2026-12-28") else otherwise
    return datetime.combine(day_of(text), clock, now.tzinfo)


def nice(text: str, now: datetime) -> str:
    """Write a date the way the app does, for the middle of a sentence."""
    day = day_of(text)
    words = {0: "today", 1: "tomorrow", -1: "yesterday"}
    shown = words.get((day - now.date()).days, f"{day:%a} {day.day} {day:%b}")
    if len(text) <= len("2026-12-28"):
        return shown
    clock = time.fromisoformat(text[11:])
    minutes = f":{clock.minute:02}" if clock.minute else ""
    return f"{shown}, {clock.hour % 12 or 12}{minutes} {'am' if clock.hour < 12 else 'pm'}"


class Reminders:
    """Works out what to send now. "sent" is the memory from last time, and is changed."""

    def __init__(
        self,
        tasks: Iterable[Mapping[str, Any]],
        home: Household,
        sent: dict[str, dict[str, Any]],
        now: datetime,
    ) -> None:
        """Take the tasks and the memory."""
        self._all = {task["id"]: task for task in tasks}
        self._home, self._sent, self._now = home, sent, now
        self._open = [
            task
            for task in self._all.values()
            if not task["deleted"]
            and not task["done"]
            and not task["fields"]["kind"]
            and not task["fields"]["someday"]
            and not is_waiting(task, self._all)
        ]

    def due_now(self) -> list[Message]:
        """Return everything that should be sent now, and note that it was."""
        return [*self._clear(), *self._plans(), *self._deadlines(), *self._weekly()]

    def _may(self, person: str, kind: str) -> bool:
        quiet = (self._home.chose(person, "quiet_from"), self._home.chose(person, "quiet_to"))
        if person not in self._home.reachable:
            return False
        return self._home.chose(person, kind) and not is_quiet(*quiet, self._now)

    def _people(self, task: Mapping[str, Any]) -> list[str]:
        """Whoever still has to do it, or whoever added it if nobody has been chosen."""
        fields = task["fields"]
        if not fields["assignees"]:
            if fields["anyone"] and not fields["private"]:
                return [fields["doing"]] if fields["doing"] else sorted(self._home.names)
            person = self._home.persons.get(task["created_by"] or "")
            return [person] if person else []
        return [person for person in fields["assignees"] if person not in task["ticks"]]

    def _note(self, key: str) -> None:
        count = self._sent.get(key, {}).get("count", 0) + 1
        self._sent[key] = {"at": self._now.isoformat(), "count": count}

    # A planned time that has passed

    def _missed(self) -> dict[str, tuple[Mapping[str, Any], str, datetime]]:
        """Return who has to be asked about which task, by the name it is remembered under."""
        found = {}
        for task in self._open:
            fields = task["fields"]
            end = fields["planned_end"] or fields["planned_start"]
            if not end:
                continue
            moment = _moment(end, self._now, ASK_ABOUT_A_DAY_AT)
            if moment <= self._now:
                for person in self._people(task):
                    found[f"plan|{person}|{end}|{task['id']}"] = (task, person, moment)
        return found

    def _clear(self) -> list[Message]:
        """Take away questions that have been answered, on every phone that shows them."""
        asked = [key for key in self._sent if key.startswith("plan|")]
        missed = self._missed()
        cleared = []
        for key in asked:
            if key in missed:
                continue
            del self._sent[key]
            _, person, _, task_id = key.split("|", 3)
            cleared.append(Message(person, f"plan-{task_id}", "", "", task_id, clear=True))
        return cleared

    def _next_ask(self, key: str, moment: datetime) -> datetime:
        before = self._sent.get(key)
        if before is None:
            return moment
        last = datetime.fromisoformat(before["at"]).astimezone(self._now.tzinfo)
        if before["count"] == 1:
            return last + ASK_AGAIN_AFTER
        daily = datetime.combine(last.date(), ASK_DAILY_AT, self._now.tzinfo)
        while daily < last + _LEAST_GAP:
            daily += timedelta(days=1)
        return daily

    def _plans(self) -> list[Message]:
        asks: dict[str, list[Message]] = {}
        for key, (task, person, moment) in self._missed().items():
            if not self._may(person, "plan") or self._next_ask(key, moment) > self._now:
                continue
            self._note(key)
            fields = task["fields"]
            when = nice(fields["planned_end"] or fields["planned_start"], self._now)
            ask = Message(
                person,
                f"plan-{task['id']}",
                fields["title"],
                f"This was planned for {when}. When will you do it?",
                task["id"],
                task["occurrence"],
                can_answer=True,
                private=fields["private"],
            )
            asks.setdefault(person, []).append(ask)
        return [
            message
            for person, those in asks.items()
            for message in _together(those, person, "plans", "need a new date")
        ]

    # Deadlines

    def _deadlines(self) -> list[Message]:
        found = []
        for task in self._open:
            fields = task["fields"]
            if not fields["due"]:
                continue
            day = day_of(fields["due"])
            for when, clock in ((day - timedelta(days=1), DUE_TOMORROW_AT), (day, DUE_TODAY_AT)):
                moment = datetime.combine(when, clock, self._now.tzinfo)
                made = datetime.fromisoformat(task["created_at"])
                if self._now.date() != when or self._now < moment or made >= moment:
                    continue
                for person in self._people(task):
                    key = f"due|{person}|{when.isoformat()}|{task['id']}"
                    if key in self._sent or not self._may(person, "due"):
                        continue
                    self._note(key)
                    found.append(
                        Message(
                            person,
                            f"due-{task['id']}",
                            fields["title"],
                            f"Due {nice(fields['due'], self._now)}.",
                            task["id"],
                            task["occurrence"],
                            can_answer=False,
                            private=fields["private"],
                        )
                    )
        self._forget("due|", 2)
        return found

    # The week

    def _weekly(self) -> list[Message]:
        now = self._now
        if now.weekday() != WEEKLY_DAY or now.time() < WEEKLY_AT:
            return []
        found = []
        week_ago, week_on = now - timedelta(days=7), now.date() + timedelta(days=7)
        for person in sorted(self._home.reachable):
            key = f"weekly|{person}|{now.date().isoformat()}|"
            if key in self._sent or not self._may(person, "weekly"):
                continue
            seen = [t for t in self._all.values() if _is_shared_or_theirs(t, person)]
            done = sum(_times_done(task, week_ago) for task in seen)
            coming = sum(
                1
                for task in self._open
                if task in seen and (day := _first_day(task)) and day <= week_on
            )
            stuck = sum(
                1
                for task in seen
                if not task["deleted"]
                and not task["done"]
                and not task["fields"]["kind"]
                and is_waiting(task, self._all)
            )
            self._note(key)
            text = f"{done} done, {coming} coming up, {stuck} waiting on something."
            found.append(Message(person, "weekly", "Your week", text))
        self._forget("weekly|", 2)
        return found

    def _forget(self, start: str, days: int) -> None:
        before = self._now - timedelta(days=days)
        for key in [k for k in self._sent if k.startswith(start)]:
            if datetime.fromisoformat(self._sent[key]["at"]) < before:
                del self._sent[key]


def _is_shared_or_theirs(task: Mapping[str, Any], person: str) -> bool:
    fields = task["fields"]
    return not fields["private"] or person in fields["assignees"]


def _times_done(task: Mapping[str, Any], since: datetime) -> int:
    ends = [entry["at"] for entry in task["past"]]
    if task["done"] and not task["deleted"]:
        ends.append(task["done"]["at"])
    return sum(1 for at in ends if datetime.fromisoformat(at) >= since)


def _first_day(task: Mapping[str, Any]) -> date | None:
    days = [task["fields"][name] for name in ("due", "planned_start") if task["fields"][name]]
    return day_of(min(days)) if days else None


def _together(messages: list[Message], person: str, tag: str, what: str) -> list[Message]:
    """Many at once become one, so that nobody gets a screen full of them."""
    if len(messages) <= TOO_MANY:
        return messages
    names = ", ".join(message.title for message in messages if not message.private)
    return [Message(person, tag, f"{len(messages)} tasks {what}", names[:200])]


# What people did for each other


def news(
    changes: Iterable[Mapping[str, Any]],
    tasks: Mapping[str, Mapping[str, Any]],
    home: Household,
) -> list[Message]:
    """Return what to say about new changes: being given a task, asked, or mentioned."""
    given: dict[tuple[str, str], list[Message]] = {}
    others = []
    for change in changes:
        task = tasks.get(change["task_id"])
        if not task or task["deleted"] or task["done"] or task["fields"]["kind"]:
            continue
        by = home.persons.get(change["user_id"] or "")
        who = home.names.get(by or "", "Home Assistant")
        fields = task["fields"]

        def tell(person: str, tag: str, text: str, task=task, fields=fields) -> Message:
            return Message(
                person,
                f"{tag}-{task['id']}",
                fields["title"],
                text,
                task["id"],
                private=fields["private"],
            )

        if change["type"] in ("create", "set"):
            new = change.get("fields") or change.get("new", {})
            old = change.get("old", {})
            for person in set(new.get("assignees", ())) - set(old.get("assignees", ())):
                if person != by and person in fields["assignees"]:
                    message = tell(person, "people", f"{who} gave you this task.")
                    given.setdefault((person, who), []).append(message)
            asked = new.get("offered_to")
            if asked and asked != by and fields["offered_to"] == asked:
                others.append(tell(asked, "people", f"{who} asks if you can take this over."))
            if by and asked == "" and old.get("offered_to") == by and old.get("offered_by"):
                answer = "took this over from you" if by in fields["assignees"] else "can’t do this"
                others.append(tell(old["offered_by"], "people", f"{who} {answer}."))
        elif change["type"] == "add_item" and change["list"] == "comments":
            values = change["values"]
            for person in values.get("mentions", ()):
                if person != by and _is_shared_or_theirs(task, person):
                    others.append(tell(person, "comment", f"{who}: {values['text'][:300]}"))
    found = [
        message
        for (person, who), those in given.items()
        for message in _together(those, person, "given", f"from {who}")
    ]
    wanted = [m for m in (*found, *others) if home.chose(m.person, "people")]
    return [message for message in wanted if message.person in home.reachable]


def moved_to(fields: Mapping[str, Any], day: date) -> dict[str, str]:
    """Return the same plan on another day, with its times and its length kept."""
    start, end = fields["planned_start"], fields["planned_end"]
    if not start:
        return {"planned_start": day.isoformat(), "planned_end": ""}
    shift = day - day_of(start)
    return {
        "planned_start": day.isoformat() + start[10:],
        "planned_end": (day_of(end) + shift).isoformat() + end[10:] if end else "",
    }


def weekend(today: date) -> date:
    """Return the next Saturday. On a Saturday that is tomorrow's Sunday."""
    saturday = 5
    return today + timedelta(days=(saturday - today.weekday()) % 7 or 1)
