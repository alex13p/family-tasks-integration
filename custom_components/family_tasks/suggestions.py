"""Things that may need doing, found in Home Assistant. No Home Assistant imports.

A suggestion is never a task by itself. It waits in the app until someone agrees.
Each thing is suggested once, and again only after it was put right and then went
wrong once more.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from .dates import day_of

LOW_BATTERY = 15
GOOD_BATTERY = 40
WARRANTY_NOTICE = timedelta(days=30)


@dataclass
class Suggestion:
    """Something to put to the family."""

    key: str
    title: str
    description: str
    area: str = ""
    assets: list[str] = field(default_factory=list)

    @property
    def fields(self) -> dict[str, Any]:
        """Return it as the fields of a record."""
        return {
            "kind": "suggestion",
            "title": self.title[:200],
            "description": self.description,
            "area": self.area,
            "assets": self.assets,
        }


@dataclass(frozen=True)
class Reading:
    """One sensor. "value" is None while it is unknown, which changes nothing."""

    key: str
    name: str
    value: float | None
    area: str = ""
    device: str = ""


class Watch:
    """Compares what is seen now with what was seen before. "seen" is changed."""

    def __init__(self, seen: dict[str, Any], tasks: Iterable[Mapping[str, Any]]) -> None:
        """Take the memory, and the tasks to find assets in."""
        self._seen = seen
        self._assets = [
            task
            for task in tasks
            if task["fields"]["kind"] == "asset"
            and not task["deleted"]
            and not task["fields"]["retired"]
        ]

    def _asset_for(self, *targets: str) -> list[str]:
        """Return the asset that is linked to a device or sensor."""
        return [
            asset["id"]
            for asset in self._assets
            if any(link["target"] in targets for link in asset["ha_links"])
        ][:1]

    def batteries(self, readings: Iterable[Reading]) -> tuple[list[Suggestion], list[str]]:
        """Return new low batteries, and the keys of those that are fine again."""
        low, fine = [], []
        for reading in readings:
            key = f"battery-{reading.key}"
            if reading.value is None:
                continue
            if reading.value <= LOW_BATTERY and key not in self._seen:
                self._seen[key] = True
                low.append(
                    Suggestion(
                        key,
                        f"Change the battery: {reading.name}",
                        f"The battery is at {reading.value:g}%.",
                        reading.area,
                        self._asset_for(f"device:{reading.device}", f"entity:{reading.key}"),
                    )
                )
            elif reading.value >= GOOD_BATTERY and self._seen.pop(key, None):
                fine.append(key)
        return low, fine

    def problems(self, readings: Iterable[Reading]) -> tuple[list[Suggestion], list[str]]:
        """Return devices that newly report a problem, and those that no longer do."""
        bad, fine = [], []
        for reading in readings:
            key = f"problem-{reading.key}"
            if reading.value and key not in self._seen:
                self._seen[key] = True
                assets = self._asset_for(f"device:{reading.device}", f"entity:{reading.key}")
                text = "Home Assistant says that it has a problem."
                name = f"Look at {reading.name}"
                bad.append(Suggestion(key, name, text, reading.area, assets))
            elif reading.value == 0 and self._seen.pop(key, None):
                fine.append(key)
        return bad, fine

    def usage(self, values: Mapping[str, float]) -> list[Suggestion]:
        """Return the jobs that are due because something was used enough since last time."""
        found = []
        for asset in self._assets:
            for meter in asset["meters"]:
                value = values.get(meter["target"])
                if value is None or not meter["every"]:
                    continue
                key = f"usage-{meter['id']}"
                last = self._seen.get(key)
                if last is None or value < last:
                    # The first look, or the counter started again.
                    self._seen[key] = value
                elif value - last >= meter["every"]:
                    self._seen[key] = value
                    name = asset["fields"]["title"]
                    found.append(
                        Suggestion(
                            f"{key}-{value:g}",
                            f"{meter['title']}: {name}",
                            f"Used {value - last:g} {meter['unit']} since last time.".replace(
                                "  ", " "
                            ),
                            asset["fields"]["area"],
                            [asset["id"]],
                        )
                    )
        return found

    def warranties(self, today: date) -> list[Suggestion]:
        """Return the warranties that end soon."""
        found = []
        for asset in self._assets:
            fields = asset["fields"]
            if not fields["warranty"]:
                continue
            ends = day_of(fields["warranty"])
            key = f"warranty-{asset['id']}-{fields['warranty']}"
            if key in self._seen or not today <= ends <= today + WARRANTY_NOTICE:
                continue
            self._seen[key] = True
            found.append(
                Suggestion(
                    key,
                    f"Check it before the warranty ends: {fields['title']}",
                    f"The warranty ends on {ends.day} {ends:%B %Y}.",
                    fields["area"],
                    [asset["id"]],
                )
            )
        return found
