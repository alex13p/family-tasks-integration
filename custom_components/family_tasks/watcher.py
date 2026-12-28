"""Reads sensors and the weather forecast for the suggestions and the dry days."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from homeassistant.const import STATE_ON
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.util import dt as dt_util

from .engine import Actor
from .suggestions import Reading, Suggestion, Watch

if TYPE_CHECKING:
    from .household import Household

_LOGGER = logging.getLogger(__name__)

_EVERY = timedelta(minutes=30)
# Sensors settle for a while after Home Assistant starts.
_FIRST = timedelta(minutes=5)
_WET = {"rainy", "pouring", "lightning", "lightning-rainy", "snowy", "snowy-rainy", "hail"}
_LIKELY, _SOME_RAIN = 35, 0.5
_ACTOR = Actor(None, "suggestion")


def _number(state: State) -> float | None:
    try:
        return float(state.state)
    except ValueError:
        return None


class Watcher:
    """Looks every half hour."""

    def __init__(self, hass: HomeAssistant, household: Household) -> None:
        """Remember where the tasks are. "dry" holds the coming days without rain."""
        self._hass, self._household = hass, household
        self.dry: list[str] | None = None

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start looking. Returns what stops it."""
        stops = [
            async_call_later(self._hass, _FIRST, self.async_look),
            async_track_time_interval(self._hass, self.async_look, _EVERY),
        ]

        @callback
        def stop() -> None:
            for one in stops:
                one()

        return stop

    async def async_look(self, *_: Any) -> None:
        """Look at everything once."""
        await self._async_weather()
        batteries, problems = self._async_readings()
        values = self._async_values()
        today = dt_util.now().date()
        engine = self._household.engine

        def find() -> bool:
            before = engine.setting("suggested") or {}
            seen = dict(before)
            watch = Watch(seen, engine.every_task())
            low, charged = watch.batteries(batteries)
            bad, fixed = watch.problems(problems)
            found = [*low, *bad, *watch.usage(values), *watch.warranties(today)]
            for suggestion in found:
                self._add(suggestion)
            for key in (*charged, *fixed):
                self._withdraw(key)
            if seen != before:
                engine.set_setting("suggested", seen)
            return bool(found or charged or fixed)

        if await self._hass.async_add_executor_job(find):
            async_dispatcher_send(self._hass, self._household.signal)

    def _add(self, suggestion: Suggestion) -> None:
        self._household.engine.apply(
            _ACTOR,
            {
                "op_id": str(uuid4()),
                "type": "create",
                "task_id": f"suggest-{uuid4()}",
                "fields": suggestion.fields | {"schedule": f"suggest-{suggestion.key}"[:100]},
            },
        )

    def _withdraw(self, key: str) -> None:
        """Take a suggestion back if nobody has answered it."""
        for task in self._household.engine.every_task():
            fields = task["fields"]
            if (
                fields["kind"] == "suggestion"
                and fields["schedule"] == f"suggest-{key}"[:100]
                and not task["deleted"]
            ):
                self._household.engine.apply(
                    _ACTOR, {"op_id": str(uuid4()), "type": "delete", "task_id": task["id"]}
                )

    @callback
    def _async_readings(self) -> tuple[list[Reading], list[Reading]]:
        """Return the batteries, and whatever can report a problem. Phones are left out."""
        entities, devices = er.async_get(self._hass), dr.async_get(self._hass)
        batteries, problems = [], []
        for state in self._hass.states.async_all(("sensor", "binary_sensor")):
            kind = state.attributes.get("device_class")
            if kind not in ("battery", "problem"):
                continue
            entry = entities.async_get(state.entity_id)
            if entry is None or entry.platform == "mobile_app" or entry.hidden_by:
                continue
            device = devices.async_get(entry.device_id) if entry.device_id else None
            name = (device and (device.name_by_user or device.name)) or state.name
            area = entry.area_id or (device.area_id if device else None) or ""
            is_switch = state.domain == "binary_sensor"
            value = _number(state)
            if is_switch:
                value = {"on": 1.0, "off": 0.0}.get(state.state)
                if kind == "battery" and value is not None:
                    value = 0.0 if state.state == STATE_ON else 100.0
            elif kind == "battery" and state.attributes.get("unit_of_measurement") != "%":
                continue
            reading = Reading(entry.id, name, value, area, entry.device_id or "")
            if kind == "battery":
                batteries.append(reading)
            elif is_switch:
                problems.append(reading)
        return batteries, problems

    @callback
    def _async_values(self) -> dict[str, float]:
        """Return every sensor that counts something, by the name an asset's meter uses."""
        entities = er.async_get(self._hass)
        return {
            f"entity:{entry.id}": value
            for state in self._hass.states.async_all("sensor")
            if (entry := entities.async_get(state.entity_id))
            and (value := _number(state)) is not None
        }

    async def _async_weather(self) -> None:
        """Note the coming days that should stay dry."""
        places = self._hass.states.async_all("weather")
        if not places:
            self.dry = None
            return
        try:
            answer = await self._hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": places[0].entity_id, "type": "daily"},
                blocking=True,
                return_response=True,
            )
        except HomeAssistantError as err:
            _LOGGER.debug("No forecast: %s", err)
            return
        days = (answer or {}).get(places[0].entity_id, {}).get("forecast", [])
        self.dry = [day for one in days if (day := _dry_day(one))]


def _dry_day(forecast: dict[str, Any]) -> str | None:
    moment = dt_util.parse_datetime(str(forecast.get("datetime")))
    wet = (
        forecast.get("condition") in _WET
        or (forecast.get("precipitation_probability") or 0) > _LIKELY
        or (forecast.get("precipitation") or 0) > _SOME_RAIN
    )
    return None if wet or moment is None else dt_util.as_local(moment).date().isoformat()
