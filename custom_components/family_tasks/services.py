"""Home Assistant actions, for Claude and for automations.

They follow the same rules as the apps. There is no permanent delete.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime
from functools import partial
from typing import Any
from uuid import uuid4

import voluptuous as vol
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError, UnknownUser
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .dates import day_of
from .engine import Actor, finished
from .fields import FIELDS, InvalidOperation
from .household import Household, async_actor, async_household, async_people
from .maintenance import next_due_of

_SEARCHED = ("title", "description", "trade", "asset_type")
SOURCES = ("claude", "automation", "dashboard", "action")

_PROBLEMS = {
    "not_found": "There is no such task",
    "deleted": "That task is deleted. Restore it first",
    "too_late": "That is too old to undo",
}


def _when(value: Any) -> str:
    """Accept a date, or a date and time, and write it the way tasks store it."""
    if value in ("", None):
        return ""
    if isinstance(value, str):
        value = dt_util.parse_datetime(value) if len(value) > 10 else dt_util.parse_date(value)
    if isinstance(value, datetime):
        if value.tzinfo:
            value = dt_util.as_local(value)
        return value.strftime("%Y-%m-%dT%H:%M")
    if isinstance(value, date):
        return value.isoformat()
    raise vol.Invalid("give a date such as 2026-12-28, or a date and time")


_SOURCE = {vol.Optional("source"): vol.In(SOURCES)}
_TASK = {vol.Required("task_id"): cv.string}
_ASSET = {vol.Required("asset"): cv.string}
_FIELDS = {
    vol.Optional("description"): cv.string,
    vol.Optional("assignees"): cv.ensure_list_csv,
    vol.Optional("anyone"): cv.boolean,
    vol.Optional("everyone"): cv.boolean,
    vol.Optional("private"): cv.boolean,
    vol.Optional("area"): cv.string,
    vol.Optional("project"): cv.string,
    vol.Optional("assets"): cv.ensure_list_csv,
    vol.Optional("contact"): cv.string,
    vol.Optional("waiting"): vol.In(("", "part", "trade")),
    vol.Optional("waiting_on"): cv.string,
    vol.Optional("someday"): cv.boolean,
    vol.Optional("dry"): cv.boolean,
    vol.Optional("priority"): vol.In(("low", "normal", "high")),
    vol.Optional("effort"): vol.In(("", "small", "medium", "large")),
    vol.Optional("due"): _when,
    vol.Optional("planned_start"): _when,
    vol.Optional("planned_end"): _when,
    vol.Optional("repeat_every"): vol.All(vol.Coerce(int), vol.Range(min=0, max=1000)),
    vol.Optional("repeat_unit", default="week"): vol.In(("day", "week", "month", "year")),
    vol.Optional("repeat_mode", default="schedule"): vol.In(("schedule", "from_done")),
}


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the actions."""
    extra = {
        vol.Optional("subtasks"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("links"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("parts"): vol.All(cv.ensure_list, [cv.string]),
    }
    add = {
        vol.Required("title"): cv.string,
        **_FIELDS,
        **extra,
        vol.Optional("request_id"): vol.All(cv.string, vol.Length(min=1, max=60)),
    }
    update = {
        **_TASK,
        vol.Optional("title"): cv.string,
        **_FIELDS,
        **extra,
        vol.Optional("last_seen_change"): vol.All(vol.Coerce(int), vol.Range(min=0)),
    }
    find = {
        vol.Optional("status", default="open"): vol.In(("open", "done", "deleted", "all")),
        vol.Optional("assignee"): cv.string,
        vol.Optional("area"): cv.string,
        vol.Optional("project"): cv.string,
        vol.Optional("asset"): cv.string,
        vol.Optional("asset_type"): cv.string,
        vol.Optional("search"): cv.string,
    }
    project = {
        vol.Required("title"): cv.string,
        **{key: _FIELDS[key] for key in _FIELDS if key in ("description", "due", "private")},
    }
    asset = {
        vol.Required("title"): cv.string,
        vol.Optional("asset_type"): cv.string,
        vol.Optional("warranty"): _when,
        **{key: _FIELDS[key] for key in _FIELDS if key in ("description", "area", "contact")},
    }
    contact = {
        vol.Required("title"): cv.string,
        **{vol.Optional(key): cv.string for key in ("trade", "phone", "email", "description")},
    }
    note = {
        vol.Required("title"): cv.string,
        vol.Optional("description"): cv.string,
        vol.Optional("area"): cv.string,
    }
    comment = {
        **_TASK,
        vol.Required("text"): cv.string,
        vol.Optional("mentions"): cv.ensure_list_csv,
    }
    search = {vol.Optional("search"): cv.string}
    tick = {**_TASK, vol.Optional("person"): cv.string}
    subtask = {
        **_TASK,
        vol.Required("subtask_id"): cv.string,
        vol.Optional("done", default=True): cv.boolean,
    }

    def register(
        name: str,
        handler: Callable[[Call], Awaitable[ServiceResponse]],
        schema: Mapping[Any, Any],
        response: SupportsResponse = SupportsResponse.OPTIONAL,
    ) -> None:
        async def handle(call: ServiceCall) -> ServiceResponse:
            answer = await handler(await Call.start(hass, call))
            return answer if call.return_response else None

        hass.services.async_register(
            DOMAIN, name, handle, vol.Schema({**schema, **_SOURCE}), response
        )

    register("list_tasks", _list_tasks, find, SupportsResponse.ONLY)
    register("get_task", _get_task, _TASK, SupportsResponse.ONLY)
    register("add_task", _add_task, add)
    register("update_task", _update_task, update)
    register("set_subtask", _set_subtask, subtask)
    register("list_projects", _list_projects, {}, SupportsResponse.ONLY)
    register("add_project", _add_project, project)
    for name, kind in (("assets", "asset"), ("contacts", "contact"), ("handbook", "note")):
        register(f"list_{name}", partial(_list_records, name, kind), search, SupportsResponse.ONLY)
    register("list_parts", _list_parts, {}, SupportsResponse.ONLY)
    register("get_asset", _get_asset, _ASSET, SupportsResponse.ONLY)
    register("add_asset", partial(_add_record, "asset"), asset)
    register("add_contact", partial(_add_record, "contact"), contact)
    register("add_note", partial(_add_record, "note"), note)
    register("add_comment", _add_comment, comment)
    register("complete_task", _complete_task, tick)
    register("reopen_task", _reopen_task, tick)
    register("delete_task", _delete_task, _TASK)
    register("restore_task", _restore_task, _TASK)


class Call:
    """One action call: who made it, and how names map to people and rooms."""

    def __init__(self, hass: HomeAssistant, household: Household, actor: Actor, data) -> None:
        """Look up the people and rooms."""
        self.hass = hass
        self.household = household
        self.actor = actor
        self.data = data
        self.people = async_people(hass)
        self.areas = ar.async_get(hass)
        # Everything the caller can see that is not deleted, and three kinds of it.
        self.records: dict[str, Mapping[str, Any]] = {}
        self.projects: dict[str, str] = {}
        self.assets: dict[str, Mapping[str, Any]] = {}
        self.contacts: dict[str, Mapping[str, Any]] = {}

    @classmethod
    async def start(cls, hass: HomeAssistant, call: ServiceCall) -> Call:
        """Work out who is asking. An automation runs without a user."""
        user = None
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise UnknownUser(context=call.context)
        source = call.data.get("source") or ("action" if user else "automation")
        household = async_household(hass)
        made = cls(hass, household, async_actor(hass, user, source), call.data)
        await made.load_groups()
        return made

    def person(self, text: str) -> str:
        """Find a person by name, entity or ID."""
        wanted = text.strip().casefold()
        for person in self.people:
            if wanted in (person["id"], person["entity_id"], person["name"].casefold()):
                return person["id"]
        names = ", ".join(sorted(person["name"] for person in self.people))
        raise ServiceValidationError(f"There is no person called {text}. There are: {names}")

    def area(self, text: str) -> str:
        """Find a room by name or ID. Empty means the whole house."""
        if not text.strip():
            return ""
        area = self.areas.async_get_area(text) or self.areas.async_get_area_by_name(text)
        if area is None:
            names = ", ".join(sorted(area.name for area in self.areas.async_list_areas()))
            raise ServiceValidationError(f"There is no room called {text}. There are: {names}")
        return area.id

    async def load_groups(self) -> None:
        """Look up the projects, assets and contacts the caller can see."""
        found = await self.read(self.household.engine.changes)
        self.records = {t["id"]: t["fields"] for t in found["tasks"] if not t["deleted"]}
        self.projects = {key: fields["title"] for key, fields in self._of_kind("project")}
        self.assets = dict(self._of_kind("asset"))
        self.contacts = dict(self._of_kind("contact"))

    def _of_kind(self, kind: str) -> list[tuple[str, Mapping[str, Any]]]:
        return [(key, fields) for key, fields in self.records.items() if fields["kind"] == kind]

    def contact(self, text: str) -> str:
        """Find a contact by name or ID. Empty means nobody."""
        wanted = text.strip().casefold()
        for key, contact in self.contacts.items():
            if wanted in (key.casefold(), contact["title"].casefold()):
                return key
        if wanted:
            raise ServiceValidationError(f"There is no contact called {text}")
        return ""

    def asset(self, text: str) -> str:
        """Find an asset by name or ID. Several can share a name, in different rooms."""
        if text in self.assets:
            return text
        wanted = text.strip().casefold()
        found = [key for key, asset in self.assets.items() if asset["title"].casefold() == wanted]
        if len(found) > 1 and self.data.get("area"):
            area = self.area(self.data["area"])
            found = [key for key in found if self.assets[key]["area"] == area]
        if len(found) != 1:
            problem = "There is no asset" if not found else "There is more than one asset"
            raise ServiceValidationError(f"{problem} called {text}. Use list_assets to find its ID")
        return found[0]

    def project(self, text: str) -> str | None:
        """Find a project by name or ID."""
        wanted = text.strip().casefold()
        for project_id, name in self.projects.items():
            if wanted in (project_id.casefold(), name.casefold()):
                return project_id
        return None

    async def project_for(self, text: str) -> str:
        """Find a project, or start one if the name is new. Empty means no project."""
        if not text.strip():
            return ""
        if found := self.project(text):
            return found
        project_id = f"project-{uuid4().hex}"
        # Named in a private task, so the name may be private as well.
        private = self.data.get("private", False)
        fields = {"title": text.strip(), "kind": "project", "private": private}
        await self.apply("create", project_id, fields=fields)
        self.projects[project_id] = text.strip()
        return project_id

    async def fields(self) -> dict[str, Any]:
        """Turn the call's data into task fields."""
        given = {name: self.data[name] for name in FIELDS if name in self.data}
        if "assignees" in given:
            given["assignees"] = list(
                dict.fromkeys(self.person(name) for name in given["assignees"] if name.strip())
            )
        if "area" in given:
            given["area"] = self.area(given["area"])
        if "contact" in given:
            given["contact"] = self.contact(given["contact"])
        if "project" in given:
            given["project"] = await self.project_for(given["project"])
        if "assets" in given:
            names = [name for name in given["assets"] if name.strip()]
            given["assets"] = list(dict.fromkeys(self.asset(name) for name in names))
        if "repeat_every" in self.data:
            every = self.data["repeat_every"]
            given["repeat"] = (
                {
                    "every": every,
                    "unit": self.data["repeat_unit"],
                    "mode": self.data["repeat_mode"],
                }
                if every
                else {}
            )
        return given

    async def read(self, reader: Callable[..., Any], *args: Any) -> Any:
        """Read from the task database."""
        return await self.hass.async_add_executor_job(reader, self.actor, *args)

    async def task(self) -> dict[str, Any]:
        """Return the task the call is about."""
        task = await self.read(self.household.engine.task, self.data["task_id"])
        if task is None:
            raise ServiceValidationError(_PROBLEMS["not_found"])
        return task

    async def apply(
        self, kind: str, task_id: str, op_id: str | None = None, **extra: Any
    ) -> dict[str, Any]:
        """Apply one operation, and explain it if it was refused."""
        operation = {"op_id": op_id or uuid4().hex, "type": kind, "task_id": task_id, **extra}
        try:
            result = await self.household.async_apply(self.actor, operation)
        except InvalidOperation as err:
            raise ServiceValidationError(str(err)) from err
        status = result["status"]
        if status in _PROBLEMS:
            raise ServiceValidationError(_PROBLEMS[status])
        if status == "conflict":
            changed = ", ".join(result["fields"])
            raise ServiceValidationError(
                f"Someone else changed {changed} in the meantime. Nothing was saved. "
                "Read the task again before changing it"
            )
        return result

    def describe(self, task: Mapping[str, Any]) -> dict[str, Any]:
        """Write a task with names instead of IDs, leaving out what is empty."""
        names = {person["id"]: person["name"] for person in self.people}
        users = {person["user_id"]: person["name"] for person in self.people if person["user_id"]}
        fields = dict(task["fields"])
        area = self.areas.async_get_area(fields["area"]) if fields["area"] else None
        fields["area"] = area.name if area else fields["area"]
        fields["assignees"] = [names.get(person, "Unknown") for person in fields["assignees"]]
        fields["project"] = self.projects.get(fields["project"], "")
        fields["assets"] = [self.assets[a]["title"] for a in fields["assets"] if a in self.assets]
        for name in ("contact", "waiting_task"):
            fields[name] = self.records.get(fields[name], {}).get("title", "")
        for name in ("doing", "offered_to", "offered_by"):
            fields[name] = names.get(fields[name], "")
        fields["pinned_by"] = [names.get(person, "Unknown") for person in fields["pinned_by"]]
        fields = {name: value for name, value in fields.items() if name not in ("kind", "schedule")}
        done = task["done"]
        described = {
            "task_id": task["id"],
            "status": "deleted" if task["deleted"] else "done" if done else "open",
            **fields,
            "subtasks": [
                {
                    "subtask_id": item["id"],
                    "title": item["title"],
                    "done": item["done"],
                    "assignee": names.get(item["assignee"], ""),
                }
                for item in task["subtasks"]
            ],
            "links": [item["url"] for item in task["links"]],
            "parts": [_only(item, "title", "quantity", "bought") for item in task["parts"]],
            "comments": [
                {"by": users.get(item["by"], "Unknown"), "at": item["at"], "text": item["text"]}
                for item in task["comments"]
            ],
            "jobs": [_only(item, "title", "before") for item in task["jobs"]],
            "maintenance": [
                _only(item, "title", "start", "every", "unit", "mode", "lead")
                for item in task["schedules"]
            ],
            "photos": len(task["photos"]),
            "ticked_by": [names.get(person, "Unknown") for person in task["ticks"]],
            "done_by": done and (names.get(done["person"]) or users.get(done["user_id"])),
            "done_at": done and done["at"],
            "created_by": users.get(task["created_by"]) or task["source"],
        }
        kept = {
            name: value for name, value in described.items() if value not in (None, "", [], {}, 0)
        }
        return {**kept, "last_change": task["seq"]}

    def describe_past(self, task: Mapping[str, Any], entry: Mapping[str, Any]) -> dict[str, Any]:
        """Write one finished job with names instead of IDs."""
        names = {person["id"]: person["name"] for person in self.people}
        users = {person["user_id"]: person["name"] for person in self.people if person["user_id"]}
        people = [names.get(person, "Unknown") for person in entry["people"]]
        return {
            "task_id": task["id"],
            "title": task["fields"]["title"],
            "done_at": entry["at"],
            "done_by": people or [users.get(entry["user_id"], "Home Assistant")],
            **({"notes": entry["notes"]} if entry["notes"] else {}),
            **({"photos": len(entry["photos"])} if entry["photos"] else {}),
        }


def _only(item: Mapping[str, Any], *names: str) -> dict[str, Any]:
    return {name: item[name] for name in names}


async def _list_tasks(call: Call) -> ServiceResponse:
    found = await call.read(call.household.engine.changes)
    status, search = call.data["status"], call.data.get("search", "").casefold()
    person = call.person(call.data["assignee"]) if "assignee" in call.data else None
    area = call.area(call.data["area"]) if "area" in call.data else None
    project = None
    if "project" in call.data and (project := call.project(call.data["project"])) is None:
        raise ServiceValidationError(f"There is no project called {call.data['project']}")
    asset = call.asset(call.data["asset"]) if "asset" in call.data else None
    kind = call.data["asset_type"].strip().casefold() if "asset_type" in call.data else None
    tasks = []
    for task in found["tasks"]:
        fields = task["fields"]
        state = "deleted" if task["deleted"] else "done" if task["done"] else "open"
        if (
            not fields["kind"]
            and status in (state, "all")
            and (person is None or person in fields["assignees"] or _is_for_anyone(fields))
            and (area is None or area == fields["area"])
            and (project is None or project == fields["project"])
            and (asset is None or asset in fields["assets"])
            and (kind is None or kind in _asset_types(call, fields["assets"]))
            and search in f"{fields['title']} {fields['description']}".casefold()
        ):
            tasks.append(call.describe(task))
    return {"tasks": tasks}


def _is_for_anyone(fields: Mapping[str, Any]) -> bool:
    return fields["anyone"] and not fields["assignees"]


def _asset_types(call: Call, assets: list[str]) -> set[str]:
    return {call.assets[a]["asset_type"].casefold() for a in assets if a in call.assets}


async def _list_records(name: str, kind: str, call: Call) -> ServiceResponse:
    found = await call.read(call.household.engine.changes)
    search = call.data.get("search", "").strip().casefold()
    return {
        name: [
            call.describe(task)
            for task in found["tasks"]
            if task["fields"]["kind"] == kind
            and not task["deleted"]
            and search in " ".join(task["fields"][f] for f in _SEARCHED).casefold()
        ]
    }


async def _list_parts(call: Call) -> ServiceResponse:
    """Return what is still to be bought, for every open task."""
    found = await call.read(call.household.engine.changes)
    return {
        "parts": [
            {**_only(item, "title", "quantity"), "for": task["fields"]["title"]}
            for task in found["tasks"]
            if not (task["deleted"] or task["done"] or task["fields"]["kind"])
            for item in task["parts"]
            if not item["bought"]
        ]
    }


async def _get_asset(call: Call) -> ServiceResponse:
    """Return an asset with everything ever done to it, newest first."""
    asset_id = call.asset(call.data["asset"])
    everything = (await call.read(call.household.engine.changes))["tasks"]
    asset = next(task for task in everything if task["id"] == asset_id)
    tasks = [task for task in everything if asset_id in task["fields"]["assets"]]
    past = [call.describe_past(task, entry) for task in tasks for entry in finished(task)]
    past.sort(key=lambda entry: dt_util.parse_datetime(entry["done_at"]), reverse=True)
    still_open = [task for task in tasks if not task["done"] and not task["deleted"]]
    dates = [day_of(task["fields"]["due"]) for task in still_open if task["fields"]["due"]]
    if not asset["fields"]["retired"]:
        dates += [day for item in asset["schedules"] if (day := next_due_of(item, everything))]
    return {
        "asset": call.describe(asset),
        **({"last_done": past[0]["done_at"]} if past else {}),
        **({"next_due": min(dates).isoformat()} if dates else {}),
        "open_tasks": [call.describe(task) for task in still_open],
        "history": past,
    }


async def _add_record(kind: str, call: Call) -> ServiceResponse:
    record_id = f"{kind}-{uuid4().hex}"
    await call.apply("create", record_id, fields={**await call.fields(), "kind": kind})
    return await _current(call, record_id)


async def _add_comment(call: Call) -> ServiceResponse:
    task = await call.task()
    mentions = [call.person(name) for name in call.data.get("mentions", []) if name.strip()]
    values = {"text": call.data["text"], "mentions": list(dict.fromkeys(mentions))}
    await call.apply("add_item", task["id"], list="comments", item_id=uuid4().hex, values=values)
    return await _current(call, task["id"])


async def _list_projects(call: Call) -> ServiceResponse:
    found = await call.read(call.household.engine.changes)
    tasks = [task for task in found["tasks"] if not task["deleted"]]
    listed = []
    for project in tasks:
        if project["id"] in call.projects:
            inside = [task for task in tasks if task["fields"]["project"] == project["id"]]
            left = sum(1 for task in inside if not task["done"])
            listed.append({**call.describe(project), "tasks": len(inside), "tasks_left": left})
    return {"projects": listed}


async def _add_project(call: Call) -> ServiceResponse:
    if call.project(call.data["title"]):
        raise ServiceValidationError(f"There is already a project called {call.data['title']}")
    project_id = f"project-{uuid4().hex}"
    await call.apply("create", project_id, fields={**await call.fields(), "kind": "project"})
    return await _current(call, project_id)


async def _get_task(call: Call) -> ServiceResponse:
    task = await call.task()
    history = await call.read(call.household.engine.history, task["id"])
    users = {person["user_id"]: person["name"] for person in call.people if person["user_id"]}
    return {
        "task": call.describe(task),
        "history": [
            {
                "at": entry["at"],
                "by": users.get(entry["user_id"], "Home Assistant"),
                "through": entry["source"],
                "what": entry["type"],
                **({"changed": sorted(entry["new"])} if "new" in entry else {}),
            }
            for entry in history or []
        ],
    }


async def _add_items(call: Call, task_id: str, request_id: str) -> None:
    for kind, name in (("subtasks", "title"), ("links", "url"), ("parts", "title")):
        for n, value in enumerate(call.data.get(kind, [])):
            item_id = f"{request_id}-{kind}-{n}"
            await call.apply(
                "add_item", task_id, item_id, list=kind, item_id=item_id, values={name: value}
            )


async def _add_task(call: Call) -> ServiceResponse:
    # The same request ID always makes the same task, so a repeated call adds nothing.
    request_id = call.data.get("request_id") or uuid4().hex
    task_id = f"task-{request_id}"
    await call.apply("create", task_id, f"{request_id}-create", fields=await call.fields())
    await _add_items(call, task_id, request_id)
    task = await call.read(call.household.engine.task, task_id)
    # An automation can add a private task that it is not allowed to read back.
    return {"task": call.describe(task) if task else {"task_id": task_id}}


async def _update_task(call: Call) -> ServiceResponse:
    task = await call.task()
    if fields := await call.fields():
        base = call.data.get("last_seen_change", task["seq"])
        await call.apply("set", task["id"], fields=fields, base=base)
    await _add_items(call, task["id"], uuid4().hex)
    return await _current(call, task["id"])


async def _set_subtask(call: Call) -> ServiceResponse:
    task = await call.task()
    result = await call.apply(
        "set_item",
        task["id"],
        list="subtasks",
        item_id=call.data["subtask_id"],
        values={"done": call.data["done"]},
        base=task["seq"],
    )
    if result["status"] == "item_removed":
        raise ServiceValidationError("There is no such subtask")
    return await _current(call, task["id"])


async def _complete_task(call: Call) -> ServiceResponse:
    task = await call.task()
    who = {"person": call.person(call.data["person"])} if "person" in call.data else {}
    result = await call.apply("complete", task["id"], occurrence=task["occurrence"], **who)
    return {**await _current(call, task["id"]), "already_done": result["status"] == "already_done"}


async def _reopen_task(call: Call) -> ServiceResponse:
    task = await call.task()
    who = {"person": call.person(call.data["person"])} if "person" in call.data else {}
    occurrence = task["occurrence"]
    if task["done"] is None and not task["ticks"] and task["can_undo"]:
        occurrence -= 1
    await call.apply("reopen", task["id"], occurrence=occurrence, **who)
    return await _current(call, task["id"])


async def _delete_task(call: Call) -> ServiceResponse:
    await call.apply("delete", call.data["task_id"])
    return await _current(call, call.data["task_id"])


async def _restore_task(call: Call) -> ServiceResponse:
    await call.apply("restore", call.data["task_id"])
    return await _current(call, call.data["task_id"])


async def _current(call: Call, task_id: str) -> dict[str, Any]:
    """Return the task as it now stands. Unassigning yourself can hide a private one."""
    task = await call.read(call.household.engine.task, task_id)
    return {"task": call.describe(task) if task else {"task_id": task_id}}
