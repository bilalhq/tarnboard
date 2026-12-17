<p align="center">
  <img src="https://raw.githubusercontent.com/bilalhq/tarnboard/main/docs/banner.svg" alt="Tarnboard: a private task board for small teams that runs entirely on your local network" width="100%">
</p>

<p align="center">
  <a href="https://github.com/bilalhq/tarnboard/actions/workflows/tests.yml"><img src="https://github.com/bilalhq/tarnboard/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="https://github.com/bilalhq/tarnboard/releases/latest"><img src="https://img.shields.io/github/v/release/bilalhq/tarnboard" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-4f46e5" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/dependencies-none-22a06b" alt="No dependencies">
  <a href="https://github.com/bilalhq/tarnboard/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-6366f1" alt="MIT license"></a>
</p>

# Tarnboard

**A private task board for small teams that runs entirely on your local network.**
Air-gapped, no internet, no cloud, no accounts with anyone, no tracking.

One computer runs Tarnboard; everyone else on the same network opens it in a browser. Your tasks never leave the
building: there is nothing to sign up for, no telemetry, no update checks, and nothing is loaded from outside the
server, not even fonts. It works on a network with no internet connection at all.

- **Fully offline.** Python's standard library only: no packages to install, no npm, no CDN, no build step.
- **Private by design.** All data stays in one SQLite file on your server, with daily backups next to it.
- **Built for small teams.** Board and compact views, drag-and-drop between columns, priorities, assignees,
  projects, deadlines, search and filters, `My tasks` / `Unassigned` / Archive views, and a full activity log on every task.
- **Live.** Changes appear in everyone's browser immediately; if two people edit the same task, nobody's work is
  silently overwritten.
- **Secure.** User accounts with admin and member roles, hashed passwords, rate-limited sign-in, strict browser
  security headers and optional HTTPS. See [SECURITY.md](SECURITY.md).

## Requirements

- Windows, macOS or Linux
- Python 3.10 or newer
- Any modern browser on the other computers. Nothing is installed on them.

## Download

Every [release](https://github.com/bilalhq/tarnboard/releases/latest) has two files:

| File | Use it when |
| --- | --- |
| `tarnboard-<version>.zip` | You want a folder to unpack and run. Best for air-gapped servers. |
| `tarnboard-<version>-py3-none-any.whl` | You prefer installing with pip, which works offline from this one file. |

Tarnboard has no dependencies. Each release lists SHA-256 checksums, so you can verify the files after carrying them
across.

### Installing on an air-gapped network

Carry across a Python installer for the server's operating system (from python.org), if Python is not already
there, and one of the release files above. Then either:

- **ZIP:** unpack it and follow the quick start below. Nothing needs installing.
- **Wheel:** run `python -m pip install tarnboard-<version>-py3-none-any.whl`, then run `tarnboard serve` from the
  folder that should hold `config.ini` and `data/` (or set `TARNBOARD_HOME` to that folder).

On a machine with internet access, `pip install tarnboard` also works once the package is on PyPI.
Tarnboard never tries to reach the internet, so it behaves the same with or without a connection.

## Quick start

1. Optional: copy `config.example.ini` to `config.ini` and adjust it (port, host names, data folder, HTTPS,
   name, logo).
2. Start the server: double-click `start_tarnboard.bat` (Windows) or run `python -m tarnboard serve`.
3. The window prints the address and, on the very first start, a **setup code** (also written to the log).
4. Open the address, enter the setup code, and create the first admin account.
5. As admin, open **Manage users** to add your team. Each new user gets a temporary password,
   shown once, which they must change when they first sign in.

Other people open the network address shown in the server window, for example `http://192.168.1.20:8080`.
On Windows, allow Python through the firewall on private networks when asked.

## Users and permissions

| Role | Can do |
| --- | --- |
| Member | View all tasks, edit and archive tasks. Create tasks only if **Can create tasks** is ticked. |
| Admin | Everything, plus add users, rename them, change roles, reset passwords, deactivate and reactivate accounts. |

- Deactivating a user signs them out at once and blocks sign-in. Their tasks keep the assignment and show as
  `Name (inactive)`; they cannot be given new tasks. Reactivating restores everything.
- There is always at least one active admin; admins cannot remove their own admin access.
- Locked out? An admin can reset the password in **Manage users**. If no admin can sign in, run on the server:
  `python -m tarnboard reset-password <username>` (or `create-admin <username>`).
- Ten failed sign-ins for an account or from one address block further attempts for 15 minutes.

## Data and backups

Everything lives in the data folder (default `data/` next to the app):

| Path | Contents |
| --- | --- |
| `data/tarnboard.db` | The SQLite database |
| `data/backups/` | One copy per day, taken before the day's first change; the last 30 are kept |
| `data/logs/tarnboard.log` | Server log (sign-ins, admin actions, errors); rotates at 5 MB |

- To take a backup at any time, even while the server runs: `python -m tarnboard backup D:\backups\tracker.db`.
- To restore: stop the server, copy a backup over `data/tarnboard.db`, delete any `tarnboard.db-wal` and
  `tarnboard.db-shm` next to it, and start the server again.
- Keep the data folder on a disk that is itself backed up; daily backups on the same disk do not survive a disk failure.

## Security

Read [SECURITY.md](SECURITY.md) for the full security model. In short:

- Passwords are salted PBKDF2-SHA256 hashes; sessions are random tokens in `HttpOnly`, `SameSite=Strict` cookies
  that end after 12 idle hours or 7 days in total (both configurable).
- **Use HTTPS on any network you do not fully trust.** Without it, passwords and session cookies travel unencrypted.
  Set `tls_cert` and `tls_key` in `config.ini` (for example a certificate from your IT department, or one made
  with `mkcert`).
- If people reach the server by a host name (`http://tracker.example.lan`), add that name to `allowed_hosts`.
  IP addresses, `localhost` and the server's own computer name always work; other names are refused to block
  DNS-rebinding attacks.
- Built for an internal network: do not expose it directly to the internet.
- Restrict the data folder to the account that runs the server; it holds the database and backups.

## Running it permanently

**Linux (systemd).** Create `/etc/systemd/system/tarnboard.service`, then run
`systemctl enable --now tarnboard`:

```ini
[Unit]
Description=Tarnboard
After=network.target

[Service]
User=tarnboard
WorkingDirectory=/opt/tarnboard
ExecStart=/usr/bin/python3 -m tarnboard serve
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/opt/tarnboard/data

[Install]
WantedBy=multi-user.target
```

**Windows.** To start the server automatically, create a Task Scheduler task:

- Trigger: **At startup**. Action: start `start_tarnboard.bat`, "Start in" set to the app folder.
- Select **Run whether user is logged on or not**.

Or use a service wrapper such as NSSM: `nssm install Tarnboard "C:\path\to\python.exe" "-m tarnboard serve"`
with the app folder as the working directory. The server stops cleanly on Ctrl+C or a service stop signal.

Health check for monitoring (no sign-in needed): `GET /healthz` returns `{"ok": true, "version": "..."}`.

## Command line

```text
python -m tarnboard [--config FILE] serve [--port N]   Run the server (default command)
python -m tarnboard create-admin <username>             Create an admin account (asks for a password)
python -m tarnboard reset-password <username>           Print a new temporary password for an account
python -m tarnboard backup <file>                       Write a consistent copy of the database
python -m tarnboard --version
```

When installed with pip, the same commands are available as `tarnboard`, for example `tarnboard serve`.

## Development

Run the tests:

```text
python -m unittest discover -s tests -t .
```

The schema version is stored in the database (`PRAGMA user_version`); add new migrations to `MIGRATIONS` in
`tarnboard/store.py`. The server refuses to open a database written by a newer version.

## License

[MIT](LICENSE). Contributions are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).
