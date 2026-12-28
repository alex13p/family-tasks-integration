"""What a task can hold, and what counts as a valid value."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from .dates import UNITS, is_date

# A record that is not a plain task is still kept as one, so that it can have photos,
# notes and a history like any other. "note" is a page of the house handbook. A
# "suggestion" becomes a plain task when someone agrees to it.
KINDS = ("", "project", "asset", "contact", "template", "note", "suggestion")

DATES = ("due", "planned_start", "planned_end")

FIELDS: dict[str, Any] = {
    "kind": "",
    "title": "",
    "description": "",
    "assignees": [],
    # Open to whoever gets to it first. Without this, a task with no assignees still needs
    # someone to be chosen.
    "anyone": False,
    "everyone": False,
    "private": False,
    "area": "",
    # The IDs of its project and of the assets it is about. "schedule" is the maintenance
    # schedule that added it.
    "project": "",
    "assets": [],
    "schedule": "",
    "priority": "normal",
    "effort": "",
    "due": "",
    "planned_start": "",
    "planned_end": "",
    "repeat": {},
    # The people who keep it at the top of their own lists.
    "pinned_by": [],
    "someday": False,
    # Saved in a hurry, such as only a photo, and still to be filled in.
    "rough": False,
    # Only worth doing when it is dry outside.
    "dry": False,
    # The day someone last said that an old task is still wanted.
    "kept": "",
    # What it is held up by. "waiting_on" says more, "waiting_task" is another task's ID.
    "waiting": "",
    "waiting_on": "",
    "waiting_task": "",
    # The tradesperson who does it, or who looks after an asset.
    "contact": "",
    # Who has said "I'm on it", and who has been asked to take it over, by whom.
    "doing": "",
    "offered_to": "",
    "offered_by": "",
    # Only for assets.
    "asset_type": "",
    "retired": False,
    "warranty": "",
    # Only for contacts.
    "trade": "",
    "phone": "",
    "email": "",
}
# These no longer apply once a task is done.
UNTIL_DONE = ("waiting", "waiting_on", "waiting_task", "doing", "offered_to", "offered_by")

# The lists inside a task. Each item has its own ID, so two people can change
# different items at the same time.
ITEMS: dict[str, dict[str, Any]] = {
    "subtasks": {"title": "", "done": False, "assignee": ""},
    "links": {"url": "", "title": ""},
    "photos": {"caption": "", "stage": ""},
    # Things to buy for the job.
    "parts": {"title": "", "quantity": "", "bought": False},
    # The engine adds who wrote it and when. Mentions are the IDs of people.
    "comments": {"text": "", "mentions": []},
    # What a template adds. "before" is how many days ahead of the chosen date.
    "jobs": {"title": "", "area": "", "assignee": "", "effort": "", "before": 0},
    # What an asset is linked to in Home Assistant, such as "device:1234".
    "ha_links": {"target": "", "name": ""},
    # Maintenance by use. "target" is a sensor that counts up, such as "entity:1234".
    "meters": {"title": "", "target": "", "name": "", "every": 0, "unit": ""},
    # An asset's maintenance. "start" is the first date. "every" is 0 if it is only once.
    # The task is added "lead" days before it is due.
    "schedules": {
        "title": "",
        "start": "",
        "every": 0,
        "unit": "month",
        "mode": "from_done",
        "lead": 14,
        "assignee": "",
    },
}
REQUIRED = {
    "subtasks": "title",
    "links": "url",
    "ha_links": "target",
    "schedules": "title",
    "meters": "title",
    "parts": "title",
    "comments": "text",
    "jobs": "title",
}
MAX_ITEMS = {"comments": 1000}
MAX_ITEMS_OTHERWISE = 100

_CHOICES = {
    "kind": KINDS,
    "waiting": ("", "part", "trade", "task"),
    "stage": ("", "before", "after"),
    "priority": ("low", "normal", "high"),
    "effort": ("", "small", "medium", "large"),
}
_DAY, _YEAR = len("2026-12-28"), 365
_MOST_USE = 1_000_000
_LENGTHS = {"title": 200, "description": 10_000, "url": 2_000, "caption": 200, "text": 5_000}


class InvalidOperation(ValueError):
    """The operation is malformed or not allowed. Nothing was saved."""


def _check_text(name: str, value: str) -> None:
    if len(value) > _LENGTHS.get(name, 100):
        raise InvalidOperation(f"{name} is too long")


def _check_list(name: str, value: Any) -> None:
    if isinstance(value, list) and (
        not all(isinstance(item, str) and item for item in value) or len(set(value)) != len(value)
    ):
        raise InvalidOperation(f"{name} must all be different")


def _check_choice(name: str, value: Any) -> None:
    if name in _CHOICES and value not in _CHOICES[name]:
        raise InvalidOperation(f"{name} must be one of {', '.join(filter(None, _CHOICES[name]))}")


def check_field(name: str, value: Any) -> None:
    """Refuse a value that does not suit the field."""
    if name not in FIELDS:
        raise InvalidOperation(f"unknown field: {name}")
    if type(value) is not type(FIELDS[name]):
        raise InvalidOperation(f"wrong type for {name}")
    if isinstance(value, str):
        _check_text(name, value)
    if name == "title" and not value.strip():
        raise InvalidOperation("title is empty")
    _check_list(name, value)
    _check_choice(name, value)
    if name in DATES and value and not is_date(value):
        raise InvalidOperation(f"{name} is not a date")
    if name in ("warranty", "kept") and value and not (len(value) == _DAY and is_date(value)):
        raise InvalidOperation(f"{name} is not a date")
    if name == "repeat" and value:
        _check_repeat(value)


def _check_repeat(value: Mapping[str, Any]) -> None:
    if (
        set(value) != {"every", "unit", "mode"}
        or type(value["every"]) is not int
        or not 1 <= value["every"] <= 1000
        or value["unit"] not in UNITS
        or value["mode"] not in ("schedule", "from_done")
    ):
        raise InvalidOperation("repeat is not valid")


def check_period(fields: Mapping[str, Any]) -> None:
    """Refuse a planned period that has no start, or that ends before it starts."""
    start, end = fields["planned_start"], fields["planned_end"]
    if not end:
        return
    if not start:
        raise InvalidOperation("planned_end needs a planned_start")
    if len(start) != len(end):
        raise InvalidOperation("give both planned times, or neither")
    if end < start:
        raise InvalidOperation("planned_end is before planned_start")


def _check_schedule(name: str, value: Any) -> None:
    allowed = {
        "start": lambda: len(value) == _DAY and is_date(value),
        "every": lambda: 0 <= value <= 1000,
        "unit": lambda: value in UNITS,
        "mode": lambda: value in ("schedule", "from_done"),
        "lead": lambda: 0 <= value <= _YEAR,
    }
    if name in allowed and not allowed[name]():
        raise InvalidOperation(f"{name} is not valid")


def check_item(kind: str, name: str, value: Any) -> None:
    """Refuse a value that does not suit this part of a subtask, link or photo."""
    shape = ITEMS[kind]
    if name not in shape:
        raise InvalidOperation(f"unknown field: {name}")
    if type(value) is not type(shape[name]):
        raise InvalidOperation(f"wrong type for {name}")
    if isinstance(value, str):
        _check_text(name, value)
        if REQUIRED.get(kind) == name and not value.strip():
            raise InvalidOperation(f"{name} is empty")
    _check_list(name, value)
    _check_choice(name, value)
    if kind == "schedules":
        _check_schedule(name, value)
    if kind == "meters" and name == "every" and not 0 <= value <= _MOST_USE:
        raise InvalidOperation("every is not valid")
    if name == "before" and not 0 <= value <= _YEAR:
        raise InvalidOperation("before is not valid")
    if name == "url":
        try:
            parts = urlsplit(value)
        except ValueError as err:
            raise InvalidOperation("url is not valid") from err
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise InvalidOperation("only http and https links are allowed")
