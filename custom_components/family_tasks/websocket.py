"""The live connection the apps use."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send

from .calendars import async_choices
from .engine import Actor
from .fields import InvalidOperation
from .household import (
    SIGNAL_CHANGED,
    Household,
    NotRunning,
    async_actor,
    async_household,
    async_people,
)
from .notifier import async_phones, checked
from .objects import async_counters, async_objects
from .reader import async_ai, async_read
from .reminders import Message

type Handler = Callable[[HomeAssistant, Household, Actor, dict[str, Any]], Awaitable[Any]]


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the commands."""
    commands = (
        ws_info,
        ws_objects,
        ws_set_house,
        ws_changes,
        ws_history,
        ws_apply,
        ws_subscribe,
        ws_reminders,
        ws_set_reminders,
        ws_test_reminder,
        ws_read,
        ws_calendars,
        ws_set_calendars,
    )
    for command in commands:
        websocket_api.async_register_command(hass, command)


def _answers(handler: Handler):
    """Find the household and the person asking, and turn problems into error replies."""

    @wraps(handler)
    async def answer(
        hass: HomeAssistant,
        connection: websocket_api.ActiveConnection,
        msg: dict[str, Any],
    ) -> None:
        try:
            household = async_household(hass)
            actor = async_actor(hass, connection.user, "app")
            result = await handler(hass, household, actor, msg)
        except NotRunning as err:
            connection.send_error(msg["id"], "not_running", str(err))
        except HomeAssistantError as err:
            connection.send_error(msg["id"], websocket_api.ERR_HOME_ASSISTANT_ERROR, str(err))
        except InvalidOperation as err:
            connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
        else:
            connection.send_result(msg["id"], result)

    return websocket_api.async_response(answer)


@websocket_api.websocket_command({vol.Required("type"): "family_tasks/info"})
@_answers
async def ws_info(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Return who is signed in, the people, and the rooms by floor."""
    return {
        "user_id": actor.user_id,
        "person": actor.person,
        "admin": actor.admin,
        "people": async_people(hass),
        "floors": [
            {"id": floor.floor_id, "name": floor.name, "level": floor.level}
            for floor in fr.async_get(hass).async_list_floors()
        ],
        "areas": [
            {"id": area.id, "name": area.name, "icon": area.icon, "floor": area.floor_id}
            for area in ar.async_get(hass).async_list_areas()
        ],
        # The coming dry days, or nothing if there is no forecast.
        "dry": household.watcher.dry,
        "ai": async_ai(hass) is not None,
        "house": await hass.async_add_executor_job(household.engine.setting, "house"),
    }


@websocket_api.websocket_command({vol.Required("type"): "family_tasks/objects"})
@_answers
async def ws_objects(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Return what an asset can be made from or linked to."""
    return {"objects": async_objects(hass), "counters": async_counters(hass)}


_ROOMS = vol.All([vol.All(str, vol.Length(min=1, max=100))], vol.Length(max=100))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "family_tasks/set_house",
        vol.Required("house"): {
            vol.Required("floors"): vol.All([_ROOMS], vol.Length(max=10)),
            vol.Required("outside"): _ROOMS,
            vol.Required("widths"): {str: vol.All(int, vol.Range(min=1, max=5))},
        },
    }
)
@websocket_api.require_admin
@_answers
async def ws_set_house(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> None:
    """Save where the rooms sit in the drawing of the house, for everyone."""
    await hass.async_add_executor_job(household.engine.set_setting, "house", msg["house"])
    async_dispatcher_send(hass, SIGNAL_CHANGED)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "family_tasks/changes",
        vol.Optional("since", default=0): vol.All(int, vol.Range(min=0)),
    }
)
@_answers
async def ws_changes(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Return the tasks that changed after a change number."""
    return await hass.async_add_executor_job(household.engine.changes, actor, msg["since"])


@websocket_api.websocket_command(
    {vol.Required("type"): "family_tasks/history", vol.Required("task_id"): str}
)
@_answers
async def ws_history(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Return every saved change to a task, or nothing if it cannot be seen."""
    found = await hass.async_add_executor_job(household.engine.history, actor, msg["task_id"])
    return {"history": found or []}


@websocket_api.websocket_command(
    {vol.Required("type"): "family_tasks/apply", vol.Required("operation"): dict}
)
@_answers
async def ws_apply(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Apply one operation as the signed-in user."""
    return await household.async_apply(actor, msg["operation"])


@websocket_api.websocket_command({vol.Required("type"): "family_tasks/subscribe"})
@callback
def ws_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Say when something changes. It never says what, so nothing private leaks."""

    @callback
    def changed() -> None:
        connection.send_event(msg["id"], {"changed": True})

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(hass, SIGNAL_CHANGED, changed)
    connection.send_result(msg["id"])


# Reminders. Everyone chooses their own.


def _person(actor: Actor) -> str:
    if actor.person is None:
        raise InvalidOperation("you are not a person in Home Assistant")
    return actor.person


@websocket_api.websocket_command({vol.Required("type"): "family_tasks/reminders"})
@_answers
async def ws_reminders(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Return what someone chose, and how many of their phones can be reached."""
    person = _person(actor)
    chosen = await hass.async_add_executor_job(household.engine.setting, "reminders") or {}
    return {"phones": len(async_phones(hass, person)), "chosen": checked(chosen.get(person, {}))}


_CLOCK = vol.Match(r"^([01]\d|2[0-3]):[0-5]\d$")


@websocket_api.websocket_command(
    {
        vol.Required("type"): "family_tasks/set_reminders",
        vol.Required("chosen"): {
            vol.Required("plan"): bool,
            vol.Required("due"): bool,
            vol.Required("people"): bool,
            vol.Required("weekly"): bool,
            vol.Required("quiet_from"): _CLOCK,
            vol.Required("quiet_to"): _CLOCK,
        },
    }
)
@_answers
async def ws_set_reminders(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> None:
    """Save what someone chose."""
    person = _person(actor)

    def save() -> None:
        chosen = household.engine.setting("reminders") or {}
        household.engine.set_setting("reminders", {**chosen, person: msg["chosen"]})

    await hass.async_add_executor_job(save)


@websocket_api.websocket_command({vol.Required("type"): "family_tasks/test_reminder"})
@_answers
async def ws_test_reminder(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Send a reminder that only says that reminders work."""
    message = Message(_person(actor), "test", "Family Tasks", "Reminders work on this phone.")
    return {"sent": await household.notifier.async_send(message)}


@websocket_api.websocket_command(
    {
        vol.Required("type"): "family_tasks/read",
        vol.Required("text"): vol.All(str, vol.Length(min=1, max=2000)),
    }
)
@_answers
async def ws_read(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Fill in a form from a sentence. It saves nothing."""
    if async_ai(hass) is None:
        raise InvalidOperation("there is no AI set up in Home Assistant")
    rooms = [{"id": area.id, "name": area.name} for area in ar.async_get(hass).async_list_areas()]
    context = Context(user_id=actor.user_id)
    return await async_read(hass, msg["text"], async_people(hass), rooms, context)


@websocket_api.websocket_command({vol.Required("type"): "family_tasks/calendars"})
@websocket_api.require_admin
@_answers
async def ws_calendars(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> dict[str, Any]:
    """Return the calendars that tasks can go into, and the one each person has."""
    return {"calendars": async_choices(hass), "chosen": await household.calendars.async_chosen()}


@websocket_api.websocket_command(
    {
        vol.Required("type"): "family_tasks/set_calendars",
        vol.Required("chosen"): {str: vol.All(str, vol.Length(min=1))},
    }
)
@websocket_api.require_admin
@_answers
async def ws_set_calendars(
    hass: HomeAssistant, household: Household, actor: Actor, msg: dict[str, Any]
) -> None:
    """Save the calendar that each person's tasks go into."""
    await household.calendars.async_choose(msg["chosen"])
