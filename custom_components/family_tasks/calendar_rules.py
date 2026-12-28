"""What belongs in the task calendars, and what a change made there means for the task.

Nothing here needs Home Assistant. A calendar entry is compared with two notes: what was
last written there, and how it last looked. So a change to the task and a change to the
entry can be told apart, and the task wins if both changed.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote, unquote

from .dates import day_of

DUE, PLAN = "due", "plan"
_DUE_TITLE = "Due: "
_PRIVATE = "Private task"
_UNNAMED = "Calendar entry"
_LONGEST_TITLE, _LONGEST_NOTES = 200, 5000
_DAY = len("2026-12-28")
_TIME = "%Y-%m-%dT%H:%M"
_DUE_LASTS, _PLAN_LASTS = timedelta(minutes=30), timedelta(hours=1)
# Older dates are left out. A calendar may not show entries from long ago.
KEPT_FOR = timedelta(days=80)
_MARK = re.compile(r"familytasks://task/([\w.%~-]+)#(due|plan)")


@dataclass(frozen=True)
class Entry:
    """A calendar entry. The end is not part of it: a whole day ends on the next one."""

    title: str
    start: str
    end: str

    @property
    def all_day(self) -> bool:
        """Whether it has no times."""
        return len(self.start) == _DAY

    def as_dict(self) -> dict[str, str]:
        """Return it in a form that can be saved."""
        return asdict(self)


@dataclass(frozen=True, order=True)
class Place:
    """Where an entry belongs: one date of one task, in one calendar."""

    calendar: str
    task: str
    part: str

    @property
    def mark(self) -> str:
        """The line in the entry's notes that says which task it is."""
        return f"familytasks://task/{quote(self.task, safe='')}#{self.part}"


def read_mark(notes: str | None) -> tuple[str, str] | None:
    """Return the task and the part that an entry's notes name."""
    found = _MARK.search(notes or "")
    return (unquote(found[1]), found[2]) if found else None


def _shift(text: str, by: timedelta) -> str:
    if len(text) == _DAY:
        return (date.fromisoformat(text) + by).isoformat()
    return (datetime.strptime(text, _TIME) + by).strftime(_TIME)


def _length(entry: Entry) -> timedelta:
    return datetime.fromisoformat(entry.end) - datetime.fromisoformat(entry.start)


def _entries(fields: Mapping[str, Any]) -> dict[str, Entry]:
    title = _PRIVATE if fields["private"] else fields["title"]
    found = {}
    if due := fields["due"]:
        lasts = timedelta(days=1) if len(due) == _DAY else _DUE_LASTS
        found[DUE] = Entry(_DUE_TITLE + title, due, _shift(due, lasts))
    if start := fields["planned_start"]:
        end = fields["planned_end"]
        if len(start) == _DAY:
            end = _shift(end or start, timedelta(days=1))
        elif end <= start:
            end = _shift(start, _PLAN_LASTS)
        found[PLAN] = Entry(title, start, end)
    return found


def _people(task: Mapping[str, Any], everyone: Iterable[str]) -> list[str]:
    """Return who still has to do it."""
    fields = task["fields"]
    if fields["assignees"]:
        ticked = task["ticks"] if fields["everyone"] else ()
        return [person for person in fields["assignees"] if person not in ticked]
    if fields["anyone"]:
        return [fields["doing"]] if fields["doing"] else list(everyone)
    return []


def wanted(
    tasks: Iterable[Mapping[str, Any]], calendars: Mapping[str, str], today: date
) -> dict[Place, Entry]:
    """Return every entry that the calendars should hold. Calendars are given by person."""
    oldest = today - KEPT_FOR
    found = {}
    for task in tasks:
        fields = task["fields"]
        if (
            task["deleted"]
            or task["done"]
            or fields["someday"]
            or fields["kind"] not in ("", "project")
        ):
            continue
        entries = _entries(fields)
        for person in _people(task, calendars):
            for part, entry in entries.items():
                if person in calendars and day_of(entry.end) >= oldest:
                    found[Place(calendars[person], task["id"], part)] = entry
    return found


def change_to_task(
    fields: Mapping[str, Any], part: str, before: Entry, now: Entry
) -> dict[str, str]:
    """Return the task's fields that a changed entry changes."""
    new: dict[str, str] = {}
    if now.title != before.title and not fields["private"]:
        title = now.title.strip()
        if part == DUE:
            title = re.sub(r"^due:\s*", "", title, flags=re.IGNORECASE)
        # An entry without a title leaves the task's own.
        if title:
            new["title"] = title
    if (now.start, now.end) != (before.start, before.end):
        if part == DUE:
            new["due"] = now.start
        else:
            new["planned_start"], new["planned_end"] = now.start, _planned_end(fields, before, now)
    return {name: value for name, value in new.items() if fields[name] != value}


def _planned_end(fields: Mapping[str, Any], before: Entry, now: Entry) -> str:
    """Return the end of a period, or nothing if the task never had one and still needs none."""
    last = _shift(now.end, -timedelta(days=1)) if now.all_day else now.end
    if now.all_day and last <= now.start:
        return ""
    same = now.all_day == before.all_day and _length(now) == _length(before)
    return "" if same and not fields["planned_end"] else last


def new_task(entry: Entry, notes: str | None, place: str | None) -> tuple[str, dict[str, Any]]:
    """Return the part and the fields of a task for an entry that somebody typed in."""
    title = entry.title.strip()
    part = DUE if re.match(r"due:", title, flags=re.IGNORECASE) else PLAN
    if part == DUE:
        title = title[len("due:") :].strip()
        dates = {"due": entry.start}
    else:
        last = _shift(entry.end, -timedelta(days=1)) if entry.all_day else entry.end
        dates = {"planned_start": entry.start, "planned_end": last if last > entry.start else ""}
    # Google keeps what is typed on its website as HTML.
    text = re.sub(r"<br\s*/?>|</p>|</li>", "\n", notes or "")
    text = html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text)).strip()
    lines = [text] if text else []
    if place:
        lines.append(f"Where: {place}")
    fields = {
        "title": (title or _UNNAMED)[:_LONGEST_TITLE],
        "description": "\n".join(lines)[:_LONGEST_NOTES],
        # Still to be filled in.
        "rough": True,
        **dates,
    }
    return part, fields


def cleared(part: str) -> dict[str, str]:
    """Return what a deleted entry changes: only its own date."""
    return {"due": ""} if part == DUE else {"planned_start": "", "planned_end": ""}
