"""Which maintenance tasks are due to be added.

Nothing about progress is saved on a schedule. It is worked out from the tasks the
schedule has already added, so undoing or deleting one of those puts it right.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from datetime import date, timedelta
from typing import Any

from .dates import day_of, step

_MAX_STEPS = 5000


def job_id(schedule: Mapping[str, Any], due: date) -> str:
    """Name the task for one date, so that it can only be added once."""
    return f"job-{schedule['id']}-{due.isoformat()}"


def next_due(schedule: Mapping[str, Any], jobs: Iterable[Mapping[str, Any]]) -> date | None:
    """Return the next date with no task yet. None while one is open, or if there are no more.

    A deleted task counts as skipped, so the next one is a full period later.
    """
    last, counted = date.min, date.min
    for job in jobs:
        if job["done"] is None and not job["deleted"]:
            return None
        meant_for = date.fromisoformat(job["id"][-10:])
        finished = day_of(job["done"]["at"]) if job["done"] else meant_for
        last = max(last, meant_for, finished)
        counted = max(counted, finished)
    start = day_of(schedule["start"])
    if start > last:
        return start
    if not schedule["every"]:
        return None
    if schedule["mode"] == "from_done":
        return step(schedule, counted, 1, counted.day)
    for times in range(1, _MAX_STEPS):
        if (due := step(schedule, start, times, start.day)) > last:
            return due
    return None


def next_due_of(schedule: Mapping[str, Any], tasks: Iterable[Mapping[str, Any]]) -> date | None:
    """Return the next date, given every task."""
    if not schedule["start"]:
        return None
    return next_due(schedule, [t for t in tasks if t["fields"]["schedule"] == schedule["id"]])


def due_jobs(
    tasks: Iterable[Mapping[str, Any]], today: date
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield the ID and fields of every maintenance task that should now be added."""
    tasks = list(tasks)
    jobs: dict[str, list[Mapping[str, Any]]] = {}
    for task in tasks:
        if schedule_id := task["fields"]["schedule"]:
            jobs.setdefault(schedule_id, []).append(task)
    for asset in tasks:
        fields = asset["fields"]
        if fields["kind"] != "asset" or fields["retired"] or asset["deleted"]:
            continue
        for schedule in asset["schedules"]:
            if not schedule["start"]:
                continue
            due = next_due(schedule, jobs.get(schedule["id"], ()))
            if due is None or due - timedelta(days=schedule["lead"]) > today:
                continue
            yield (
                job_id(schedule, due),
                {
                    "title": f"{schedule['title']}: {fields['title']}"[:200],
                    "due": due.isoformat(),
                    "area": fields["area"],
                    "private": fields["private"],
                    "assets": [asset["id"]],
                    "assignees": [schedule["assignee"]] if schedule["assignee"] else [],
                    "anyone": not schedule["assignee"],
                    "schedule": schedule["id"],
                    "contact": fields["contact"],
                },
            )
