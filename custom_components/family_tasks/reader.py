"""Fills in the form from a sentence, with an AI that Home Assistant is already set up with.

It only ever answers the person who asked. Nothing is saved until they press Add.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .dates import UNITS, is_date

_FIELDS = {
    "title": "A short name for the task, without the date, person or room it mentions",
    "description": "Anything else worth keeping. Leave empty if there is nothing.",
    "people": "Names of the people who should do it, separated by commas, or empty",
    "room": "The room it is in, or empty",
    "due": "The deadline as YYYY-MM-DD or YYYY-MM-DDTHH:MM, only if one is given",
    "planned": "When they plan to do it, in the same form, only if it is given",
    "repeat": "How often it repeats, such as '2 week' or '1 month', or empty",
    "size": "small, medium or large, only if it is clear",
    "priority": "high, normal or low",
    "steps": "The separate steps, one on each line, only if several are mentioned",
    "parts": "Things that must be bought, one on each line, or empty",
}


@callback
def async_ai(hass: HomeAssistant) -> str | None:
    """Return the AI to ask. Claude comes first."""
    entities = er.async_get(hass)
    found = [
        entry
        for state in hass.states.async_all("ai_task")
        if (entry := entities.async_get(state.entity_id))
    ]
    found.sort(key=lambda entry: (entry.platform != "anthropic", entry.entity_id))
    return found[0].entity_id if found else None


async def async_read(
    hass: HomeAssistant,
    text: str,
    people: list[dict[str, Any]],
    rooms: list[dict[str, Any]],
    context: Context,
) -> dict[str, Any]:
    """Return what the sentence says, as the fields of a task."""
    now = dt_util.now()
    answer = await hass.services.async_call(
        "ai_task",
        "generate_data",
        {
            "task_name": "Family Tasks form",
            "entity_id": async_ai(hass),
            "instructions": (
                "Turn this note into one household task. Do not add anything it does not say.\n"
                f"Now: {now:%A %Y-%m-%d %H:%M}.\n"
                f"People: {', '.join(person['name'] for person in people)}.\n"
                f"Rooms: {', '.join(room['name'] for room in rooms)}.\n"
                f"Note: {text}"
            ),
            "structure": {
                name: {
                    "description": about,
                    "required": name == "title",
                    "selector": {"text": {}},
                }
                for name, about in _FIELDS.items()
            },
        },
        blocking=True,
        return_response=True,
        context=context,
    )
    return understood((answer or {}).get("data") or {}, people, rooms)


def understood(
    data: dict[str, Any], people: list[dict[str, Any]], rooms: list[dict[str, Any]]
) -> dict[str, Any]:
    """Keep only the parts of the answer that make sense."""
    said = {name: str(data.get(name) or "").strip() for name in _FIELDS}
    names = {name.strip().casefold() for name in said["people"].split(",")}
    every, _, unit = said["repeat"].partition(" ")
    unit = unit.rstrip("s")
    repeats = every.isdecimal() and 1 <= int(every) <= 1000 and unit in UNITS

    def choice(name: str, options: tuple[str, ...]) -> str:
        return said[name].casefold() if said[name].casefold() in options else ""

    def lines(name: str) -> list[str]:
        found = (line.strip(" -•\t") for line in said[name].splitlines())
        return [line[:200] for line in found if line][:20]

    return {
        "title": said["title"][:200],
        "description": said["description"][:10_000],
        "assignees": [person["id"] for person in people if person["name"].casefold() in names],
        "area": next(
            (r["id"] for r in rooms if r["name"].casefold() == said["room"].casefold()), ""
        ),
        "due": said["due"] if is_date(said["due"]) else "",
        "planned_start": said["planned"] if is_date(said["planned"]) else "",
        "repeat": f"{int(every)} {unit}" if repeats else "",
        "effort": choice("size", ("small", "medium", "large")),
        "priority": choice("priority", ("high", "low")) or "normal",
        "steps": lines("steps"),
        "parts": lines("parts"),
    }
