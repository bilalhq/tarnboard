# Changelog

## Unreleased

- Projects are now a list you manage. Use **Projects** in the sidebar to add a project before any task uses it, or
  to rename one: every task in it follows, and each task's activity log records the rename. Adding and renaming
  projects needs the permission to create tasks.
- The task dialog picks the project from that list instead of taking free text.
- Projects already typed on tasks in 1.1.0 become entries in the list on first start; names that differ only in
  upper and lower case become one project.

## 1.1.0

- Tasks have an optional project and an optional deadline. Cards show both; deadlines turn amber when they are
  two days away or less and red when they are overdue, until the task is done.
- Filter the board by project. A new task starts in the project the board is filtered to.
- The database is upgraded automatically on first start (schema version 2), after a backup of the old file.

## 1.0.0

First public release.

- Board and compact views, drag-and-drop between columns, priorities, assignees, search and filters.
- Archive with locked tasks and a full activity log per task.
- Live updates across browsers (Server-Sent Events) and edit-conflict detection.
- User accounts with admin and member roles, first-run setup code, temporary passwords.
- Daily SQLite backups, rotating server log, health check endpoint, optional HTTPS.
- Runs from an unpacked ZIP or as a pip-installed `tarnboard` command; `TARNBOARD_HOME` chooses the data folder.
