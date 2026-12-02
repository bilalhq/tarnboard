"""Command line: `python -m tarnboard [serve|create-admin|reset-password|backup] [--config FILE]`."""

from __future__ import annotations

import argparse
import getpass
import logging
import logging.handlers
import signal
import socket
import sys
import threading
import time
from pathlib import Path

from tarnboard import __version__, auth
from tarnboard.config import Settings, load_settings
from tarnboard.store import TaskStore, ValidationError


log = logging.getLogger("tarnboard")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tarnboard", description="Private task board for small teams; runs entirely on your local network.")
    parser.add_argument("--config", type=Path, help="Path to config.ini (default: config.ini next to the app).")
    parser.add_argument("--version", action="version", version=f"Tarnboard {__version__}")
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help="Run the web server (the default).")
    serve.add_argument("--port", type=int, help="Override the configured port.")
    create = commands.add_parser("create-admin", help="Create an admin account from the command line.")
    create.add_argument("username")
    create.add_argument("--display-name")
    reset = commands.add_parser("reset-password", help="Set a new temporary password for an account.")
    reset.add_argument("username")
    backup = commands.add_parser("backup", help="Write a consistent copy of the database (safe while running).")
    backup.add_argument("target", type=Path, help="File to write, e.g. D:\\backups\\tracker.db")
    args = parser.parse_args(argv)

    try:
        settings = load_settings(args.config)
    except (OSError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.command in (None, "serve"):
        if getattr(args, "port", None) is not None:
            settings = Settings(**{**settings.__dict__, "port": args.port})
        return serve_forever(settings)

    configure_logging(settings, console=False)
    store = TaskStore(settings.db_path, settings.backup_dir, settings.backups_kept)
    try:
        if args.command == "create-admin":
            password = _ask_new_password()
            user = store.create_user(args.username, args.display_name or args.username, password, role="admin")
            print(f"Admin account {user['username']} created.")
        elif args.command == "reset-password":
            match = [u for u in store.list_users() if u["username"].lower() == args.username.lower()]
            if not match:
                print(f"No account named {args.username}.", file=sys.stderr)
                return 1
            password = auth.generate_password()
            store.set_password(match[0]["id"], password, must_change=True)
            print(f"Temporary password for {match[0]['username']}: {password}")
            print("They will be asked to choose a new one when they sign in. All their sessions were signed out.")
        elif args.command == "backup":
            print(f"Backup written to {store.backup_to(args.target.resolve())}")
    except ValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


def serve_forever(settings: Settings) -> int:
    from tarnboard.server import WebTaskServer

    configure_logging(settings, console=True)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)  # Show the banner at once even when output is redirected.
    try:
        store = TaskStore(settings.db_path, settings.backup_dir, settings.backups_kept)
    except RuntimeError as exc:
        log.error("%s", exc)
        return 1
    try:
        server = WebTaskServer(settings, store)
    except OSError as exc:
        log.error("Could not listen on %s:%s: %s", settings.host, settings.port, exc)
        store.close()
        return 1

    port = server.server_address[1]
    scheme = "https" if settings.https else "http"
    print("")
    print(f"{settings.app_name} {__version__}")
    print(f"Local:   {scheme}://127.0.0.1:{port}")
    if settings.host in ("", "0.0.0.0", "::"):
        print(f"Network: {scheme}://{_lan_ip()}:{port}")
    print(f"Data:    {settings.data_dir}")
    if server.setup_code:
        print("")
        print("First run: open the address above and create the admin account.")
        print(f"Setup code: {server.setup_code}")
    print("Press Ctrl+C to stop.")
    print("")
    log.info("Server started on %s:%s (version %s)", settings.host, port, __version__)
    if server.setup_code:
        log.warning("No accounts yet. Open the app and use setup code %s to create the admin.", server.setup_code)

    def stop(signum, frame) -> None:  # noqa: ARG001
        log.info("Received signal %s, shutting down", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()
        log.info("Server stopped")
    return 0


def configure_logging(settings: Settings, console: bool) -> None:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        settings.log_dir / "tarnboard.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    handlers: list[logging.Handler] = [file_handler]
    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        handlers.append(stream)
    logging.basicConfig(level=getattr(logging, settings.log_level, logging.INFO), handlers=handlers, force=True)
    logging.Formatter.converter = time.localtime


def _ask_new_password() -> str:
    while True:
        password = getpass.getpass("New password: ")
        problem = auth.password_problem(password)
        if problem:
            print(problem)
            continue
        if getpass.getpass("Repeat password: ") != password:
            print("The passwords do not match.")
            continue
        return password


def _lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))  # No packet is sent; this only picks the outgoing interface.
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


if __name__ == "__main__":
    sys.exit(main())
