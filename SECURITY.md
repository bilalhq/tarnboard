# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub: open the repository's **Security** tab and choose
**Report a vulnerability**. Do not open a public issue. Include the version, how to reproduce the problem and what
an attacker could achieve. You should get a reply within a week.

## Supported versions

Security fixes are made for the latest release.

## Security model

Task Tracker is built for a trusted internal network (an office LAN or VPN), run by an admin who controls the
server machine. It is not designed to be exposed directly to the internet.

What it protects against:

- **Unauthenticated access.** Every page and API call except sign-in, setup and `/healthz` needs a session.
- **Password theft from the database.** Passwords are stored as salted PBKDF2-SHA256 hashes (600,000 iterations);
  session tokens are stored only as SHA-256 hashes.
- **Password guessing.** Ten failures per account, per address or (during setup) in total lock further attempts for
  15 minutes. Changing a password requires the current one and is throttled the same way.
- **Claiming the first admin account.** Setup requires a random code shown only on the server console and log.
- **Cross-site request forgery.** Session cookies are `SameSite=Strict` and `HttpOnly`; every write must carry a
  custom header and, when the browser sends one, a matching `Origin`.
- **DNS rebinding.** Requests naming an unknown host are refused (see `allowed_hosts`).
- **Cross-site scripting and clickjacking.** User text is escaped before display; a strict Content-Security-Policy
  allows only the app's own scripts and styles, and framing is denied.
- **Resource exhaustion.** Request bodies are capped at 64 KB, connections at 256, live-update streams at 10 per user,
  and idle connections time out.
- **Stale access.** Sessions end after 12 idle hours and 7 days in total (configurable), and immediately when a user
  is deactivated or their password is changed or reset.

What it does not protect against:

- **Network eavesdropping without HTTPS.** Configure `tls_cert` and `tls_key` on any network you do not fully trust.
- **Anyone with access to the server machine or the data folder.** They can read the database and backups. Restrict
  the folder's permissions to the account that runs the server.
- **Admins.** Admins can create accounts and reset any password, including other admins'.
- **Members editing tasks.** Every signed-in user can edit and archive any task by design; the activity log records
  who did what.
