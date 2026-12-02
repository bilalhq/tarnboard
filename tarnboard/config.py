"""Settings, read from an INI file with defaults for everything."""

from __future__ import annotations

import configparser
import os
from dataclasses import dataclass
from pathlib import Path


def _home() -> Path:
    """The folder that holds config.ini and data/.

    TARNBOARD_HOME wins if set. A downloaded copy keeps them next to the app; a copy installed with pip
    (which lives in site-packages) uses the folder it is started from.
    """
    if os.environ.get("TARNBOARD_HOME"):
        return Path(os.environ["TARNBOARD_HOME"]).expanduser().resolve()
    source_root = Path(__file__).resolve().parent.parent
    if (source_root / "start_tarnboard.bat").exists() or (source_root / "pyproject.toml").exists():
        return source_root
    return Path.cwd()


ROOT = _home()
DEFAULT_CONFIG_FILE = ROOT / "config.ini"


@dataclass(frozen=True)
class Settings:
    host: str = "0.0.0.0"
    port: int = 8080
    data_dir: Path = ROOT / "data"
    backups_kept: int = 30
    session_hours: int = 12
    session_max_days: int = 7
    allowed_hosts: tuple[str, ...] = ()
    tls_cert: Path | None = None
    tls_key: Path | None = None
    app_name: str = "Tarnboard"
    logo: Path | None = None
    log_level: str = "INFO"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "tarnboard.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def https(self) -> bool:
        return bool(self.tls_cert and self.tls_key)


def load_settings(path: Path | None = None) -> Settings:
    """Read `path` (or config.ini next to the app, if present). Relative paths resolve against the file's folder."""
    path = path or DEFAULT_CONFIG_FILE
    parser = configparser.ConfigParser()
    if path.exists():
        parser.read(path, encoding="utf-8")
    elif path != DEFAULT_CONFIG_FILE:
        raise FileNotFoundError(f"Config file not found: {path}")
    base = path.resolve().parent
    defaults = Settings()

    def get(section: str, key: str) -> str:
        return parser.get(section, key, fallback="").strip()

    def as_path(value: str, default: Path | None) -> Path | None:
        if not value:
            return default
        candidate = Path(value).expanduser()
        return candidate if candidate.is_absolute() else (base / candidate).resolve()

    def as_int(section: str, key: str, default: int, minimum: int, maximum: int) -> int:
        raw = get(section, key)
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            raise ValueError(f"[{section}] {key} must be a whole number, got {raw!r}") from None
        if not minimum <= value <= maximum:
            raise ValueError(f"[{section}] {key} must be between {minimum} and {maximum}, got {value}")
        return value

    logo_raw = get("branding", "logo")
    settings = Settings(
        host=get("server", "host") or defaults.host,
        port=as_int("server", "port", defaults.port, 0, 65535),
        data_dir=as_path(get("storage", "data_dir"), defaults.data_dir) or defaults.data_dir,
        backups_kept=as_int("storage", "backups_kept", defaults.backups_kept, 1, 3650),
        session_hours=as_int("security", "session_hours", defaults.session_hours, 1, 24 * 30),
        session_max_days=as_int("security", "session_max_days", defaults.session_max_days, 1, 365),
        allowed_hosts=tuple(
            name.strip().lower() for name in get("server", "allowed_hosts").split(",") if name.strip()
        ),
        tls_cert=as_path(get("security", "tls_cert"), None),
        tls_key=as_path(get("security", "tls_key"), None),
        app_name=(get("branding", "app_name") or defaults.app_name)[:80],
        logo=None if logo_raw.lower() == "none" else as_path(logo_raw, defaults.logo),
        log_level=(get("logging", "level") or defaults.log_level).upper(),
    )
    if bool(settings.tls_cert) != bool(settings.tls_key):
        raise ValueError("[security] tls_cert and tls_key must be set together.")
    return settings
