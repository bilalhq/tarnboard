"""HTTP server: static UI, JSON API, and live updates over Server-Sent Events."""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import queue
import re
import secrets
import socket
import socketserver
import ssl
import threading
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from tarnboard import __version__, auth
from tarnboard.config import Settings
from tarnboard.store import ConflictError, NotFoundError, TaskStore, ValidationError


log = logging.getLogger(__name__)
access_log = logging.getLogger("tarnboard.access")

STATIC_DIR = Path(__file__).resolve().parent / "static"
SESSION_COOKIE = "tarn_session"
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "Tarnboard"
MAX_BODY_BYTES = 64 * 1024
DRAIN_LIMIT_BYTES = 1024 * 1024
MAX_CONNECTIONS = 256
MAX_EVENT_STREAMS = 200
MAX_EVENT_STREAMS_PER_USER = 10
SETUP_CODE_ALPHABET = "ACDEFGHJKLMNPQRTUVWXY34679"
HEARTBEAT_SECONDS = 15
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
# Fixed types: Python's mimetypes reads the Windows registry, which can map .js to text/plain,
# and with nosniff the browser would then refuse to run the script.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}
TASK_PATH = re.compile(r"^/api/tasks/([0-9a-f]{32})(/archive)?$")
PROJECT_PATH = re.compile(r"^/api/projects/(\d{1,9})$")
USER_PATH = re.compile(r"^/api/admin/users/(\d{1,9})(/reset-password)?$")


class ApiError(Exception):
    def __init__(self, status: HTTPStatus, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.extra = extra


class EventHub:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.clients: list[queue.Queue[str]] = []
        self.owners: dict[int, int] = {}  # id(queue) -> user id

    def subscribe(self, user_id: int) -> queue.Queue[str] | None:
        with self.lock:
            per_user = sum(1 for owner in self.owners.values() if owner == user_id)
            if len(self.clients) >= MAX_EVENT_STREAMS or per_user >= MAX_EVENT_STREAMS_PER_USER:
                return None
            client_queue: queue.Queue[str] = queue.Queue()
            self.clients.append(client_queue)
            self.owners[id(client_queue)] = user_id
            return client_queue

    def unsubscribe(self, client_queue: queue.Queue[str]) -> None:
        with self.lock:
            if client_queue in self.clients:
                self.clients.remove(client_queue)
            self.owners.pop(id(client_queue), None)

    def publish(self, kind: str = "state") -> None:
        with self.lock:
            clients = list(self.clients)
        for client_queue in clients:
            client_queue.put(kind)


class WebTaskServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, settings: Settings, store: TaskStore) -> None:
        super().__init__((settings.host, settings.port), WebRequestHandler)
        self.settings = settings
        self.store = store
        self.events = EventHub()
        self.login_throttle = auth.LoginThrottle()
        self.connection_slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.allowed_hosts = {"localhost", *settings.allowed_hosts}
        # Only the local computer name: no DNS lookups, which can stall for a long time on a network without DNS.
        hostname = socket.gethostname().lower()
        if hostname:
            short = hostname.split(".")[0]
            self.allowed_hosts.update({hostname, short, f"{short}.local"})
        # Whoever starts the server sees this code; it stops a stranger on the network from claiming the admin account.
        self.setup_code = _new_setup_code() if store.needs_setup() else ""
        if settings.https:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(str(settings.tls_cert), str(settings.tls_key))
            # The handshake must run in the connection's own thread (on first read), not in accept():
            # otherwise one client that connects and stays silent would stall the whole server.
            self.socket = context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def server_bind(self) -> None:
        # http.server's version calls socket.getfqdn() on the listen address: a DNS lookup that can stall for
        # minutes on a network without DNS. Nothing here uses the fully qualified name.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = str(self.server_address[0]), int(self.server_address[1])

    def process_request(self, request, client_address) -> None:
        if not self.connection_slots.acquire(blocking=False):
            log.warning("Connection limit reached; dropping connection from %s", client_address[0])
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connection_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connection_slots.release()

    def handle_error(self, request, client_address) -> None:
        # Failed TLS handshakes and dropped connections are routine; keep them out of the error log.
        log.debug("Connection error from %s", client_address[0], exc_info=True)

    def host_allowed(self, host_header: str | None) -> bool:
        if host_header is None:
            return True  # Only non-browser clients omit Host; DNS rebinding needs a browser.
        host = host_header.strip().lower()
        if host.startswith("["):
            host = host[1:].split("]", 1)[0]
        elif host.count(":") == 1:
            host = host.split(":", 1)[0]
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return host.rstrip(".") in self.allowed_hosts

    def state_payload(self, user: dict[str, Any]) -> dict[str, Any]:
        snapshot = self.store.snapshot()
        snapshot["current_user"] = _public_self(user)
        snapshot["app"] = self.app_info()
        return snapshot

    def app_info(self) -> dict[str, Any]:
        logo = self.settings.logo
        return {"name": self.settings.app_name, "version": __version__, "has_logo": bool(logo and logo.is_file())}


class WebRequestHandler(BaseHTTPRequestHandler):
    server: WebTaskServer
    server_version = "Tarnboard"

    def version_string(self) -> str:
        return self.server_version  # No Python version: nothing for a scanner to fingerprint.
    protocol_version = "HTTP/1.1"
    timeout = 60

    # ---- dispatch --------------------------------------------------------------------------

    def do_GET(self) -> None:
        self._handle(self._route_get)

    def do_POST(self) -> None:
        self._handle(self._route_post)

    def _handle(self, route) -> None:
        self._session_token = ""
        self._user: dict[str, Any] | None = None
        self._body_read = False
        try:
            if not self.server.host_allowed(self.headers.get("Host")):
                log.warning("Refused request for unknown host %r from %s", self.headers.get("Host", "")[:100],
                            self.client_ip())
                raise ApiError(HTTPStatus.MISDIRECTED_REQUEST,
                               "Unknown host name. Add it to allowed_hosts in config.ini.")
            route(urlparse(self.path).path)
        except ApiError as exc:
            self._send_json({"error": str(exc), **exc.extra}, exc.status)
        except ConflictError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
        except NotFoundError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except ValidationError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            log.exception("Unhandled error on %s %s", self.command, self.path)
            try:
                self._send_json({"error": "Internal server error. The details are in the server log."},
                                HTTPStatus.INTERNAL_SERVER_ERROR)
            except OSError:
                pass
        finally:
            if self.command == "POST" and not self._body_read:
                self.close_connection = True

    def _route_get(self, path: str) -> None:
        if path == "/healthz":
            self._send_json({"ok": self.server.store.check(), "version": __version__})
        elif path == "/login":
            self._send_file(STATIC_DIR / "login.html")
        elif path == "/api/auth/status":
            user = self._current_user()
            self._send_json({
                "needs_setup": self.server.store.needs_setup(),
                "app": self.server.app_info(),
                "user": _public_self(user) if user else None,
            })
        elif path == "/branding/logo":
            logo = self.server.settings.logo
            if not logo:
                raise ApiError(HTTPStatus.NOT_FOUND, "No logo is configured.")
            self._send_file(logo)
        elif path.startswith("/static/"):
            self._send_file(STATIC_DIR / unquote(path.removeprefix("/static/")), root=STATIC_DIR)
        elif path == "/":
            if not self._current_user():
                self._redirect("/login")
                return
            self._send_file(STATIC_DIR / "index.html")
        elif path == "/api/state":
            self._send_json(self.server.state_payload(self._require_user()))
        elif path == "/api/events":
            self._event_stream(self._require_user())
        elif path == "/api/admin/users":
            self._require_admin()
            self._send_json({"users": self.server.store.list_users()})
        else:
            raise ApiError(HTTPStatus.NOT_FOUND, "Not found.")

    def _route_post(self, path: str) -> None:
        self._check_csrf()
        data = self._read_json()
        store = self.server.store
        if path == "/api/setup":
            self._setup(data)
        elif path == "/api/login":
            self._login(data)
        elif path == "/api/logout":
            token = self._cookie_token()
            if token:
                store.delete_session(token)
            self._send_json({"ok": True}, cookies=[self._session_cookie("", max_age=0)])
        elif path == "/api/account/password":
            user = self._require_user(allow_password_change_pending=True)
            key = f"password:{user['id']}"
            self._throttle(key)
            try:
                store.change_own_password(user["id"], data.get("current_password"), data.get("new_password"),
                                          self._session_token)
            except ValidationError as exc:
                if "current password" in str(exc):
                    self.server.login_throttle.record_failure(key)
                raise
            log.info("User %s changed their password", user["username"])
            self._send_json({"ok": True})
        elif path == "/api/tasks":
            user = self._require_user()
            if not user["can_create"]:
                raise ApiError(HTTPStatus.FORBIDDEN, "You do not have permission to create tasks.")
            task = store.create_task(_task_fields(data), user)
            self._changed({"task": task}, user)
        elif match := TASK_PATH.match(path):
            user = self._require_user()
            task_id, archive = match.groups()
            if archive:
                task = store.archive_task(task_id, user)
            else:
                task = store.update_task(task_id, _task_fields(data), user)
            self._changed({"task": task}, user)
        elif path == "/api/projects" or PROJECT_PATH.match(path):
            user = self._require_user()
            if not user["can_create"]:
                raise ApiError(HTTPStatus.FORBIDDEN, "You do not have permission to add or rename projects.")
            if match := PROJECT_PATH.match(path):
                project = store.rename_project(int(match.group(1)), data.get("name"), user)
                log.info("User %s renamed project %s to %s", user["username"], project["id"], project["name"])
            else:
                project = store.create_project(data.get("name"), user)
                log.info("User %s added project %s", user["username"], project["name"])
            self._changed({"project": project}, user)
        elif path == "/api/admin/users":
            admin = self._require_admin()
            password = auth.generate_password()
            created = store.create_user(
                data.get("username"), data.get("display_name"), password,
                role=data.get("role") or "member", can_create=data.get("can_create") is True,
                must_change_password=True,
            )
            log.info("Admin %s created user %s (%s)", admin["username"], created["username"], created["role"])
            self._changed({"user": created, "temporary_password": password}, admin)
        elif match := USER_PATH.match(path):
            admin = self._require_admin()
            user_id, reset = int(match.group(1)), match.group(2)
            if reset:
                password = auth.generate_password()
                store.set_password(user_id, password, must_change=True)
                target = store.get_user(user_id)
                log.info("Admin %s reset the password of %s", admin["username"], target["username"])
                self._changed({"user": target, "temporary_password": password}, admin)
            else:
                allowed = {k: data[k] for k in ("display_name", "role", "can_create", "active") if k in data}
                if user_id == admin["id"] and (allowed.get("active") is False or allowed.get("role") == "member"):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "You cannot remove your own admin access.")
                updated = store.update_user(user_id, allowed)
                log.info("Admin %s updated user %s: %s", admin["username"], updated["username"], allowed)
                self._changed({"user": updated}, admin)
        else:
            raise ApiError(HTTPStatus.NOT_FOUND, "Not found.")

    def _changed(self, body: dict[str, Any], user: dict[str, Any]) -> None:
        self.server.events.publish()
        self._send_json({**body, "state": self.server.state_payload(self.server.store.get_user(user["id"]))})

    # ---- authentication --------------------------------------------------------------------

    def _setup(self, data: dict[str, Any]) -> None:
        server = self.server
        keys = (f"ip:{self.client_ip()}", "setup")
        self._throttle(*keys)
        if not server.store.needs_setup():
            raise ApiError(HTTPStatus.CONFLICT, "Setup has already been completed. Sign in instead.")
        given = data.get("setup_code") if isinstance(data.get("setup_code"), str) else ""
        given = "".join(given.upper().split()).replace("-", "")
        expected = server.setup_code.replace("-", "")
        if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
            server.login_throttle.record_failure(*keys)
            log.warning("Wrong setup code from %s", self.client_ip())
            raise ApiError(HTTPStatus.FORBIDDEN, "The setup code is not correct. It is shown in the server window.")
        user = server.store.create_first_admin(data.get("username"), data.get("display_name"), data.get("password"))
        server.setup_code = ""
        log.info("Setup completed; first admin is %s", user["username"])
        self._start_session(user)

    def _login(self, data: dict[str, Any]) -> None:
        username = data.get("username") if isinstance(data.get("username"), str) else ""
        username = username.strip()[:64]
        keys = (f"ip:{self.client_ip()}", f"user:{username.lower()}")
        self._throttle(*keys)
        user = self.server.store.authenticate(username, data.get("password"))
        if not user:
            self.server.login_throttle.record_failure(*keys)
            log.warning("Failed sign-in for %r from %s", username[:40], self.client_ip())
            raise ApiError(HTTPStatus.UNAUTHORIZED, "Username or password is not correct.")
        self.server.login_throttle.reset(*keys)
        log.info("User %s signed in from %s", user["username"], self.client_ip())
        self._start_session(user)

    def _throttle(self, *keys: str) -> None:
        wait = self.server.login_throttle.retry_after(*keys)
        if wait:
            minutes = max(1, round(wait / 60))
            raise ApiError(HTTPStatus.TOO_MANY_REQUESTS, f"Too many failed attempts. Try again in {minutes} minute(s).",
                           retry_after=wait)

    def _start_session(self, user: dict[str, Any]) -> None:
        token = self.server.store.create_session(user["id"], self.server.settings.session_hours)
        self._send_json({"user": _public_self(user)}, cookies=[self._session_cookie(token)])

    def _cookie_name(self) -> str:
        # Over HTTPS the __Host- prefix makes browsers refuse the cookie unless it is Secure, host-only and Path=/.
        return f"__Host-{SESSION_COOKIE}" if self.server.settings.https else SESSION_COOKIE

    def _session_cookie(self, token: str, max_age: int | None = None) -> str:
        # No Max-Age: the cookie ends with the browser session; the server enforces idle and absolute limits.
        cookie = f"{self._cookie_name()}={token}; Path=/; HttpOnly; SameSite=Strict"
        if max_age is not None:
            cookie += f"; Max-Age={max_age}"
        return cookie + ("; Secure" if self.server.settings.https else "")

    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie")
        if not raw:
            return ""
        try:
            morsel = SimpleCookie(raw).get(self._cookie_name())
        except CookieError:
            return ""
        return morsel.value if morsel else ""

    def _current_user(self) -> dict[str, Any] | None:
        if self._user is None:
            self._session_token = self._cookie_token()
            settings = self.server.settings
            self._user = self.server.store.session_user(self._session_token, settings.session_hours,
                                                        settings.session_max_days)
        return self._user

    def _require_user(self, allow_password_change_pending: bool = False) -> dict[str, Any]:
        user = self._current_user()
        if not user:
            raise ApiError(HTTPStatus.UNAUTHORIZED, "Your session has ended. Sign in again.")
        if user["must_change_password"] and not allow_password_change_pending and self.command == "POST":
            raise ApiError(HTTPStatus.FORBIDDEN, "Choose a new password before making changes.",
                           must_change_password=True)
        return user

    def _require_admin(self) -> dict[str, Any]:
        user = self._require_user()
        if user["role"] != "admin":
            raise ApiError(HTTPStatus.FORBIDDEN, "Only admins can manage users.")
        return user

    def _check_csrf(self) -> None:
        # Browsers only send a custom header on same-origin requests (no CORS is offered), which stops forged posts.
        if self.headers.get(CSRF_HEADER) != CSRF_VALUE:
            raise ApiError(HTTPStatus.FORBIDDEN, "Missing request header.")
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
            raise ApiError(HTTPStatus.FORBIDDEN, "Cross-origin requests are not allowed.")

    def client_ip(self) -> str:
        return str(self.client_address[0]).removeprefix("::ffff:")

    # ---- request / response helpers --------------------------------------------------------

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.") from None
        if length > MAX_BODY_BYTES:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request is too large.")
        if length <= 0:
            self._body_read = True
            return {}
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Send JSON.")
        try:
            raw = self.rfile.read(length)
            self._body_read = True
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Invalid JSON.") from None
        if not isinstance(data, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Expected a JSON object.")
        return data

    def _discard_body(self) -> None:
        """Read an unused request body before replying.

        Left unread, it would be parsed as the next request on this connection (request smuggling). Closing the
        connection instead is not enough either: closing a socket with unread data makes the OS send a reset,
        which can destroy the response before the client reads it. So bodies of a sane size are read and dropped;
        anything larger ends the connection.
        """
        self._body_read = True
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if 0 <= length <= DRAIN_LIMIT_BYTES:
            try:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65536))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                return
            except OSError:
                pass
        self.close_connection = True

    def end_headers(self) -> None:
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        if self.server.settings.https:
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        super().end_headers()

    def _send_bytes(self, payload: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK,
                    cache: str = "no-store", cookies: list[str] | None = None) -> None:
        if self.command == "POST" and not self._body_read:
            self._discard_body()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache)
        if self.close_connection:
            self.send_header("Connection", "close")
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _send_json(self, data: dict[str, Any], status: HTTPStatus = HTTPStatus.OK,
                   cookies: list[str] | None = None) -> None:
        if status == HTTPStatus.TOO_MANY_REQUESTS and "retry_after" in data:
            self._retry_after = data["retry_after"]
        payload = json.dumps(data, ensure_ascii=True).encode("utf-8")
        self._send_bytes(payload, "application/json; charset=utf-8", status, cookies=cookies)

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _send_file(self, path: Path, root: Path | None = None) -> None:
        resolved = path.resolve()
        if root and not resolved.is_relative_to(root.resolve()):
            raise ApiError(HTTPStatus.NOT_FOUND, "Not found.")
        if not resolved.is_file():
            raise ApiError(HTTPStatus.NOT_FOUND, "Not found.")
        content_type = CONTENT_TYPES.get(resolved.suffix.lower(), "application/octet-stream")
        self._send_bytes(resolved.read_bytes(), content_type, cache="no-cache")

    def _event_stream(self, user: dict[str, Any]) -> None:
        client_queue = self.server.events.subscribe(user["id"])
        if client_queue is None:
            raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, "Too many open connections.")
        self.close_connection = True
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self._write_event(self.server.state_payload(user))
            store = self.server.store
            hours, days = self.server.settings.session_hours, self.server.settings.session_max_days
            while True:
                try:
                    client_queue.get(timeout=HEARTBEAT_SECONDS)
                    while not client_queue.empty():  # Collapse a burst of changes into one update.
                        client_queue.get_nowait()
                except queue.Empty:
                    if not store.session_user(self._session_token, hours, days):
                        return
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    continue
                user = store.session_user(self._session_token, hours, days)
                if not user:
                    return  # Signed out, deactivated or expired: the browser reconnects and gets a 401.
                self._write_event(self.server.state_payload(user))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
            pass
        finally:
            self.server.events.unsubscribe(client_queue)

    def _write_event(self, state: dict[str, Any]) -> None:
        payload = json.dumps({"type": "state", "state": state}, ensure_ascii=True)
        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
        self.wfile.flush()

    def send_response(self, code: int, message: str | None = None) -> None:
        super().send_response(code, message)
        retry = getattr(self, "_retry_after", None)
        if retry:
            self.send_header("Retry-After", str(retry))
            self._retry_after = None

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        status = int(code) if str(code).isdigit() else 0
        level = logging.WARNING if status >= 500 else logging.INFO
        access_log.log(level, '%s "%s %s" %s', self.client_ip(), self.command, self.path[:200], code)

    def log_message(self, fmt: str, *args: Any) -> None:
        log.warning("%s - %s", self.client_ip(), fmt % args)


def _new_setup_code() -> str:
    raw = "".join(secrets.choice(SETUP_CODE_ALPHABET) for _ in range(12))  # about 56 bits
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def _task_fields(data: dict[str, Any]) -> dict[str, Any]:
    allowed = ("title", "description", "status", "priority", "assignee_id", "project_id", "deadline", "base_updated_at")
    return {key: data[key] for key in allowed if key in data}


def _public_self(user: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "username", "display_name", "role", "can_create", "must_change_password")
    return {key: user[key] for key in keys}
