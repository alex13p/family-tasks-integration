# Family Tasks

A Home Assistant integration that stores a family's tasks: rooms, projects, reminders,
photos and maintenance jobs. Home use, early version.

## Install

1. In Home Assistant, open **Settings > Marketplace > Add from link** and add this repository.
2. Install **Family Tasks**, then restart Home Assistant.
3. Open **Settings > Devices & services > Add integration** and choose **Family Tasks**.

Tasks are kept in `family_tasks/tasks.db` and photos in `family_tasks/photos`, in Home
Assistant's configuration folder, so its normal backups include them.

## Wall screens

```yaml
type: custom:family-tasks-wall
title: Family tasks # optional
people: [person.sam, person.robin] # optional
```

Private tasks are never shown on a wall screen.

## Task calendars

An administrator can give each person a calendar in the app's settings. Due dates and planned
times are added there, and a change made in the calendar changes the task. An entry typed into
the calendar becomes a task that needs details. Use calendars made only for tasks. It works with any calendar in Home Assistant that can add and delete entries,
and never with somebody's main Google calendar.
