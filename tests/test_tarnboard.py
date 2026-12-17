"""End-to-end and unit tests. Run with: python -m unittest discover -s tests -t ."""

from __future__ import annotations

import contextlib
import http.client
import json
import logging
import shutil
import socket
import ssl
import subprocess
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

logging.disable(logging.WARNING)  # Expected warnings (failed sign-ins etc.) would clutter the output.

from tarnboard import auth
from tarnboard.config import Settings, load_settings
from tarnboard.server import MAX_EVENT_STREAMS_PER_USER, WebTaskServer
from tarnboard.store import MIGRATIONS, ConflictError, NotFoundError, TaskStore, ValidationError

PASSWORD = "correct horse battery"


# Fast hashing keeps the suite quick; production uses auth.PBKDF2_ITERATIONS.
def fast_hash(password: str, iterations: int = 1000) -> str:
    return _real_hash(password, 1000)


_real_hash = auth.hash_password


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(auth, "hash_password", fast_hash)
        self.patch.start()
        self.store = TaskStore(Path(self.tmp.name) / "t.db", Path(self.tmp.name) / "backups")
        self.admin = self.store.create_first_admin("admin", "Admin", PASSWORD)
        self.bob = self.store.create_user("bob", "Bob", PASSWORD)

    def tearDown(self) -> None:
        self.store.close()
        self.patch.stop()
        self.tmp.cleanup()

    def test_password_hash_round_trip(self) -> None:
        stored = _real_hash("s3cret-password", 1000)
        self.assertTrue(auth.verify_password("s3cret-password", stored))
        self.assertFalse(auth.verify_password("wrong", stored))
        self.assertFalse(auth.verify_password("x", "garbage"))

    def test_first_admin_only_once(self) -> None:
        with self.assertRaises(ValidationError):
            self.store.create_first_admin("other", "Other", PASSWORD)

    def test_authenticate(self) -> None:
        self.assertEqual(self.store.authenticate("BOB", PASSWORD)["id"], self.bob["id"])
        self.assertIsNone(self.store.authenticate("bob", "wrong password!"))
        self.assertIsNone(self.store.authenticate("nobody", PASSWORD))
        self.store.update_user(self.bob["id"], {"active": False})
        self.assertIsNone(self.store.authenticate("bob", PASSWORD))

    def test_duplicate_and_invalid_usernames(self) -> None:
        with self.assertRaises(ValidationError):
            self.store.create_user("Bob", "Bob 2", PASSWORD)
        with self.assertRaises(ValidationError):
            self.store.create_user("bad name", "X", PASSWORD)
        with self.assertRaises(ValidationError):
            self.store.create_user("short", "X", "short")

    def test_last_admin_cannot_be_removed(self) -> None:
        with self.assertRaises(ValidationError):
            self.store.update_user(self.admin["id"], {"role": "member"})
        with self.assertRaises(ValidationError):
            self.store.update_user(self.admin["id"], {"active": False})

    def test_sessions_expire_and_end_on_deactivation(self) -> None:
        token = self.store.create_session(self.bob["id"], hours=1)
        self.assertEqual(self.store.session_user(token, 1)["id"], self.bob["id"])
        self.store.update_user(self.bob["id"], {"active": False})
        self.assertIsNone(self.store.session_user(token, 1))
        self.store.update_user(self.bob["id"], {"active": True})
        token = self.store.create_session(self.bob["id"], hours=1)
        self.store.clock = lambda: time.time() + 2 * 3600
        self.assertIsNone(self.store.session_user(token, 1))

    def test_password_change_signs_out_other_sessions(self) -> None:
        keep = self.store.create_session(self.bob["id"], hours=1)
        other = self.store.create_session(self.bob["id"], hours=1)
        self.store.change_own_password(self.bob["id"], PASSWORD, "a brand new password", keep)
        self.assertIsNotNone(self.store.session_user(keep, 1))
        self.assertIsNone(self.store.session_user(other, 1))
        with self.assertRaises(ValidationError):
            self.store.change_own_password(self.bob["id"], "wrong", "another new password", keep)

    def test_task_lifecycle_and_log(self) -> None:
        task = self.store.create_task({"title": "  Write   docs ", "assignee_id": self.bob["id"]}, self.admin)
        self.assertEqual(task["title"], "Write docs")
        updated = self.store.update_task(task["id"], {"status": "Done", "base_updated_at": task["updated_at"]}, self.bob)
        self.assertEqual(updated["status"], "Done")
        with self.assertRaises(ConflictError):
            self.store.update_task(task["id"], {"title": "x", "base_updated_at": task["updated_at"]}, self.bob)
        self.store.archive_task(task["id"], self.admin)
        with self.assertRaises(ValidationError):
            self.store.update_task(task["id"], {"title": "x"}, self.bob)
        logs = self.store.snapshot()["tasks"][0]["logs"]
        self.assertEqual([log["action"] for log in logs], ["created", "updated", "archive"])
        self.assertEqual(logs[1]["user"], "Bob")

    def test_task_validation(self) -> None:
        for bad in ({"title": ""}, {"title": "x" * 181}, {"title": "a", "status": "Nope"},
                    {"title": "a", "priority": "Huge"}, {"title": "a", "assignee_id": 999},
                    {"title": "a", "assignee_id": "1"}, {"title": "a", "description": "x" * 10_001}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.store.create_task(bad, self.admin)

    def test_project_and_deadline(self) -> None:
        task = self.store.create_task({"title": "a"}, self.admin)
        self.assertEqual((task["project_id"], task["project"], task["deadline"]), (None, "", None))
        site = self.store.create_project("  Website   redesign ", self.admin)
        launch = self.store.create_project("Launch", self.admin)
        self.assertEqual(site["name"], "Website redesign")
        task = self.store.create_task({"title": "b", "project_id": site["id"], "deadline": "2027-03-01"}, self.admin)
        self.assertEqual((task["project"], task["deadline"]), ("Website redesign", "2027-03-01"))
        updated = self.store.update_task(task["id"], {"project_id": launch["id"], "deadline": "2027-04-15"}, self.bob)
        self.assertEqual((updated["project"], updated["deadline"]), ("Launch", "2027-04-15"))
        cleared = self.store.update_task(task["id"], {"project_id": None, "deadline": None}, self.bob)
        self.assertEqual((cleared["project_id"], cleared["deadline"]), (None, None))
        messages = [log["message"] for log in self.store.snapshot()["tasks"][0]["logs"]]
        self.assertIn("Project changed from Website redesign to Launch.", messages)
        self.assertIn("Deadline changed from 2027-03-01 to 2027-04-15.", messages)
        self.assertIn("Project changed from Launch to No project.", messages)
        self.assertIn("Deadline changed from 2027-04-15 to No deadline.", messages)
        for bad in ({"title": "a", "project_id": 999}, {"title": "a", "project_id": "1"},
                    {"title": "a", "project_id": True}, {"title": "a", "project_id": 2**40},
                    {"title": "a", "deadline": "2027-02-30"}, {"title": "a", "deadline": "tomorrow"},
                    {"title": "a", "deadline": "2027-1-5"}, {"title": "a", "deadline": 20270105}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.store.create_task(bad, self.admin)

    def test_add_and_rename_projects(self) -> None:
        ops = self.store.create_project("Ops", self.admin)
        self.store.create_project("Launch", self.admin)
        task = self.store.create_task({"title": "a", "project_id": ops["id"]}, self.admin)
        for bad in ("", "   ", "x" * 81, 5, "ops", "LAUNCH"):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.store.create_project(bad, self.admin)
        renamed = self.store.rename_project(ops["id"], "Operations", self.bob)
        self.assertEqual(renamed, {"id": ops["id"], "name": "Operations"})
        moved = self.store.get_task(task["id"])
        self.assertEqual(moved["project"], "Operations")
        self.assertEqual(moved["updated_at"], task["updated_at"])  # an open editor is not put in conflict
        self.assertEqual(self.store.snapshot()["tasks"][0]["logs"][-1]["message"], "Project Ops renamed to Operations.")
        self.assertEqual(self.store.rename_project(ops["id"], "OPERATIONS", self.bob)["name"], "OPERATIONS")
        with self.assertRaises(ValidationError):
            self.store.rename_project(ops["id"], "launch", self.bob)
        with self.assertRaises(NotFoundError):
            self.store.rename_project(999, "Nope", self.bob)
        self.assertEqual([p["name"] for p in self.store.snapshot()["projects"]], ["Launch", "OPERATIONS"])

    def test_upgrades_older_databases(self) -> None:
        path = Path(self.tmp.name) / "old.db"
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.executescript(MIGRATIONS[0] + MIGRATIONS[1])
            db.execute("PRAGMA user_version = 2")
            for task_id, project in (("t1", ""), ("t2", "Website"), ("t3", "website"), ("t4", "Launch")):
                db.execute("INSERT INTO tasks (id, title, status, priority, created_at, created_by, updated_at, "
                           "modified_by, project) VALUES (?, 'Old', 'Todo', 'Normal', 0, 'x', 0, 'x', ?)",
                           (task_id, project))
            db.commit()
        store = TaskStore(path)
        try:
            projects = {task["id"]: task["project"] for task in store.snapshot()["tasks"]}
            self.assertEqual(projects["t1"], "")
            self.assertEqual(projects["t4"], "Launch")
            self.assertEqual(projects["t2"], projects["t3"])  # spellings differing only in case become one project
            self.assertEqual(len(store.list_projects()), 2)
            self.assertIsNone(store.get_task("t1")["deadline"])
        finally:
            store.close()

    def test_inactive_assignee_kept_but_not_newly_assigned(self) -> None:
        task = self.store.create_task({"title": "a", "assignee_id": self.bob["id"]}, self.admin)
        self.store.update_user(self.bob["id"], {"active": False})
        kept = self.store.update_task(task["id"], {"title": "b", "assignee_id": self.bob["id"]}, self.admin)
        self.assertEqual(kept["assignee_id"], self.bob["id"])
        with self.assertRaises(ValidationError):
            self.store.create_task({"title": "c", "assignee_id": self.bob["id"]}, self.admin)

    def test_daily_backup_is_consistent_copy(self) -> None:
        self.store.create_task({"title": "a"}, self.admin)
        backups = list((Path(self.tmp.name) / "backups").glob("t-*.db"))
        self.assertEqual(len(backups), 1)
        with contextlib.closing(sqlite3.connect(backups[0])) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], len(MIGRATIONS))

    def test_session_absolute_lifetime(self) -> None:
        token = self.store.create_session(self.bob["id"], hours=24)
        start = time.time()
        # Keep the session busy every 10 hours; it still ends after max_days.
        for hours_later in (10, 20, 30, 40, 47):
            self.store.clock = lambda h=hours_later: start + h * 3600
            self.assertIsNotNone(self.store.session_user(token, 24, max_days=2), hours_later)
        self.store.clock = lambda: start + 49 * 3600
        self.assertIsNone(self.store.session_user(token, 24, max_days=2))

    def test_rejects_wrong_types(self) -> None:
        for bad in ({"title": ["x"]}, {"title": {"a": 1}}, {"title": "a", "description": 5},
                    {"title": "a", "assignee_id": 2**40}, {"title": "a", "assignee_id": True}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.store.create_task(bad, self.admin)
        with self.assertRaises(ValidationError):
            self.store.update_user(self.bob["id"], {"active": "false"})
        with self.assertRaises(ValidationError):
            self.store.create_user(["x"], "X", PASSWORD)
        self.assertIsNone(self.store.authenticate({"u": 1}, ["p"]))

    def test_refuses_newer_schema(self) -> None:
        path = Path(self.tmp.name) / "new.db"
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA user_version = 99")
        with self.assertRaises(RuntimeError):
            TaskStore(path)


class ConfigTests(unittest.TestCase):
    def test_reads_ini_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.ini"
            path.write_text("[server]\nport = 9001\n[storage]\ndata_dir = d\n[branding]\nlogo = none\n", encoding="utf-8")
            settings = load_settings(path)
            self.assertEqual(settings.port, 9001)
            self.assertEqual(settings.data_dir, (Path(tmp) / "d").resolve())
            self.assertIsNone(settings.logo)
            path.write_text("[server]\nport = lots\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_settings(path)
            path.write_text("[security]\ntls_cert = a.pem\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_settings(path)


class Client:
    def __init__(self, port: int) -> None:
        self.port = port
        self.cookie = ""

    def request(self, method: str, path: str, body: dict | None = None, csrf: bool = True,
                headers: dict | None = None) -> tuple[int, dict, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = dict(headers or {})
        if self.cookie:
            all_headers["Cookie"] = self.cookie
        payload = None
        if method == "POST":
            payload = json.dumps(body or {}).encode()
            all_headers["Content-Type"] = "application/json"
            if csrf:
                all_headers["X-Requested-With"] = "Tarnboard"
        conn.request(method, path, body=payload, headers=all_headers)
        response = conn.getresponse()
        raw = response.read()
        response_headers = {k.lower(): v for k, v in response.getheaders()}
        conn.close()
        set_cookie = response_headers.get("set-cookie", "")
        if set_cookie.startswith("tarn_session="):
            value = set_cookie.split(";")[0]
            self.cookie = "" if value == "tarn_session=" else value
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            data = {"_raw": raw.decode("utf-8", "replace")}
        return response.status, data, response_headers

    def get(self, path: str, **kw):
        return self.request("GET", path, **kw)

    def post(self, path: str, body: dict | None = None, **kw):
        return self.request("POST", path, body, **kw)


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(auth, "hash_password", fast_hash)
        self.patch.start()
        settings = Settings(host="127.0.0.1", port=0, data_dir=Path(self.tmp.name), logo=None)
        self.store = TaskStore(settings.db_path, settings.backup_dir)
        self.server = WebTaskServer(settings, self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.patch.stop()
        self.tmp.cleanup()

    def client(self) -> Client:
        return Client(self.port)

    def setup_admin(self) -> Client:
        admin = self.client()
        status, data, _ = admin.post("/api/setup", {"setup_code": self.server.setup_code, "username": "admin",
                                                     "display_name": "Admin", "password": PASSWORD})
        self.assertEqual(status, 200, data)
        return admin

    def add_user(self, admin: Client, username: str, **extra) -> tuple[Client, dict]:
        status, data, _ = admin.post("/api/admin/users", {"username": username, "display_name": username.title(), **extra})
        self.assertEqual(status, 200, data)
        user = self.client()
        status, _, _ = user.post("/api/login", {"username": username, "password": data["temporary_password"]})
        self.assertEqual(status, 200)
        user.post("/api/account/password", {"current_password": data["temporary_password"], "new_password": PASSWORD})
        return user, data["user"]

    def test_setup_requires_code_and_happens_once(self) -> None:
        status, data, _ = self.client().get("/api/auth/status")
        self.assertTrue(data["needs_setup"])
        status, _, _ = self.client().post("/api/setup", {"setup_code": "WRONG", "username": "x1",
                                                          "display_name": "X", "password": PASSWORD})
        self.assertEqual(status, 403)
        self.setup_admin()
        status, _, _ = self.client().post("/api/setup", {"setup_code": "", "username": "x2",
                                                          "display_name": "X", "password": PASSWORD})
        self.assertEqual(status, 409)

    def test_unauthenticated_access_is_blocked(self) -> None:
        anon = self.client()
        self.assertEqual(anon.get("/")[0], 302)
        self.assertEqual(anon.get("/api/state")[0], 401)
        self.assertEqual(anon.get("/api/events")[0], 401)
        self.assertEqual(anon.post("/api/tasks", {"title": "x"})[0], 401)
        self.assertEqual(anon.get("/login")[0], 200)
        self.assertEqual(anon.get("/healthz")[0], 200)

    def test_csrf_and_origin_checks(self) -> None:
        admin = self.setup_admin()
        self.assertEqual(admin.post("/api/tasks", {"title": "x"}, csrf=False)[0], 403)
        status, _, _ = admin.post("/api/tasks", {"title": "x"}, headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(admin.post("/api/tasks", {"title": "x"})[0], 200)

    def test_security_headers_and_cookie_flags(self) -> None:
        admin = self.client()
        status, _, headers = admin.post("/api/setup", {"setup_code": self.server.setup_code, "username": "admin",
                                                        "display_name": "Admin", "password": PASSWORD})
        self.assertIn("HttpOnly", headers["set-cookie"])
        self.assertIn("SameSite=Strict", headers["set-cookie"])
        self.assertIn("default-src 'self'", headers["content-security-policy"])
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["server"].split()[0], "Tarnboard")

    def test_login_logout_and_throttle(self) -> None:
        admin = self.setup_admin()
        admin.post("/api/logout")
        self.assertEqual(admin.get("/api/state")[0], 401)
        attacker = self.client()
        for _ in range(10):
            self.assertEqual(attacker.post("/api/login", {"username": "admin", "password": "nope-nope-nope"})[0], 401)
        status, _, headers = attacker.post("/api/login", {"username": "admin", "password": PASSWORD})
        self.assertEqual(status, 429)
        self.assertIn("retry-after", headers)

    def test_permissions(self) -> None:
        admin = self.setup_admin()
        member, _ = self.add_user(admin, "member1")
        creator, _ = self.add_user(admin, "creator1", can_create=True)
        self.assertEqual(member.post("/api/tasks", {"title": "x"})[0], 403)
        status, data, _ = creator.post("/api/tasks", {"title": "x"})
        self.assertEqual(status, 200)
        task = data["task"]
        status, data, _ = member.post(f"/api/tasks/{task['id']}", {"status": "Done", "base_updated_at": task["updated_at"]})
        self.assertEqual((status, data["task"]["status"]), (200, "Done"))
        self.assertEqual(member.get("/api/admin/users")[0], 403)
        self.assertEqual(member.post("/api/admin/users", {"username": "zz", "display_name": "Z"})[0], 403)

    def test_must_change_password_blocks_writes(self) -> None:
        admin = self.setup_admin()
        _, data, _ = admin.post("/api/admin/users", {"username": "new1", "display_name": "New", "can_create": True})
        user = self.client()
        user.post("/api/login", {"username": "new1", "password": data["temporary_password"]})
        status, body, _ = user.post("/api/tasks", {"title": "x"})
        self.assertEqual(status, 403)
        self.assertTrue(body["must_change_password"])
        self.assertEqual(user.get("/api/state")[0], 200)
        user.post("/api/account/password", {"current_password": data["temporary_password"], "new_password": PASSWORD})
        self.assertEqual(user.post("/api/tasks", {"title": "x"})[0], 200)

    def test_deactivation_and_reset_end_sessions(self) -> None:
        admin = self.setup_admin()
        user, info = self.add_user(admin, "temp1")
        self.assertEqual(user.get("/api/state")[0], 200)
        admin.post(f"/api/admin/users/{info['id']}", {"active": False})
        self.assertEqual(user.get("/api/state")[0], 401)
        admin.post(f"/api/admin/users/{info['id']}", {"active": True})
        status, _, _ = user.post("/api/login", {"username": "temp1", "password": PASSWORD})
        self.assertEqual(status, 200)
        admin.post(f"/api/admin/users/{info['id']}/reset-password")
        self.assertEqual(user.get("/api/state")[0], 401)

    def test_admin_cannot_demote_self(self) -> None:
        admin = self.setup_admin()
        _, state, _ = admin.get("/api/state")
        me = state["current_user"]["id"]
        self.assertEqual(admin.post(f"/api/admin/users/{me}", {"active": False})[0], 400)
        self.assertEqual(admin.post(f"/api/admin/users/{me}", {"role": "member"})[0], 400)

    def test_client_cannot_forge_task_fields(self) -> None:
        admin = self.setup_admin()
        _, data, _ = admin.post("/api/tasks", {"title": "x", "logs": [{"user": "CEO", "message": "fake"}],
                                               "created_by": "CEO", "archived": True, "id": "a" * 32})
        task = data["task"]
        self.assertNotEqual(task["id"], "a" * 32)
        self.assertFalse(task["archived"])
        self.assertEqual(task["created_by"], "Admin")
        logs = data["state"]["tasks"][0]["logs"]
        self.assertEqual([log["user"] for log in logs], ["Admin"])

    def test_project_and_deadline_over_api(self) -> None:
        admin = self.setup_admin()
        status, data, _ = admin.post("/api/projects", {"name": "Ops"})
        self.assertEqual(status, 200, data)
        ops = data["project"]
        self.assertEqual(data["state"]["projects"], [ops])
        status, data, _ = admin.post("/api/tasks", {"title": "x", "project_id": ops["id"], "deadline": "2027-01-31"})
        self.assertEqual(status, 200)
        self.assertEqual((data["task"]["project"], data["task"]["deadline"]), ("Ops", "2027-01-31"))
        self.assertEqual(admin.post("/api/tasks", {"title": "y", "deadline": "31/01/2027"})[0], 400)
        self.assertEqual(admin.post("/api/projects", {"name": "ops"})[0], 400)
        status, data, _ = admin.post(f"/api/projects/{ops['id']}", {"name": "Operations"})
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["tasks"][0]["project"], "Operations")
        self.assertEqual(admin.post("/api/projects/999", {"name": "Z"})[0], 404)

    def test_only_task_creators_manage_projects(self) -> None:
        admin = self.setup_admin()
        member, _ = self.add_user(admin, "member1")
        creator, _ = self.add_user(admin, "creator1", can_create=True)
        self.assertEqual(member.post("/api/projects", {"name": "X"})[0], 403)
        status, data, _ = creator.post("/api/projects", {"name": "X"})
        self.assertEqual(status, 200)
        self.assertEqual(member.post(f"/api/projects/{data['project']['id']}", {"name": "Y"})[0], 403)
        self.assertEqual(creator.post(f"/api/projects/{data['project']['id']}", {"name": "Y"})[0], 200)

    def test_conflict_returns_409(self) -> None:
        admin = self.setup_admin()
        _, data, _ = admin.post("/api/tasks", {"title": "x"})
        task = data["task"]
        admin.post(f"/api/tasks/{task['id']}", {"title": "y", "base_updated_at": task["updated_at"]})
        status, _, _ = admin.post(f"/api/tasks/{task['id']}", {"title": "z", "base_updated_at": task["updated_at"]})
        self.assertEqual(status, 409)

    def test_rejected_body_does_not_desync_connection(self) -> None:
        self.setup_admin()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        smuggled = b"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        conn.request("POST", "/api/tasks", body=smuggled, headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        self.assertEqual(response.status, 403)
        response.read()
        # The rejected body was discarded, so the next request on the same connection is answered normally
        # (without the session cookie it gets 401; a smuggled request would have been answered as part of the first).
        conn.request("GET", "/api/state")
        follow_up = conn.getresponse()
        self.assertEqual(follow_up.status, 401)
        follow_up.read()
        conn.close()

    def test_bad_requests(self) -> None:
        admin = self.setup_admin()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/tasks", body=b"{not json", headers={
            "Cookie": admin.cookie, "X-Requested-With": "Tarnboard", "Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/tasks", body=b"x" * (65 * 1024), headers={
            "Cookie": admin.cookie, "X-Requested-With": "Tarnboard", "Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 413)
        conn.close()
        self.assertEqual(admin.post("/api/tasks/" + "0" * 32, {"title": "x"})[0], 404)

    def test_static_path_traversal_blocked(self) -> None:
        anon = self.client()
        for path in ("/static/../store.py", "/static/..%2fstore.py", "/static/%2e%2e/__init__.py"):
            with self.subTest(path=path):
                self.assertEqual(anon.get(path)[0], 404)
        status, _, headers = anon.get("/static/app.js")
        self.assertEqual((status, headers["content-type"]), (200, "text/javascript; charset=utf-8"))

    def test_startup_does_no_dns_lookups(self) -> None:
        # Air-gapped networks often have no DNS server; a lookup at startup could stall for minutes.
        settings = Settings(host="127.0.0.1", port=0, data_dir=Path(self.tmp.name) / "second", logo=None)
        store = TaskStore(settings.db_path)
        refuse = mock.Mock(side_effect=AssertionError("DNS lookup during startup"))
        try:
            with mock.patch.multiple(socket, getfqdn=refuse, gethostbyname=refuse, gethostbyaddr=refuse,
                                     getaddrinfo=refuse):
                server = WebTaskServer(settings, store)
            server.server_close()
        finally:
            store.close()
        self.assertIn(socket.gethostname().lower(), server.allowed_hosts)

    def test_unknown_host_refused(self) -> None:
        admin = self.setup_admin()
        self.assertEqual(admin.get("/api/state", headers={"Host": "evil.example"})[0], 421)
        self.assertEqual(admin.get("/api/state", headers={"Host": f"localhost:{self.port}"})[0], 200)
        self.assertEqual(admin.get("/api/state", headers={"Host": f"[::1]:{self.port}"})[0], 200)
        self.server.allowed_hosts.add("tracker.example.lan")
        self.assertEqual(admin.get("/api/state", headers={"Host": "tracker.example.lan"})[0], 200)

    def test_setup_code_format_and_global_throttle(self) -> None:
        code = self.server.setup_code
        self.assertRegex(code, r"^[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$")
        for i in range(10):
            # Different source addresses cannot be simulated here, so this exercises the shared "setup" key too.
            self.client().post("/api/setup", {"setup_code": "nope", "username": f"x{i}", "display_name": "X",
                                              "password": PASSWORD})
        status, _, _ = self.client().post("/api/setup", {"setup_code": code, "username": "admin",
                                                          "display_name": "Admin", "password": PASSWORD})
        self.assertEqual(status, 429)
        self.server.login_throttle.reset("setup", "ip:127.0.0.1")
        status, _, _ = self.client().post("/api/setup", {"setup_code": code.lower().replace("-", " "),
                                                          "username": "admin", "display_name": "Admin",
                                                          "password": PASSWORD})
        self.assertEqual(status, 200)

    def test_odd_input_gives_4xx_not_500(self) -> None:
        admin = self.setup_admin()
        cases = [
            ("/api/tasks", {"title": {"nested": True}}),
            ("/api/tasks", {"title": "x", "assignee_id": 10**30}),
            ("/api/login", {"username": ["a"], "password": 5}),
            ("/api/setup", {"setup_code": "\u00e9\u00e9"}),
            ("/api/admin/users/99999999999999999999", {"active": False}),
            ("/api/admin/users/1", {"active": "no"}),
            ("/api/admin/users", {"username": 5, "display_name": "x"}),
            ("/api/account/password", {"current_password": None, "new_password": 7}),
        ]
        for path, body in cases:
            with self.subTest(path=path, body=body):
                status = admin.post(path, body)[0]
                self.assertTrue(400 <= status < 500, status)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/tasks", body=b"[" * 60000, headers={
            "Cookie": admin.cookie, "X-Requested-With": "Tarnboard", "Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()

    def test_change_password_is_throttled(self) -> None:
        admin = self.setup_admin()
        for _ in range(10):
            self.assertEqual(admin.post("/api/account/password", {"current_password": "guess-guess-guess",
                                                                  "new_password": "whatever-new-pass"})[0], 400)
        status, _, _ = admin.post("/api/account/password", {"current_password": PASSWORD,
                                                            "new_password": "whatever-new-pass"})
        self.assertEqual(status, 429)

    def test_event_streams_limited_per_user(self) -> None:
        admin = self.setup_admin()
        conns = []
        try:
            for _ in range(MAX_EVENT_STREAMS_PER_USER):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                conn.request("GET", "/api/events", headers={"Cookie": admin.cookie})
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                response.fp.readline()
                conns.append(conn)
            self.assertEqual(admin.get("/api/events")[0], 503)
        finally:
            for conn in conns:
                conn.close()

    def test_event_stream_sends_state(self) -> None:
        admin = self.setup_admin()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/api/events", headers={"Cookie": admin.cookie})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        first = response.fp.readline()
        self.assertTrue(first.startswith(b"data: "))
        admin.post("/api/tasks", {"title": "live"})
        response.fp.readline()
        second = json.loads(response.fp.readline().removeprefix(b"data: "))
        self.assertEqual(second["state"]["tasks"][0]["title"], "live")
        conn.close()


@unittest.skipUnless(shutil.which("openssl"), "openssl command not available")
class HttpsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        cert, key = Path(self.tmp.name) / "c.pem", Path(self.tmp.name) / "k.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj",
                        "/CN=localhost", "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
        settings = Settings(host="127.0.0.1", port=0, data_dir=Path(self.tmp.name), logo=None, tls_cert=cert,
                            tls_key=key)
        self.store = TaskStore(settings.db_path)
        self.server = WebTaskServer(settings, self.store)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]
        self.context = ssl.create_default_context(cafile=str(cert))

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.tmp.cleanup()

    def test_silent_client_does_not_block_others(self) -> None:
        silent = socket.create_connection(("127.0.0.1", self.port))  # Connects but never starts TLS.
        try:
            conn = http.client.HTTPSConnection("localhost", self.port, context=self.context, timeout=5)
            conn.request("GET", "/healthz")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("max-age", response.getheader("Strict-Transport-Security"))
            conn.close()
        finally:
            silent.close()

    def test_cookie_is_secure_and_host_prefixed(self) -> None:
        with mock.patch.object(auth, "hash_password", fast_hash):
            conn = http.client.HTTPSConnection("localhost", self.port, context=self.context, timeout=5)
            conn.request("POST", "/api/setup", body=json.dumps({
                "setup_code": self.server.setup_code, "username": "admin", "display_name": "A", "password": PASSWORD,
            }), headers={"Content-Type": "application/json", "X-Requested-With": "Tarnboard"})
            response = conn.getresponse()
            cookie = response.getheader("Set-Cookie")
            response.read()
            conn.close()
        self.assertTrue(cookie.startswith("__Host-tarn_session="), cookie)
        self.assertIn("Secure", cookie)


if __name__ == "__main__":
    unittest.main()
