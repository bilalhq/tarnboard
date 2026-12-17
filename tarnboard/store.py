"""SQLite storage for users, sessions, tasks and task activity."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Callable

from tarnboard import auth


log = logging.getLogger(__name__)

STATUSES = ("Todo", "In Progress", "To be reviewed", "Done")
PRIORITIES = ("Low", "Normal", "High", "Critical")
ROLES = ("admin", "member")
TITLE_MAX = 180
DESCRIPTION_MAX = 10_000
DISPLAY_NAME_MAX = 80
PROJECT_MAX = 80
DEADLINE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,39}$")
SESSION_REFRESH_SECONDS = 15 * 60
MAX_ID = 2**31 - 1

# Each entry upgrades the schema by one version; PRAGMA user_version records how many have run.
MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('admin', 'member')),
        can_create INTEGER NOT NULL DEFAULT 0,
        active INTEGER NOT NULL DEFAULT 1,
        must_change_password INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at REAL NOT NULL,
        last_seen REAL NOT NULL,
        expires_at REAL NOT NULL
    );
    CREATE INDEX sessions_user ON sessions(user_id);
    CREATE TABLE tasks (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        priority TEXT NOT NULL,
        assignee_id INTEGER REFERENCES users(id),
        created_at REAL NOT NULL,
        created_by TEXT NOT NULL,
        updated_at REAL NOT NULL,
        modified_by TEXT NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0,
        archived_at REAL,
        archived_by TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE task_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        at REAL NOT NULL,
        user_id INTEGER REFERENCES users(id),
        user TEXT NOT NULL,
        action TEXT NOT NULL,
        message TEXT NOT NULL
    );
    CREATE INDEX task_logs_task_id ON task_logs(task_id, id);
    """,
    """
    ALTER TABLE tasks ADD COLUMN project TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN deadline TEXT;
    """,
    # Projects become their own records so a rename reaches every task at once. tasks.project (free text in
    # schema 2) is copied across and then left unused: SQLite cannot drop a column on every supported version.
    """
    CREATE TABLE projects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        created_at REAL NOT NULL,
        created_by TEXT NOT NULL DEFAULT ''
    );
    INSERT INTO projects (name, created_at)
        SELECT MIN(project), MIN(created_at) FROM tasks WHERE project != '' GROUP BY project COLLATE NOCASE;
    ALTER TABLE tasks ADD COLUMN project_id INTEGER REFERENCES projects(id);
    UPDATE tasks SET project_id = (SELECT p.id FROM projects p WHERE p.name = tasks.project COLLATE NOCASE)
        WHERE project != '';
    """,
)

USER_COLUMNS = ("id", "username", "display_name", "role", "can_create", "active", "must_change_password", "created_at")
TASK_COLUMNS = (
    "id", "title", "description", "status", "priority", "assignee_id", "created_at", "created_by",
    "updated_at", "modified_by", "archived", "archived_at", "archived_by", "project_id", "deadline",
)
# Each task row also carries its project's name, read through this join.
TASK_SELECT = (
    f"SELECT {', '.join('t.' + c for c in TASK_COLUMNS)}, p.name FROM tasks t LEFT JOIN projects p ON p.id = t.project_id"
)


class ValidationError(ValueError):
    """The request was understood but its content is not acceptable (HTTP 400)."""


class ConflictError(ValueError):
    """The task changed since the editor loaded it (HTTP 409)."""


class NotFoundError(ValueError):
    """The task or user does not exist (HTTP 404)."""


class TaskStore:
    def __init__(self, path: Path, backup_dir: Path | None = None, backups_kept: int = 30,
                 clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.backup_dir = backup_dir
        self.backups_kept = backups_kept
        self.clock = clock
        self.lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            self._migrate()
        except BaseException:
            self.db.close()
            raise

    # ---- lifecycle -------------------------------------------------------------------------

    def _migrate(self) -> None:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(
                f"{self.path} was created by a newer version of Tarnboard (schema {version}). Upgrade the app."
            )
        for number in range(version, len(MIGRATIONS)):
            if number == version > 0:
                self._backup_if_due()  # once, before upgrading a database that already holds data
            with self._transaction():
                for statement in MIGRATIONS[number].split(";"):
                    if statement.strip():
                        self.db.execute(statement)
                self.db.execute(f"PRAGMA user_version = {number + 1}")
            log.info("Database schema upgraded to version %s", number + 1)

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def check(self) -> bool:
        with self.lock:
            return self.db.execute("SELECT 1").fetchone() == (1,)

    # ---- users -----------------------------------------------------------------------------

    def needs_setup(self) -> bool:
        with self.lock:
            return self.db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None

    def create_user(self, username: str, display_name: str, password: str, role: str = "member",
                    can_create: bool = False, must_change_password: bool = False) -> dict[str, Any]:
        username = _text(username, "Username").strip()
        display_name = _clean_display_name(display_name)
        password = _text(password, "Password")
        if not USERNAME_RE.match(username):
            raise ValidationError("Username must be 2-40 characters: letters, digits, dot, dash or underscore.")
        if role not in ROLES:
            raise ValidationError("Role must be admin or member.")
        problem = auth.password_problem(password)
        if problem:
            raise ValidationError(problem)
        password_hash = auth.hash_password(password)
        now = self.clock()
        with self.lock:
            if self.db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise ValidationError(f"The username {username} is already taken.")
            self._backup_if_due()
            with self._transaction():
                cursor = self.db.execute(
                    "INSERT INTO users (username, display_name, password_hash, role, can_create, active, "
                    "must_change_password, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)",
                    (username, display_name, password_hash, role, int(can_create or role == "admin"),
                     int(must_change_password), now, now),
                )
            return self.get_user(cursor.lastrowid)

    def create_first_admin(self, username: str, display_name: str, password: str) -> dict[str, Any]:
        with self.lock:
            if not self.needs_setup():
                raise ValidationError("Setup has already been completed.")
            return self.create_user(username, display_name, password, role="admin", can_create=True)

    def get_user(self, user_id: int | None) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute(f"SELECT {', '.join(USER_COLUMNS)} FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise NotFoundError("User was not found.")
        return _user_from_row(row)

    def list_users(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(f"SELECT {', '.join(USER_COLUMNS)} FROM users").fetchall()
        return sorted((_user_from_row(row) for row in rows), key=lambda user: user["display_name"].lower())

    def update_user(self, user_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            user = self.get_user(user_id)
            updated = dict(user)
            if "display_name" in changes:
                updated["display_name"] = _clean_display_name(changes["display_name"])
            if "role" in changes:
                if changes["role"] not in ROLES:
                    raise ValidationError("Role must be admin or member.")
                updated["role"] = changes["role"]
            for flag in ("can_create", "active"):
                if flag in changes:
                    if not isinstance(changes[flag], bool):
                        raise ValidationError(f"{flag} must be true or false.")
                    updated[flag] = changes[flag]
            if updated["role"] == "admin":
                updated["can_create"] = True
            losing_admin = user["role"] == "admin" and user["active"] and not (
                updated["role"] == "admin" and updated["active"]
            )
            if losing_admin and self._active_admin_count() <= 1:
                raise ValidationError("There must always be at least one active admin.")
            self._backup_if_due()
            with self._transaction():
                self.db.execute(
                    "UPDATE users SET display_name = ?, role = ?, can_create = ?, active = ?, updated_at = ? WHERE id = ?",
                    (updated["display_name"], updated["role"], int(updated["can_create"]), int(updated["active"]),
                     self.clock(), user_id),
                )
                if not updated["active"]:
                    self.db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            return self.get_user(user_id)

    def set_password(self, user_id: int, password: str, must_change: bool = False,
                     keep_session_token: str | None = None) -> None:
        """Change a password and sign out every other session of that user."""
        problem = auth.password_problem(password)
        if problem:
            raise ValidationError(problem)
        password_hash = auth.hash_password(password)
        with self.lock:
            self.get_user(user_id)
            keep = auth.token_hash(keep_session_token) if keep_session_token else ""
            with self._transaction():
                self.db.execute(
                    "UPDATE users SET password_hash = ?, must_change_password = ?, updated_at = ? WHERE id = ?",
                    (password_hash, int(must_change), self.clock(), user_id),
                )
                self.db.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, keep))

    def change_own_password(self, user_id: int, current: str, new: str, session_token: str) -> None:
        current, new = _text(current, "Current password"), _text(new, "New password")
        with self.lock:
            row = self.db.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row or not auth.verify_password(current, row[0]):
            raise ValidationError("Your current password is not correct.")
        if current == new:
            raise ValidationError("Choose a password different from your current one.")
        self.set_password(user_id, new, must_change=False, keep_session_token=session_token)

    def authenticate(self, username: str, password: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute(
                f"SELECT {', '.join(USER_COLUMNS)}, password_hash FROM users WHERE username = ?",
                (username.strip() if isinstance(username, str) else "",),
            ).fetchone()
        if not isinstance(password, str):
            password = ""
        if not row:
            auth.burn_password_check(password)
            return None
        if not auth.verify_password(password, row[-1]):
            return None
        user = _user_from_row(row[:-1])
        return user if user["active"] else None

    def _active_admin_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND active = 1").fetchone()[0]

    # ---- sessions --------------------------------------------------------------------------

    def create_session(self, user_id: int, hours: int) -> str:
        token = auth.new_token()
        now = self.clock()
        with self.lock, self._transaction():
            self.db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            self.db.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, last_seen, expires_at) VALUES (?, ?, ?, ?, ?)",
                (auth.token_hash(token), user_id, now, now, now + hours * 3600),
            )
        return token

    def session_user(self, token: str, hours: int, max_days: int = 7) -> dict[str, Any] | None:
        """The active user a session belongs to. Sessions slide forward while in use, up to `max_days` in total."""
        if not token:
            return None
        hashed = auth.token_hash(token)
        now = self.clock()
        with self.lock:
            row = self.db.execute(
                f"SELECT s.created_at, s.last_seen, s.expires_at, {', '.join('u.' + c for c in USER_COLUMNS)} "
                "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (hashed,),
            ).fetchone()
            if not row:
                return None
            created_at, last_seen, expires_at = row[0], row[1], row[2]
            user = _user_from_row(row[3:])
            if expires_at < now or created_at + max_days * 86400 < now or not user["active"]:
                with self._transaction():
                    self.db.execute("DELETE FROM sessions WHERE token_hash = ?", (hashed,))
                return None
            if now - last_seen > SESSION_REFRESH_SECONDS:
                with self._transaction():
                    self.db.execute(
                        "UPDATE sessions SET last_seen = ?, expires_at = ? WHERE token_hash = ?",
                        (now, now + hours * 3600, hashed),
                    )
        return user

    def delete_session(self, token: str) -> None:
        with self.lock, self._transaction():
            self.db.execute("DELETE FROM sessions WHERE token_hash = ?", (auth.token_hash(token),))

    # ---- tasks -----------------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            logs: dict[str, list[dict[str, Any]]] = {}
            for task_id, at, user, action, message in self.db.execute(
                "SELECT task_id, at, user, action, message FROM task_logs ORDER BY id"
            ):
                logs.setdefault(task_id, []).append({"at": at, "user": user, "action": action, "message": message})
            tasks = []
            for row in self.db.execute(f"{TASK_SELECT} ORDER BY t.updated_at DESC"):
                task = _task_from_row(row)
                task["logs"] = logs.get(task["id"], [])
                tasks.append(task)
            users = [
                {"id": user["id"], "display_name": user["display_name"], "active": user["active"]}
                for user in self.list_users()
            ]
            projects = self.list_projects()
        return {"users": users, "tasks": tasks, "projects": projects, "statuses": list(STATUSES),
                "priorities": list(PRIORITIES)}

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute(f"{TASK_SELECT} WHERE t.id = ?", (task_id,)).fetchone()
        if not row:
            raise NotFoundError("Task was not found.")
        return _task_from_row(row)

    def create_task(self, fields: dict[str, Any], actor: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            values = self._clean_task_fields(fields, current=None)
            if "title" not in values:
                raise ValidationError("Task title is required.")
            now = self.clock()
            task = {
                "id": uuid.uuid4().hex,
                "title": values["title"],
                "description": values.get("description", ""),
                "status": values.get("status", STATUSES[0]),
                "priority": values.get("priority", "Normal"),
                "assignee_id": values.get("assignee_id"),
                "created_at": now,
                "created_by": actor["display_name"],
                "updated_at": now,
                "modified_by": actor["display_name"],
                "archived": False,
                "archived_at": None,
                "archived_by": "",
                "project_id": values.get("project_id"),
                "deadline": values.get("deadline"),
            }
            self._backup_if_due()
            with self._transaction():
                self.db.execute(
                    f"INSERT INTO tasks ({', '.join(TASK_COLUMNS)}) VALUES ({', '.join('?' * len(TASK_COLUMNS))})",
                    [int(task[c]) if c == "archived" else task[c] for c in TASK_COLUMNS],
                )
                self._log(task["id"], actor, "created", "Task created.", now)
            return self.get_task(task["id"])

    def update_task(self, task_id: str, fields: dict[str, Any], actor: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            current = self.get_task(task_id)
            if current["archived"]:
                raise ValidationError("Archived tasks are locked.")
            base = fields.get("base_updated_at")
            if base is not None:
                try:
                    stale = float(base) != current["updated_at"]
                except (TypeError, ValueError):
                    raise ValidationError("base_updated_at must be a number.") from None
                if stale:
                    raise ConflictError(
                        f"{current['modified_by'] or 'Someone else'} changed this task while you were editing it. "
                        "Your changes were not saved. Close and reopen the task to see the latest version."
                    )
            values = self._clean_task_fields(fields, current=current)
            messages = self._describe_changes(current, values)
            if not messages:
                return current
            now = self.clock()
            self._backup_if_due()
            with self._transaction():
                assignments = ", ".join(f"{column} = ?" for column in values)
                self.db.execute(
                    f"UPDATE tasks SET {assignments}, updated_at = ?, modified_by = ? WHERE id = ?",
                    [*values.values(), now, actor["display_name"], task_id],
                )
                for message in messages:
                    self._log(task_id, actor, "updated", message, now)
            return self.get_task(task_id)

    def archive_task(self, task_id: str, actor: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            current = self.get_task(task_id)
            if current["archived"]:
                return current
            now = self.clock()
            self._backup_if_due()
            with self._transaction():
                self.db.execute(
                    "UPDATE tasks SET archived = 1, archived_at = ?, archived_by = ?, updated_at = ?, modified_by = ? "
                    "WHERE id = ?",
                    (now, actor["display_name"], now, actor["display_name"], task_id),
                )
                self._log(task_id, actor, "archive", f"Archived with status {current['status']}.", now)
            return self.get_task(task_id)

    def _clean_task_fields(self, fields: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
        values: dict[str, Any] = {}
        if "title" in fields:
            title = " ".join(_text(fields["title"], "Title").split())
            if not title:
                raise ValidationError("Task title is required.")
            if len(title) > TITLE_MAX:
                raise ValidationError(f"Title must be at most {TITLE_MAX} characters.")
            values["title"] = title
        if "description" in fields:
            description = _text(fields["description"], "Description").strip()
            if len(description) > DESCRIPTION_MAX:
                raise ValidationError(f"Description must be at most {DESCRIPTION_MAX} characters.")
            values["description"] = description
        if "status" in fields:
            if fields["status"] not in STATUSES:
                raise ValidationError(f"Status must be one of: {', '.join(STATUSES)}.")
            values["status"] = fields["status"]
        if "priority" in fields:
            if fields["priority"] not in PRIORITIES:
                raise ValidationError(f"Priority must be one of: {', '.join(PRIORITIES)}.")
            values["priority"] = fields["priority"]
        if "assignee_id" in fields:
            assignee_id = fields["assignee_id"]
            if assignee_id in (None, ""):
                values["assignee_id"] = None
            else:
                if isinstance(assignee_id, bool) or not isinstance(assignee_id, int) or not 0 < assignee_id <= MAX_ID:
                    raise ValidationError("assignee_id must be a user id or null.")
                unchanged = current is not None and current["assignee_id"] == assignee_id
                if not unchanged:
                    row = self.db.execute("SELECT active FROM users WHERE id = ?", (assignee_id,)).fetchone()
                    if not row:
                        raise ValidationError("The chosen assignee does not exist.")
                    if not row[0]:
                        raise ValidationError("Inactive users cannot be assigned new tasks.")
                values["assignee_id"] = assignee_id
        if "project_id" in fields:
            project_id = fields["project_id"]
            if project_id in (None, ""):
                values["project_id"] = None
            else:
                if isinstance(project_id, bool) or not isinstance(project_id, int) or not 0 < project_id <= MAX_ID:
                    raise ValidationError("project_id must be a project id or null.")
                if not self.db.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
                    raise ValidationError("The chosen project does not exist.")
                values["project_id"] = project_id
        if "deadline" in fields:
            deadline = _text(fields["deadline"], "Deadline").strip()
            if deadline:
                try:
                    if not DEADLINE_RE.match(deadline):
                        raise ValueError
                    date.fromisoformat(deadline)
                except ValueError:
                    raise ValidationError("Deadline must be a date in the form YYYY-MM-DD.") from None
            values["deadline"] = deadline or None
        return values

    def _describe_changes(self, current: dict[str, Any], values: dict[str, Any]) -> list[str]:
        messages = []
        if "title" in values and values["title"] != current["title"]:
            messages.append("Title changed.")
        if "description" in values and values["description"] != current["description"]:
            messages.append("Description changed.")
        if "status" in values and values["status"] != current["status"]:
            messages.append(f"Status changed from {current['status']} to {values['status']}.")
        if "priority" in values and values["priority"] != current["priority"]:
            messages.append(f"Priority changed from {current['priority']} to {values['priority']}.")
        if "assignee_id" in values and values["assignee_id"] != current["assignee_id"]:
            messages.append(
                f"Assignee changed from {self._user_label(current['assignee_id'])} "
                f"to {self._user_label(values['assignee_id'])}."
            )
        if "project_id" in values and values["project_id"] != current["project_id"]:
            messages.append(
                f"Project changed from {self._project_label(current['project_id'])} "
                f"to {self._project_label(values['project_id'])}."
            )
        if "deadline" in values and values["deadline"] != current["deadline"]:
            messages.append(
                f"Deadline changed from {current['deadline'] or 'No deadline'} "
                f"to {values['deadline'] or 'No deadline'}."
            )
        return messages

    def _project_label(self, project_id: int | None) -> str:
        if project_id is None:
            return "No project"
        row = self.db.execute("SELECT name FROM projects WHERE id = ?", (project_id,)).fetchone()
        return row[0] if row else "Unknown project"

    def _user_label(self, user_id: int | None) -> str:
        if user_id is None:
            return "Unassigned"
        row = self.db.execute("SELECT display_name FROM users WHERE id = ?", (user_id,)).fetchone()
        return row[0] if row else "Unknown user"

    def _log(self, task_id: str, actor: dict[str, Any], action: str, message: str, at: float) -> None:
        self.db.execute(
            "INSERT INTO task_logs (task_id, at, user_id, user, action, message) VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, at, actor["id"], actor["display_name"], action, message),
        )

    # ---- projects --------------------------------------------------------------------------

    def list_projects(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute("SELECT id, name FROM projects").fetchall()
        return sorted(({"id": row[0], "name": row[1]} for row in rows), key=lambda project: project["name"].lower())

    def get_project(self, project_id: int) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT id, name FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            raise NotFoundError("Project was not found.")
        return {"id": row[0], "name": row[1]}

    def create_project(self, name: Any, actor: dict[str, Any]) -> dict[str, Any]:
        name = _clean_project_name(name)
        with self.lock:
            self._check_project_name_free(name, except_id=None)
            self._backup_if_due()
            with self._transaction():
                cursor = self.db.execute(
                    "INSERT INTO projects (name, created_at, created_by) VALUES (?, ?, ?)",
                    (name, self.clock(), actor["display_name"]),
                )
            return self.get_project(cursor.lastrowid)

    def rename_project(self, project_id: int, name: Any, actor: dict[str, Any]) -> dict[str, Any]:
        """Rename a project; its tasks follow because they point at the project, not at its name."""
        name = _clean_project_name(name)
        with self.lock:
            current = self.get_project(project_id)
            if name == current["name"]:
                return current
            self._check_project_name_free(name, except_id=project_id)
            now = self.clock()
            self._backup_if_due()
            with self._transaction():
                self.db.execute("UPDATE projects SET name = ? WHERE id = ?", (name, project_id))
                task_ids = [row[0] for row in self.db.execute("SELECT id FROM tasks WHERE project_id = ?", (project_id,))]
                for task_id in task_ids:
                    self._log(task_id, actor, "updated", f"Project {current['name']} renamed to {name}.", now)
            return self.get_project(project_id)

    def _check_project_name_free(self, name: str, except_id: int | None) -> None:
        row = self.db.execute("SELECT id, name FROM projects WHERE name = ?", (name,)).fetchone()
        if row and row[0] != except_id:
            raise ValidationError(f"There is already a project called {row[1]}.")

    # ---- backups ---------------------------------------------------------------------------

    def _backup_if_due(self) -> None:
        # Runs before the day's first change, so the copy holds the data as it was before that change.
        if not self.backup_dir:
            return
        try:
            self.backup_daily()
        except (OSError, sqlite3.Error):
            log.exception("Daily backup failed")

    def backup_daily(self) -> Path | None:
        """Write one consistent copy of the database per day; keep the newest `backups_kept`."""
        assert self.backup_dir is not None
        daily_path = self.backup_dir / f"{self.path.stem}-{time.strftime('%Y-%m-%d')}{self.path.suffix}"
        if daily_path.exists():
            return None
        self.backup_to(daily_path)
        daily_backups = sorted(self.backup_dir.glob(f"{self.path.stem}-????-??-??{self.path.suffix}"))
        for old_path in daily_backups[:-self.backups_kept]:
            old_path.unlink()
        log.info("Daily backup written to %s", daily_path)
        return daily_path

    def backup_to(self, target_path: Path) -> Path:
        """Copy the live database to `target_path` consistently, even while the server is running."""
        target_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = target_path.with_name(target_path.name + ".tmp")
        with self.lock:
            target = sqlite3.connect(temp_path)
            try:
                self.db.backup(target)
            finally:
                target.close()
        temp_path.replace(target_path)
        return target_path

    def _transaction(self) -> "_Transaction":
        return _Transaction(self.db)


class _Transaction:
    """BEGIN IMMEDIATE ... COMMIT, rolling back if the block raises."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def __enter__(self) -> None:
        self.db.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type, exc, tb) -> None:
        self.db.execute("COMMIT" if exc_type is None else "ROLLBACK")


def _text(value: Any, label: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be text.")
    return value


def _clean_display_name(value: Any) -> str:
    name = " ".join(_text(value, "Display name").split())
    if not name:
        raise ValidationError("Display name is required.")
    if len(name) > DISPLAY_NAME_MAX:
        raise ValidationError(f"Display name must be at most {DISPLAY_NAME_MAX} characters.")
    return name


def _clean_project_name(value: Any) -> str:
    name = " ".join(_text(value, "Project name").split())
    if not name:
        raise ValidationError("Project name is required.")
    if len(name) > PROJECT_MAX:
        raise ValidationError(f"Project name must be at most {PROJECT_MAX} characters.")
    return name


def _user_from_row(row: tuple) -> dict[str, Any]:
    user = dict(zip(USER_COLUMNS, row))
    for flag in ("can_create", "active", "must_change_password"):
        user[flag] = bool(user[flag])
    return user


def _task_from_row(row: tuple) -> dict[str, Any]:
    task = dict(zip(TASK_COLUMNS, row))
    task["project"] = row[len(TASK_COLUMNS)] or ""
    task["archived"] = bool(task["archived"])
    return task
