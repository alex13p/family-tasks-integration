"""Dates and repeats.

A date is "2026-12-28", or "2026-12-28T18:30" when a time matters. Times are the
household's own clock time, so 18:30 stays 18:30 when the clocks change.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from typing import Any

UNITS = ("day", "week", "month", "year")
_MAX_STEPS = 5000


def is_date(text: str) -> bool:
    """Whether the text is a date, with or without a time, in the one accepted form."""
    for shape in ("%Y-%m-%d", "%Y-%m-%dT%H:%M"):
        try:
            if datetime.strptime(text, shape).strftime(shape) == text:
                return True
        except ValueError:
            continue
    return False


def day_of(text: str) -> date:
    """Return the day, without the time."""
    return date.fromisoformat(text[:10])


def _on_day(text: str, day: date) -> str:
    return day.isoformat() + text[10:]


def _months_later(day: date, months: int, anchor: int) -> date:
    """Move by months. A task for the 31st uses the last day of a shorter month."""
    years, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(years, month + 1, min(anchor, monthrange(years, month + 1)[1]))


def _stepper(repeat: Mapping[str, Any]) -> Callable[[date, int, int], date]:
    every, unit = repeat["every"], repeat["unit"]
    if unit in ("day", "week"):
        size = every * (7 if unit == "week" else 1)
        return lambda day, times, _: day + timedelta(days=size * times)
    size = every * (12 if unit == "year" else 1)
    return lambda day, times, anchor: _months_later(day, size * times, anchor)


def step(repeat: Mapping[str, Any], day: date, times: int, anchor: int) -> date:
    """Move a day on by a number of repeats."""
    return _stepper(repeat)(day, times, anchor)


def next_dates(
    dates: Mapping[str, str],
    repeat: Mapping[str, Any],
    anchors: Mapping[str, int],
    today: date,
) -> dict[str, str]:
    """Return the dates of the next occurrence, which is always after today.

    A fixed schedule keeps its rhythm however late the task was done. A repeat
    counted "from done" starts again from today. Every date moves together, so the
    gap between the planned time and the deadline is kept.
    """
    move = _stepper(repeat)
    given = {name: text for name, text in dates.items() if text}
    if not given:
        return {"due": move(today, 1, today.day).isoformat()}
    lead = "due" if "due" in given else "planned_start"
    lead_day = day_of(given[lead])

    if repeat["mode"] == "from_done":
        shift = move(today, 1, today.day) - lead_day
        return {name: _on_day(text, day_of(text) + shift) for name, text in given.items()}

    times = 1
    while move(lead_day, times, anchors.get(lead, lead_day.day)) <= today and times < _MAX_STEPS:
        times += 1
    moved = {
        name: _on_day(text, move(day_of(text), times, anchors.get(name, day_of(text).day)))
        for name, text in given.items()
    }
    if "planned_end" in given:
        # Measured from the start, so a period keeps its length in a shorter month.
        length = day_of(given["planned_end"]) - day_of(given["planned_start"])
        end = day_of(moved["planned_start"]) + length
        moved["planned_end"] = _on_day(given["planned_end"], end)
    return moved
