# Task Tracker

A self-hosted task board for teams. One PC runs the server; everyone else opens it in a browser on the same network.
It works fully offline: Python's standard library only, no npm packages, CDN files or internet access.

Features: board and compact views, drag-and-drop between columns, priorities, assignees, search and filters,
`My tasks` / `Unassigned` / Archive views, a full activity log per task, live updates across browsers,
edit-conflict detection, user accounts with roles, and automatic daily backups.

## Requirements

- Windows, macOS or Linux
- Python 3.10 or newer

## Quick start

1. Optional: copy `config.example.ini` to `config.ini` and adjust it (port, host names, data folder, HTTPS,
   name, logo).
2. Start the server: double-click `run_web_server.bat` (Windows) or run `python -m web_tracker serve`.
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
  `python -m web_tracker reset-password <username>` (or `create-admin <username>`).
- Ten failed sign-ins for an account or from one address block further attempts for 15 minutes.

## Data and backups

Everything lives in the data folder (default `data/` next to the app):

| Path | Contents |
| --- | --- |
| `data/task_tracker.db` | The SQLite database |
| `data/backups/` | One copy per day, taken before the day's first change; the last 30 are kept |
| `data/logs/tracker.log` | Server log (sign-ins, admin actions, errors); rotates at 5 MB |

- To take a backup at any time, even while the server runs: `python -m web_tracker backup D:\backups\tracker.db`.
- To restore: stop the server, copy a backup over `data/task_tracker.db`, delete any `task_tracker.db-wal` and
  `task_tracker.db-shm` next to it, and start the server again.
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

**Linux (systemd).** Create `/etc/systemd/system/task-tracker.service`, then run
`systemctl enable --now task-tracker`:

```ini
[Unit]
Description=Task Tracker
After=network.target

[Service]
User=tasktracker
WorkingDirectory=/opt/task-tracker
ExecStart=/usr/bin/python3 -m web_tracker serve
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/opt/task-tracker/data

[Install]
WantedBy=multi-user.target
```

**Windows.** To start the server automatically, create a Task Scheduler task:

- Trigger: **At startup**. Action: start `run_web_server.bat`, "Start in" set to the app folder.
- Select **Run whether user is logged on or not**.

Or use a service wrapper such as NSSM: `nssm install TaskTracker "C:\path\to\python.exe" "-m web_tracker serve"`
with the app folder as the working directory. The server stops cleanly on Ctrl+C or a service stop signal.

Health check for monitoring (no sign-in needed): `GET /healthz` returns `{"ok": true, "version": "..."}`.

## Command line

```text
python -m web_tracker [--config FILE] serve [--port N]   Run the server (default command)
python -m web_tracker create-admin <username>             Create an admin account (asks for a password)
python -m web_tracker reset-password <username>           Print a new temporary password for an account
python -m web_tracker backup <file>                       Write a consistent copy of the database
python -m web_tracker --version
```

After `pip install .` the same commands are available as `task-tracker`.

## Development

Run the tests:

```text
python -m unittest discover -s tests -t .
```

The schema version is stored in the database (`PRAGMA user_version`); add new migrations to `MIGRATIONS` in
`web_tracker/store.py`. The server refuses to open a database written by a newer version.

## License

[MIT](LICENSE). Contributions are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).
