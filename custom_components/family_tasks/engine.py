"""The task rules and storage. No Home Assistant imports, so it can move elsewhere.

Clients never send a whole task. They send one small operation, such as "set the
due date" or "complete occurrence 3". Operations are applied one at a time, each
in its own transaction, so either all of an operation is saved or none of it is.

* Every operation has a unique ID. Sending it again changes nothing and returns
  the first answer.
* Every field remembers the change number that last touched it. An edit names the
  last change number its sender had seen, so an edit based on an old value is refused.
* A completion names the occurrence it is for, so a repeating task moves on once.
* Someone who may not see a task gets the same answer as if it did not exist.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from typing import Any

from .dates import day_of, next_dates
from .fields import (
    DATES,
    FIELDS,
    ITEMS,
    MAX_ITEMS,
    MAX_ITEMS_OTHERWISE,
    REQUIRED,
    UNTIL_DONE,
    InvalidOperation,
    check_field,
    check_item,
    check_period,
)
from .maintenance import due_jobs

_EVERYONE = "*"
_KEEP_ANSWERS = timedelta(days=180)
_KEEP_UNUSED_PHOTOS = timedelta(days=7)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS changes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    user_id TEXT,
    source TEXT NOT NULL,
    at TEXT NOT NULL,
    change TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS changes_task ON changes (task_id, seq);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    seq INTEGER NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_seq ON tasks (seq);
CREATE TABLE IF NOT EXISTS operations (
    op_id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    task_id TEXT NOT NULL,
    request TEXT NOT NULL,
    answer TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS photos (
    id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    user_id TEXT NOT NULL,
    task_id TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""
_VERSION = 1


@dataclass(frozen=True)
class Actor:
    """Who is asking, and through what."""

    user_id: str | None
    source: str
    admin: bool = False
    person: str | None = None


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def can_see(actor: Actor, task: Mapping[str, Any]) -> bool:
    """Everyone sees a task, unless it is private."""
    return (
        not task["fields"]["private"]
        or actor.admin
        or (actor.user_id is not None and actor.user_id == task["created_by"])
        or (actor.person is not None and actor.person in _involved(task))
    )


def _involved(task: Mapping[str, Any]) -> list[str]:
    """The people on a task, and anyone who has been asked to take it over."""
    fields = task["fields"]
    return [*fields["assignees"], *([fields["offered_to"]] if fields["offered_to"] else [])]


def _could_see(actor: Actor, task: Mapping[str, Any]) -> bool:
    """Whether they could see it at some point, and may still hold a copy."""
    return _EVERYONE in task["shown_to"] or actor.person in task["shown_to"]


def finished(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return every time a task was done, oldest first.

    A deleted task was a mistake or is no longer wanted. If it repeated, the times it
    was done still happened, so those stay.
    """
    photos = [item["id"] for item in task["photos"]]
    past = [
        {
            **entry,
            "notes": entry["notes"] or "",
            "photos": [photo for photo in entry["photos"] if photo in photos],
        }
        for entry in task["past"]
    ]
    if (done := task["done"]) and not task["deleted"]:
        people = sorted(task["ticks"]) or ([done["person"]] if done["person"] else [])
        notes = task["fields"]["description"]
        past.append({**done, "people": people, "notes": notes, "photos": photos})
    return past


class TaskEngine:
    """Applies operations one at a time and stores the result."""

    def __init__(self, path: str, now: Callable[[], datetime]) -> None:
        """Open the database, creating it if needed. "now" is the household's local time."""
        self._lock = Lock()
        self._now = now
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        found = self._db.execute("PRAGMA user_version").fetchone()[0]
        if found > _VERSION:
            self._db.close()
            raise RuntimeError("the task database was made by a newer version of Family Tasks")
        self._db.executescript(_SCHEMA)
        self._db.execute(f"PRAGMA user_version={_VERSION}")

    def close(self) -> None:
        """Close the database."""
        with self._lock:
            self._db.close()

    # Backups

    def begin_backup(self) -> None:
        """Make the files safe to copy while tasks keep changing.

        Everything so far goes into the main file, which then stays as it is. New
        changes only add to the end of the "-wal" file, so any copy of it is valid.
        """
        with self._lock:
            self._db.execute("PRAGMA wal_autocheckpoint=0")
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()

    def end_backup(self) -> None:
        """Go back to normal after a backup."""
        with self._lock:
            self._db.execute("PRAGMA wal_autocheckpoint=1000")

    # Reading

    def changes(self, actor: Actor, since: int = 0) -> dict[str, Any]:
        """Return the tasks that changed after a change number.

        A task the reader can no longer see is returned as "gone", so that their
        copy is removed. If they never could see it, it is not mentioned.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT body FROM tasks WHERE seq > ? ORDER BY seq", (since,)
            ).fetchall()
            last = self._last_change()
        tasks, gone = [], []
        for row in rows:
            task = json.loads(row[0])
            if can_see(actor, task):
                tasks.append(_public(task))
            elif since and _could_see(actor, task):
                gone.append(task["id"])
        return {"seq": last, "tasks": tasks, "gone": gone}

    def task(self, actor: Actor, task_id: str) -> dict[str, Any] | None:
        """Return one task, or None if it does not exist or may not be seen."""
        with self._lock:
            task = self._load(task_id)
        return _public(task) if task and can_see(actor, task) else None

    def history(self, actor: Actor, task_id: str) -> list[dict[str, Any]] | None:
        """Return every saved change to a task, oldest first."""
        with self._lock:
            task = self._load(task_id)
            if task is None or not can_see(actor, task):
                return None
            rows = self._db.execute(
                "SELECT seq, user_id, source, at, change FROM changes "
                "WHERE task_id = ? ORDER BY seq",
                (task_id,),
            ).fetchall()
        return [
            {"seq": seq, "user_id": user_id, "source": source, "at": at, **json.loads(change)}
            for seq, user_id, source, at, change in rows
        ]

    # For Family Tasks itself, which sees everything

    def every_task(self) -> list[dict[str, Any]]:
        """Return all tasks and other records, private and deleted ones too."""
        with self._lock:
            return [json.loads(row[0]) for row in self._db.execute("SELECT body FROM tasks")]

    def last_change(self) -> int:
        """Return the number of the latest change."""
        with self._lock:
            return self._last_change()

    def changes_since(self, since: int) -> list[dict[str, Any]]:
        """Return what people changed after a change number, oldest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT task_id, user_id, change FROM changes WHERE seq > ? ORDER BY seq", (since,)
            ).fetchall()
        return [
            {"task_id": task_id, "user_id": user_id, **json.loads(change)}
            for task_id, user_id, change in rows
        ]

    # Settings the whole household shares

    def setting(self, name: str) -> Any:
        """Return a shared setting, or None if it was never set."""
        with self._lock:
            row = self._db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_setting(self, name: str, value: Any) -> None:
        """Save a shared setting. The caller checks that it is allowed and makes sense."""
        with self._lock:
            self._db.execute(
                "INSERT INTO settings VALUES (?, ?) "
                "ON CONFLICT (name) DO UPDATE SET value = excluded.value",
                (name, _dump(value)),
            )

    # Photos. The files themselves are kept by photos.py.

    def add_photo(self, actor: Actor, photo_id: str) -> bool:
        """Note an uploaded photo. False if someone else already used that ID."""
        with self._lock:
            self._db.execute(
                "INSERT INTO photos (id, at, user_id) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                (photo_id, self._now().isoformat(), actor.user_id),
            )
            owner = self._db.execute(
                "SELECT user_id FROM photos WHERE id = ?", (photo_id,)
            ).fetchone()
        return owner[0] == actor.user_id

    def can_open_photo(self, actor: Actor, photo_id: str) -> bool:
        """Whether they may open a photo: it is on a task they can see, or they just sent it."""
        with self._lock:
            row = self._db.execute(
                "SELECT user_id, task_id FROM photos WHERE id = ?", (photo_id,)
            ).fetchone()
            if row is None:
                return False
            if row[1] is None:
                return row[0] == actor.user_id
            task = self._load(row[1])
        return task is not None and can_see(actor, task)

    def tidy(self) -> list[str]:
        """Forget old answers, and return photos that were sent but never used."""
        now = self._now()
        unused_before = (now - _KEEP_UNUSED_PHOTOS).isoformat()
        with self._lock:
            self._db.execute(
                "DELETE FROM operations WHERE at < ?", ((now - _KEEP_ANSWERS).isoformat(),)
            )
            rows = self._db.execute(
                "DELETE FROM photos WHERE task_id IS NULL AND at < ? RETURNING id",
                (unused_before,),
            ).fetchall()
        return [row[0] for row in rows]

    # Changing

    def apply(self, actor: Actor, operation: Mapping[str, Any]) -> dict[str, Any]:
        """Apply one operation and return what happened, with the task as it now stands."""
        op_id, task_id = operation.get("op_id"), operation.get("task_id")
        for name, value in (("op_id", op_id), ("task_id", task_id)):
            if not isinstance(value, str) or not 1 <= len(value) <= 100:
                raise InvalidOperation(f"{name} is missing or too long")
        request = _dump([actor.user_id, operation])

        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                seen = self._db.execute(
                    "SELECT request, answer FROM operations WHERE op_id = ?", (op_id,)
                ).fetchone()
                if seen:
                    if seen[0] != request:
                        raise InvalidOperation("op_id was used for something else")
                    answer = json.loads(seen[1])
                else:
                    answer = self._apply_new(actor, task_id, operation)
                    self._db.execute(
                        "INSERT INTO operations VALUES (?, ?, ?, ?, ?)",
                        (op_id, self._now().isoformat(), task_id, request, _dump(answer)),
                    )
                task = self._load(task_id)
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        if task and can_see(actor, task):
            return {**answer, "task": _public(task)}
        return answer

    def add_due_jobs(self) -> int:
        """Add the maintenance tasks whose time has come. Returns how many were added."""
        actor = Actor(None, "maintenance")
        added = 0
        with self._lock:
            tasks = [json.loads(row[0]) for row in self._db.execute("SELECT body FROM tasks")]
            for task_id, fields in due_jobs(tasks, self._now().date()):
                if self._load(task_id):
                    continue
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    self._create(actor, task_id, {"fields": fields})
                    self._db.execute("COMMIT")
                except BaseException:
                    self._db.execute("ROLLBACK")
                    raise
                added += 1
        return added

    def _apply_new(
        self, actor: Actor, task_id: str, operation: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind = operation.get("type")
        task = self._load(task_id)
        if kind == "create":
            if task:
                raise InvalidOperation("task_id is already used")
            return self._create(actor, task_id, operation)
        if task is None or not can_see(actor, task):
            return {"status": "not_found"}
        if kind in ("delete", "restore"):
            deleted = kind == "delete"
            if task["deleted"] == deleted:
                return {"status": "unchanged"}
            task["deleted"] = deleted
            return self._save(actor, task, {"type": kind})
        if task["deleted"]:
            return {"status": "deleted"}
        handler = {
            "set": self._set,
            "complete": self._complete,
            "reopen": self._reopen,
            "add_item": self._add_item,
            "set_item": self._set_item,
            "remove_item": self._remove_item,
        }.get(kind)
        if handler is None:
            raise InvalidOperation(f"unknown operation: {kind}")
        return handler(actor, task, operation)

    def _create(self, actor: Actor, task_id: str, operation: Mapping[str, Any]) -> dict[str, Any]:
        given = operation.get("fields")
        if not isinstance(given, Mapping) or "title" not in given:
            raise InvalidOperation("title is missing")
        for name, value in given.items():
            check_field(name, value)
        fields = {**FIELDS, **given}
        check_period(fields)
        task = {
            "id": task_id,
            "created_by": actor.user_id,
            "source": actor.source,
            "created_at": self._now().isoformat(timespec="seconds"),
            "deleted": False,
            "occurrence": 1,
            "done": None,
            "ticks": {},
            "fields": fields,
            "versions": {},
            **{kind: [] for kind in ITEMS},
            "anchors": {name: day_of(fields[name]).day for name in DATES if fields[name]},
            "previous": None,
            "past": [],
            "shown_to": [],
        }
        return self._save(actor, task, {"type": "create", "fields": dict(given)}, list(FIELDS))

    def _set(
        self, actor: Actor, task: dict[str, Any], operation: Mapping[str, Any]
    ) -> dict[str, Any]:
        given, base = operation.get("fields"), operation.get("base")
        if not isinstance(given, Mapping) or not given:
            raise InvalidOperation("fields are missing")
        if type(base) is not int:
            raise InvalidOperation("base is missing")
        for name, value in given.items():
            check_field(name, value)
        fields = task["fields"]
        new = {name: value for name, value in given.items() if fields[name] != value}
        if not new:
            return {"status": "unchanged"}
        conflicts = sorted(name for name in new if task["versions"][name] > base)
        if conflicts:
            return {"status": "conflict", "fields": conflicts}
        if "private" in new and not (
            actor.admin or (actor.user_id is not None and actor.user_id == task["created_by"])
        ):
            raise InvalidOperation("only the creator or an administrator can change who sees it")
        old = {name: fields[name] for name in new}
        fields.update(new)
        if new.keys() & set(DATES):
            check_period(fields)
        for name in new.keys() & set(DATES):
            task["anchors"].pop(name, None)
            if fields[name]:
                task["anchors"][name] = day_of(fields[name]).day
        task["ticks"] = {
            person: user for person, user in task["ticks"].items() if person in fields["assignees"]
        }
        change = {"type": "set", "old": old, "new": new}
        touched = set(new)
        if task["done"] is None and task["ticks"] and self._all_ticked(task):
            # Everyone still needed had already ticked it.
            change["completed"] = task["occurrence"]
            touched |= set(self._finish(actor, task))
        return self._save(actor, task, change, sorted(touched))

    # Ticking

    @staticmethod
    def _needs_everyone(task: Mapping[str, Any]) -> bool:
        return task["fields"]["everyone"] and len(task["fields"]["assignees"]) > 1

    def _all_ticked(self, task: Mapping[str, Any]) -> bool:
        return not self._needs_everyone(task) or set(task["fields"]["assignees"]) <= set(
            task["ticks"]
        )

    def _complete(
        self, actor: Actor, task: dict[str, Any], operation: Mapping[str, Any]
    ) -> dict[str, Any]:
        occurrence = self._occurrence(operation)
        # A shared screen says who did it. Otherwise it is whoever is signed in.
        person = operation.get("person", actor.person)
        if person is not None and not isinstance(person, str):
            raise InvalidOperation("wrong type for person")
        if occurrence > task["occurrence"]:
            raise InvalidOperation("that occurrence does not exist yet")
        if occurrence < task["occurrence"] or task["done"] is not None:
            return {"status": "already_done", "done": self._completion(task, occurrence)}
        change = {"type": "complete", "occurrence": occurrence, "person": person}
        if self._needs_everyone(task):
            if person not in task["fields"]["assignees"]:
                raise InvalidOperation("everyone assigned has to tick this themselves")
            if person in task["ticks"]:
                return {"status": "already_done", "done": {"person": person}}
        if person is not None:
            task["ticks"][person] = actor.user_id
        if not self._all_ticked(task):
            return self._save(actor, task, {**change, "type": "tick"})
        moved = self._finish(actor, task, person)
        return self._save(actor, task, change, moved)

    def _finish(self, actor: Actor, task: dict[str, Any], person: str | None = None) -> list[str]:
        """Mark it done, or move a repeating task on. Returns the dates that moved."""
        fields = task["fields"]
        done = {
            "person": person,
            "user_id": actor.user_id,
            "at": self._now().isoformat(timespec="seconds"),
        }
        cleared = [name for name in UNTIL_DONE if fields[name]]
        fields.update(dict.fromkeys(cleared, ""))
        if not fields["repeat"]:
            task["done"] = done
            return cleared
        dates = {name: fields[name] for name in DATES}
        new = next_dates(dates, fields["repeat"], task["anchors"], self._now().date())
        task["previous"] = {
            "done": done,
            "dates": dates,
            "anchors": dict(task["anchors"]),
            "ticks": task["ticks"],
            "subtasks_done": [item["id"] for item in task["subtasks"] if item["done"]],
            "parts_bought": [item["id"] for item in task["parts"] if item["bought"]],
        }
        task["past"].append(self._past(task, done))
        for name in new:
            task["anchors"].setdefault(name, day_of(new[name]).day)
        if fields["repeat"]["mode"] == "from_done":
            task["anchors"] = {name: day_of(text).day for name, text in new.items()}
        fields.update(new)
        for item in task["subtasks"]:
            item["done"] = False
        for item in task["parts"]:
            item["bought"] = False
        task["occurrence"] += 1
        task["ticks"] = {}
        return [*new, *cleared]

    @staticmethod
    def _past(task: Mapping[str, Any], done: Mapping[str, Any]) -> dict[str, Any]:
        """Describe a finished occurrence. Notes and photos go with the first one after they came."""
        shown = {photo for entry in task["past"] for photo in entry["photos"]}
        notes = next((e["notes"] for e in reversed(task["past"]) if e["notes"] is not None), "")
        written = task["fields"]["description"]
        return {
            **done,
            "people": sorted(task["ticks"]),
            "notes": written if written != notes else None,
            "photos": [item["id"] for item in task["photos"] if item["id"] not in shown],
        }

    def _reopen(
        self, actor: Actor, task: dict[str, Any], operation: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Undo a tick. For a repeating task, only the latest occurrence can be undone."""
        occurrence = self._occurrence(operation)
        change = {"type": "reopen", "occurrence": occurrence}
        if occurrence == task["occurrence"]:
            if task["done"] is None and not task["ticks"]:
                return {"status": "unchanged"}
            person = operation.get("person", actor.person)
            if self._needs_everyone(task) and person in task["ticks"]:
                del task["ticks"][person]
                change["person"] = person
            elif task["done"] is None:
                return {"status": "unchanged"}
            else:
                task["ticks"] = {}
            task["done"] = None
            return self._save(actor, task, change)

        previous = task["previous"]
        if occurrence != task["occurrence"] - 1 or previous is None or task["ticks"]:
            return {"status": "too_late"}
        changed = [n for n in (*DATES, "repeat") if task["versions"][n] > previous["seq"]]
        if changed:
            return {"status": "conflict", "fields": changed}
        moved = [name for name in DATES if task["fields"][name] != previous["dates"][name]]
        task["fields"].update(previous["dates"])
        task["anchors"] = previous["anchors"]
        task["ticks"] = {}
        if self._needs_everyone(task):
            person = operation.get("person", actor.person)
            task["ticks"] = {p: user for p, user in previous["ticks"].items() if p != person}
            if self._all_ticked(task):
                task["ticks"] = {}
        for item in task["subtasks"]:
            item["done"] = item["id"] in previous["subtasks_done"]
        for item in task["parts"]:
            item["bought"] = item["id"] in previous["parts_bought"]
        task["occurrence"] = occurrence
        task["previous"] = None
        task["past"].pop()
        return self._save(actor, task, change, moved)

    @staticmethod
    def _occurrence(operation: Mapping[str, Any]) -> int:
        occurrence = operation.get("occurrence")
        if type(occurrence) is not int or occurrence < 1:
            raise InvalidOperation("occurrence is missing")
        return occurrence

    def _completion(self, task: Mapping[str, Any], occurrence: int) -> dict[str, Any] | None:
        """Who completed an occurrence, and when."""
        if occurrence == task["occurrence"]:
            return task["done"]
        rows = self._db.execute(
            "SELECT user_id, at, change FROM changes WHERE task_id = ? ORDER BY seq DESC",
            (task["id"],),
        )
        for user_id, at, raw in rows:
            change = json.loads(raw)
            completed = change.get("completed")
            if change["type"] == "complete":
                completed = change["occurrence"]
            if completed == occurrence:
                return {"person": change.get("person"), "user_id": user_id, "at": at}
        return None

    # Subtasks, links and photos

    @staticmethod
    def _list(task: dict[str, Any], operation: Mapping[str, Any]) -> tuple[str, str, Any]:
        kind, item_id = operation.get("list"), operation.get("item_id")
        if not isinstance(kind, str) or kind not in ITEMS:
            raise InvalidOperation(f"list must be one of {', '.join(ITEMS)}")
        if not isinstance(item_id, str) or not 1 <= len(item_id) <= 100:
            raise InvalidOperation("item_id is missing or too long")
        return kind, item_id, next((i for i in task[kind] if i["id"] == item_id), None)

    def _add_item(
        self, actor: Actor, task: dict[str, Any], operation: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id, existing = self._list(task, operation)
        given = operation.get("values", {})
        if not isinstance(given, Mapping):
            raise InvalidOperation("values are missing")
        if existing:
            raise InvalidOperation("item_id is already used")
        most = MAX_ITEMS.get(kind, MAX_ITEMS_OTHERWISE)
        if len(task[kind]) >= most:
            raise InvalidOperation(f"a task can hold {most} {kind}")
        if REQUIRED.get(kind, "") not in ("", *given):
            raise InvalidOperation(f"{REQUIRED[kind]} is missing")
        for name, value in given.items():
            check_item(kind, name, value)
        if kind == "photos":
            claimed = self._db.execute(
                "UPDATE photos SET task_id = ? "
                "WHERE id = ? AND user_id = ? AND (task_id IS NULL OR task_id = ?)",
                (task["id"], item_id, actor.user_id, task["id"]),
            ).rowcount
            if not claimed:
                raise InvalidOperation("send the photo first")
        item = {"id": item_id, **ITEMS[kind], **given, "versions": {}}
        if kind == "comments":
            item["by"] = actor.user_id
            item["at"] = self._now().isoformat(timespec="seconds")
        task[kind].append(item)
        change = {"type": "add_item", "list": kind, "item_id": item_id, "values": dict(given)}
        return self._save(actor, task, change, item=item, touched=list(ITEMS[kind]))

    def _set_item(
        self, actor: Actor, task: dict[str, Any], operation: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id, item = self._list(task, operation)
        given, base = operation.get("values"), operation.get("base")
        if not isinstance(given, Mapping) or not given:
            raise InvalidOperation("values are missing")
        if type(base) is not int:
            raise InvalidOperation("base is missing")
        for name, value in given.items():
            check_item(kind, name, value)
        if item is None:
            return {"status": "item_removed"}
        if kind == "comments" and item["by"] != actor.user_id:
            raise InvalidOperation("only its writer can change a comment")
        new = {name: value for name, value in given.items() if item[name] != value}
        if not new:
            return {"status": "unchanged"}
        conflicts = sorted(name for name in new if item["versions"][name] > base)
        if conflicts:
            return {"status": "conflict", "fields": conflicts}
        old = {name: item[name] for name in new}
        item.update(new)
        change = {"type": "set_item", "list": kind, "item_id": item_id, "old": old, "new": new}
        return self._save(actor, task, change, item=item, touched=list(new))

    def _remove_item(
        self, actor: Actor, task: dict[str, Any], operation: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id, item = self._list(task, operation)
        if item is None:
            return {"status": "unchanged"}
        if kind == "comments" and item["by"] != actor.user_id and not actor.admin:
            raise InvalidOperation("only its writer or an administrator can remove a comment")
        task[kind].remove(item)
        old = {name: item[name] for name in ITEMS[kind]}
        return self._save(
            actor, task, {"type": "remove_item", "list": kind, "item_id": item_id, "old": old}
        )

    # Saving

    def _load(self, task_id: str) -> dict[str, Any] | None:
        row = self._db.execute("SELECT body FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def _last_change(self) -> int:
        return self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM changes").fetchone()[0]

    def _save(
        self,
        actor: Actor,
        task: dict[str, Any],
        change: Mapping[str, Any],
        touched: list[str] | None = None,
        item: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        seq = self._db.execute(
            "INSERT INTO changes (task_id, user_id, source, at, change) VALUES (?, ?, ?, ?, ?)",
            (
                task["id"],
                actor.user_id,
                actor.source,
                self._now().isoformat(timespec="seconds"),
                _dump(change),
            ),
        ).lastrowid
        task["seq"] = seq
        task["changed_at"] = self._now().isoformat(timespec="seconds")
        if task["previous"]:
            task["previous"].setdefault("seq", seq)
        for name in touched or []:
            (item or task)["versions"][name] = seq
        fields = task["fields"]
        shown = _involved(task) if fields["private"] else [_EVERYONE]
        task["shown_to"] = sorted({*task["shown_to"], *shown})
        self._db.execute(
            "INSERT INTO tasks VALUES (?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET seq = excluded.seq, body = excluded.body",
            (task["id"], seq, _dump(task)),
        )
        return {"status": "applied", "seq": seq}


def _public(task: Mapping[str, Any]) -> dict[str, Any]:
    """Return a task without the engine's own notes."""
    hidden = ("anchors", "previous", "shown_to")
    return {
        **{name: value for name, value in task.items() if name not in hidden},
        "can_undo": task["previous"] is not None,
    }
